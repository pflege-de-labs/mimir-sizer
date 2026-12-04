#!/usr/bin/env python3
"""Mimir sizing from measured Alloy (alloy-metrics) remote_write inputs, 7d peak, snapshot 2026-12-04.

Alloy scrapes every target of both Prometheus pairs (system + extended) once per cluster,
so it is the single stream Mimir would ingest; no HA dedup needed.

Formulas: https://grafana.com/docs/mimir/latest/manage/run-production-environment/planning-capacity/
Run: python3 plan/mimir.py
"""

RF = 3
DESIGN_QPS = 5  # measured < 0.5 qps on all Prometheus APIs; 5 = headroom for interactive use
YEAR_S = 365 * 86400

# Alloy per cluster: (peak prometheus_remote_write_wal_storage_active_series, 7d avg, peak samples/s)
ALLOY = {"production": (615_793, 547_486, 27_213), "staging": (1_090_617, 633_187, 30_404), "management": (351_295, 272_911, 11_501)}
# production split by job in OaaS {cluster="production"}: system 340,379 / business 73,719 / platform rest of 549,350
PROD_SHARE = {"system": 340_379 / 549_350, "platform": 135_252 / 549_350, "business": 73_719 / 549_350}
RULES = {"system": 10.4, "platform": 1.4, "business": 1.4, "staging": 14.5, "management": 7.2}  # rules move to Mimir ruler

# source: (peak_series, steady_series, samples_s, rule_evals_s, retention_days_proposed)
SOURCES = {f"prod-{k}": (round(ALLOY["production"][0] * v), round(ALLOY["production"][1] * v), round(ALLOY["production"][2] * v), RULES[k], 365)
           for k, v in PROD_SHARE.items()}
SOURCES["staging"] = (*ALLOY["staging"], RULES["staging"], 30)
SOURCES["management"] = (*ALLOY["management"], RULES["management"], 30)
SCENARIOS = {
    "A production": ["prod-system", "prod-platform", "prod-business"],
    "B all clusters": list(SOURCES),
}


def doc_minimum(series, sps, rules, qps, ret_days):
    """Per-component (cpu cores, mem GB, disk GB) minimum per Mimir docs."""
    return {
        "distributor":     (sps / 25_000, sps / 25_000, 0),
        "ingester":        (series * RF / 300_000, series * RF / 300_000 * 2.5, series * RF / 300_000 * 5),
        "query-frontend":  (qps / 250, qps / 250, 0),
        "query-scheduler": (qps / 500, qps / 500 * 0.1, 0),
        "querier":         (qps / 10, qps / 10, 0),
        "store-gateway":   (qps / 10, qps / 10, sps * ret_days * 86400 * 2 * 0.001 * 3 / 1e9),
        "ruler":           (rules / 10, rules / 10, 0),
        "compactor":       (1, 4, 300 * max(series / 20e6, 0.17)),  # 300GB per 20M series, floor ~50GB
    }


# Recommended pods: (replicas, cpu_req, mem_req_GiB, pvc_GiB, floor?) — floor = HA minimum, not formula-driven
PLAN = {
    "A production": {
        "distributor":      (2, 1.0, 1.5, 0, False),
        "ingester":         (3, 2.5, 8, 20, False),
        "query-frontend":   (2, 0.5, 1, 0, True),
        "query-scheduler":  (2, 0.1, 0.25, 0, True),
        "querier":          (3, 1.0, 4, 0, True),
        "store-gateway":    (3, 0.5, 2, 10, True),
        "ruler":            (2, 0.5, 1, 0, True),
        "compactor":        (1, 1.0, 4, 50, True),
        "alertmanager":     (3, 0.1, 0.25, 1, True),
        "gateway (nginx)":  (2, 0.2, 0.25, 0, True),
        "memcached-chunks": (2, 0.5, 2.5, 0, True),
        "memcached-index":  (2, 0.5, 1.5, 0, True),
        "memcached-results": (1, 0.25, 1.5, 0, True),
        "memcached-metadata": (1, 0.1, 0.5, 0, True),
    },
    "B all clusters": {
        "distributor":      (3, 1.0, 1.5, 0, False),
        "ingester":         (6, 3.5, 13, 30, False),
        "query-frontend":   (2, 0.5, 1, 0, True),
        "query-scheduler":  (2, 0.1, 0.25, 0, True),
        "querier":          (4, 1.0, 4, 0, True),
        "store-gateway":    (3, 1.0, 4, 20, True),
        "ruler":            (2, 1.0, 2, 0, True),
        "compactor":        (1, 1.0, 4, 100, True),
        "alertmanager":     (3, 0.1, 0.25, 1, True),
        "gateway (nginx)":  (2, 0.2, 0.25, 0, True),
        "memcached-chunks": (3, 0.5, 4.5, 0, True),
        "memcached-index":  (2, 0.5, 2.5, 0, True),
        "memcached-results": (2, 0.25, 1.5, 0, True),
        "memcached-metadata": (1, 0.1, 0.5, 0, True),
    },
}
KAFKA = (3, 1.0, 4, 100)  # ingest-storage variant only, guessed size

# usable per node = allocatable (kube_node_status_allocatable) - daemonset requests (0.56 CPU, 0.79 GiB)
USABLE = {"m2.medium": (3.64 - 0.56, 14.4 - 0.79), "8x32 (assumed)": (7.6 - 0.56, 30.0 - 0.79)}
# components placed on zone-pinned 8x32 nodes; the rest goes to m2.medium
ZONE = {"ingester", "store-gateway", "alertmanager", "querier", "memcached-chunks", "memcached-index"}
# A: spare room on zone nodes takes compactor, ruler and small caches so 2 small nodes suffice
STATEFUL = {"A production": ZONE | {"compactor", "ruler", "memcached-results", "memcached-metadata"}, "B all clusters": ZONE}
NODES = {"A production": (3, 2), "B all clusters": (6, 4)}  # (8x32, m2.medium)


def attribution(srcs):
    """Formula-driven share per source: ingester mem (+50%), ingester CPU, distributor CPU, object storage/yr."""
    print("| source | ingester mem GB | ingester CPU | distributor CPU | object TB/yr |")
    print("|---|---:|---:|---:|---:|")
    for s in srcs:
        peak, _, sps, _, ret = SOURCES[s]
        print(f"| {s} | {peak*RF/300_000*2.5*1.5:.1f} | {peak*RF/300_000:.1f} | {sps/25_000:.2f} | {sps*ret*86400*2/1e12:.2f} |")


def packing(name):
    big, small = NODES[name]
    st = [(n * c, n * m) for comp, (n, c, m, _, _) in PLAN[name].items() if comp in STATEFUL[name]]
    sl = [(n * c, n * m) for comp, (n, c, m, _, _) in PLAN[name].items() if comp not in STATEFUL[name]]
    for label, items, count, flavor in (("stateful", st, big, "8x32 (assumed)"), ("stateless", sl, small, "m2.medium")):
        cpu, mem = sum(i[0] for i in items), sum(i[1] for i in items)
        ucpu, umem = USABLE[flavor][0] * count, USABLE[flavor][1] * count
        print(f"{label}: {cpu:.1f} CPU / {mem:.1f} GiB on {count}x {flavor} usable {ucpu:.1f} / {umem:.1f} -> {cpu/ucpu:.0%} CPU, {mem/umem:.0%} mem")
        assert cpu <= ucpu and mem <= umem, f"{name} {label} does not fit"
    tc = sum(n * c for n, c, _, _, _ in PLAN[name].values()); tm = sum(n * m for n, _, m, _, _ in PLAN[name].values())
    print(f"alt all-m2.medium: needs >= {max(tc / USABLE['m2.medium'][0], tm / USABLE['m2.medium'][1]):.1f} nodes before per-pod fit")


def main():
    for name, srcs in SCENARIOS.items():
        peak = sum(SOURCES[s][0] for s in srcs)
        steady = sum(SOURCES[s][1] for s in srcs)
        sps = sum(SOURCES[s][2] for s in srcs)
        rules = sum(SOURCES[s][3] for s in srcs)
        obj_tb = sum(SOURCES[s][2] * SOURCES[s][4] * 86400 * 2 for s in srcs) / 1e12
        obj_tb_365 = sps * YEAR_S * 2 / 1e12
        print(f"\n## {name}: peak {peak:,} series (steady {steady:,}), {sps:,} samples/s, {rules:.1f} rule evals/s")
        print(f"object storage @ 2 B/sample: {obj_tb:.2f} TB with proposed retention, {obj_tb_365:.2f} TB all 365d")
        print("| component | doc CPU | doc mem GB | doc disk GB | +50% mem/disk |")
        print("|---|---:|---:|---:|---:|")
        for c, (cpu, mem, disk) in doc_minimum(peak, sps, rules, DESIGN_QPS, 365).items():
            print(f"| {c} | {cpu:.2f} | {mem:.2f} | {disk:.1f} | {mem*1.5:.1f} / {disk*1.5:.1f} |")
        ing_steady = steady * RF / 300_000 * 2.5 * 1.5
        print(f"ingester mem +50% at steady state: {ing_steady:.1f} GB")

        tc = tm = td = 0
        print("| component | replicas | CPU req | mem req GiB | PVC GiB | sizing |")
        print("|---|---:|---:|---:|---:|---|")
        for c, (n, cpu, mem, pvc, floor) in PLAN[name].items():
            tc += n * cpu; tm += n * mem; td += n * pvc
            print(f"| {c} | {n} | {cpu} | {mem} | {pvc or '-'} | {'HA floor' if floor else 'formula'} |")
        print(f"TOTAL requests: {tc:.1f} CPU, {tm:.1f} GiB mem, {td} GiB PVC")
        attribution(srcs)
        packing(name)
        k = KAFKA
        print(f"+ Kafka (ingest storage): {k[0]*k[1]} CPU, {k[0]*k[2]} GiB, {k[0]*k[3]} GiB PVC")


if __name__ == "__main__":
    main()
