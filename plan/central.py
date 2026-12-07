#!/usr/bin/env python3
"""Central OSS stack in the management cluster for scenario B: resource requests per option.

Mimir and Loki come from the pod plans in mimir.py and loki.py. Thanos and VictoriaMetrics have no
per-series sizing rule in their docs, so their CPU/RAM are estimates; disk uses the documented formulas.
Prices: SysEleven Public Cloud price list v2.0.3 (2026-07-01), HAM1/DUS2, EUR/month at 730 h.
Run: python3 plan/central.py
"""
import math
from mimir import PLAN as MIMIR, ALLOY
from loki import PLAN as LOKI, AVG_7D

# management cluster, 2026-12-07: allocatable and running-pod requests (cpu, GiB)
MGMT_ALLOC, MGMT_REQ = (18.2, 72.0), (13.0, 36.9)
NODE = (7.5, 28.6)  # usable per 8 vCPU / 32 GiB node, same as eks.py
DAY = 86400
# SysEleven list prices, EUR/month: SCS-8V-32-50n on-demand / 36-month commitment; volumes per GiB
NODE_EUR = {"on-demand": 289.66, "36 months": 207.90}
BLOCK_EUR = {"now (P-SSD-VS)": 0.2295, "planned VS-PC3": 0.0615}  # PC tiers expected Q4/2026
OBJECT_EUR = {"geo-replicated GR-SEOS": 0.0496, "OS.HOT": 0.0248}
GIB = 1e9 / 2**30
# object storage GB: Mimir B from mimir.py output, Loki from loki.py; Thanos downsampling adds up to ~3x (docs)
OBJECT_GB = {"Mimir + Loki": 1930 + 660, "Thanos Receive + Loki": (1930 + 660, 3 * 1930 + 660),
             "Thanos Sidecar + Loki (Prometheus stays in each cluster)": (1930 + 660, 3 * 1930 + 660),
             "VictoriaMetrics + VictoriaLogs": 0, "Mimir + VictoriaLogs": 1930}
PROD_SPS, NONPROD_SPS = 19_843, 20_120 + 7_547  # 7-day average samples/s

# (replicas, cpu, mem GiB, pvc GiB)
# shortcut: Thanos Receive sized like Mimir ingesters (same Prometheus TSDB head, RF 3); load-test before ordering nodes
THANOS_CENTRAL = {
    "query": (2, 1, 4, 0), "query-frontend": (2, 0.5, 1, 0), "store": (2, 1, 4, 20),
    "compactor (one per retention class)": (2, 1, 10, 100),  # docs: ~10 GB mem, ~100 GB disk for a medium bucket
    "memcached": (2, 0.5, 2.5, 0),
}
THANOS_RECEIVE = {"receive": MIMIR["B all clusters"]["ingester"][:3] + (50,), "ruler": (2, 1, 2, 0),
                  "alertmanager": (3, 0.1, 0.25, 1)}


def vm_disk_gb(sps, retention_d):
    # docs: 1 byte/sample x rate x (retention + one cycle) x 1.25 free space, +20 % index
    cycle = 30 if retention_d > 30 else 1
    return sps * (retention_d + cycle) * DAY * 1.25 * 1.2 / 1e9


def vlogs_disk_gb(retention_d):
    # shortcut: 10x compression is a vendor figure; measure on a sample day
    return sum(b for b, _ in AVG_7D.values()) / 1e9 / 10 * retention_d * 1.25


# shortcut: VictoriaMetrics/VictoriaLogs CPU and RAM are planning guesses (docs: "test and extrapolate")
VICTORIA = {
    "victoriametrics prod (365 d)": (2, 2, 8, vm_disk_gb(PROD_SPS, 365)),
    "victoriametrics non-prod (30 d)": (2, 2, 8, vm_disk_gb(NONPROD_SPS, 30)),
    "vmalert": (2, 0.5, 0.5, 0), "alertmanager": (3, 0.1, 0.25, 1),
    "victorialogs (90 d)": (2, 2, 8, vlogs_disk_gb(90)),
}

OPTIONS = {
    "Mimir + Loki": [MIMIR["B all clusters"], LOKI],
    "Thanos Receive + Loki": [THANOS_RECEIVE, THANOS_CENTRAL, LOKI],
    "Thanos Sidecar + Loki (Prometheus stays in each cluster)": [THANOS_CENTRAL, LOKI],
    "VictoriaMetrics + VictoriaLogs": [VICTORIA],
    "Mimir + VictoriaLogs": [MIMIR["B all clusters"], {k: v for k, v in VICTORIA.items() if "logs" in k}],
}


def totals(plans):
    rows = [v for p in plans for v in p.values()]
    return tuple(sum(r[0] * r[i] for r in rows) for i in (1, 2, 3))


def cost(nodes, pvc, obj_gb, node, block, obj):
    lo, hi = obj_gb if isinstance(obj_gb, tuple) else (obj_gb, obj_gb)
    base = nodes * NODE_EUR[node] + pvc * BLOCK_EUR[block]
    return base + lo * GIB * OBJECT_EUR[obj], base + hi * GIB * OBJECT_EUR[obj]


def main():
    free = (MGMT_ALLOC[0] - MGMT_REQ[0], MGMT_ALLOC[1] - MGMT_REQ[1])
    print(f"management free: {free[0]:.1f} CPU / {free[1]:.1f} GiB")
    print("| option | CPU | mem GiB | PVC GiB | extra 8 vCPU / 32 GiB nodes | EUR/month cheapest-list | on-demand today |")
    for name, plans in OPTIONS.items():
        cpu, mem, pvc = totals(plans)
        nodes = math.ceil(max(cpu / NODE[0], mem / NODE[1]))
        lo = cost(nodes, pvc, OBJECT_GB[name], "36 months", "planned VS-PC3", "OS.HOT")
        hi = cost(nodes, pvc, OBJECT_GB[name], "on-demand", "now (P-SSD-VS)", "geo-replicated GR-SEOS")
        print(f"| {name} | {cpu:.1f} | {mem:.0f} | {pvc:,.0f} | {nodes} | {lo[0]:,.0f}-{hi[1]:,.0f} | "
              f"{hi[0]:,.0f}-{hi[1]:,.0f} |")
    print(f"peak active series B: {sum(a[0] for a in ALLOY.values()):,}")


if __name__ == "__main__":
    main()
    # hand math: VM prod disk = 19,843 x 395 d x 86400 x 1.5 / 1e9
    assert abs(vm_disk_gb(PROD_SPS, 365) - 19_843 * 395 * 86400 * 1.5 / 1e9) < 1
    assert totals([MIMIR["B all clusters"]]) == (39.0, 144.25, 343)
    # hand math: 7 nodes on-demand + 443 GiB P-SSD + 2,590 GB geo-replicated object storage
    assert abs(cost(7, 443, 2590, "on-demand", "now (P-SSD-VS)", "geo-replicated GR-SEOS")[0]
               - (7 * 289.66 + 443 * 0.2295 + 2590e9 / 2**30 * 0.0496)) < 0.01
