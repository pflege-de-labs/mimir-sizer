#!/usr/bin/env python3
"""EKS plan for Mimir + Loki + Grafana in one cluster, from the pod plans in mimir.py and loki.py.

Stateful pods (PVC-bound, zone-pinned) run on a fixed pool, 1-2 nodes per AZ: on-demand or a
1-year Compute Savings Plan. Stateless pods run on a Karpenter pool: Spot, or on-demand when Spot
capacity is missing. Prints each pricing combination for 1 AZ and 3 AZ and checks scenario B
against the AWS Pricing Calculator estimates (eu-central-1, 2026-12-07).
Run: python3 plan/eks.py
"""
from mimir import PLAN as MIMIR, ZONE as MIMIR_ZONE
from loki import PLAN as LOKI, STATEFUL as LOKI_STATEFUL, SENT_24H, RETENTION, COMPRESSION

# shortcut: allocatable estimated (EKS AMI reserve) minus ~0.4 CPU / 0.8 GiB DaemonSets; check `kubectl describe node`
USABLE = {"m7g.2xlarge": (7.91 - 0.4, 29.4 - 0.8)}
# Mimir pods that need a PVC or are zone-aware; queriers and ruler are stateless on EKS
MIMIR_STATEFUL = (MIMIR_ZONE - {"querier"}) | {"compactor"}
# Grafana moves in so dashboard queries stay in AWS: (replicas, cpu, mem GiB, pvc GiB), requests from cc-gitops
GRAFANA = {"grafana": (2, 0.1, 0.25, 0), "grafana-db": (2, 0, 0, 10), "valkey": (1, 0, 0, 0)}
GRAFANA_STATEFUL = {"grafana-db"}
# (stateful m7g.2xlarge nodes, baseline stateless m7g.2xlarge-equivalents)
NODES = {"A production": (3, 3), "B all clusters": (6, 3)}

# AWS Pricing Calculator, eu-central-1, 2026-12-07
H = 730
OD_H = 0.391                  # m7g.2xlarge on-demand
SP_H = 1306.12 / 6 / H        # 1y Compute Savings Plan, no upfront, effective rate
SPOT_DISCOUNT = 0.54          # calculator's historical Spot discount
EKS_MONTH, GP3_GB = 73, 0.0952
S3_GB, S3_PUT_1K, S3_GET_1K = 0.0245, 0.0054, 0.00043
# shortcut: request counts guessed (Mimir/Loki flush and query); read from S3 metrics after go-live
S3_PUTS, S3_GETS = 5e6, 20e6
# 13 GB/h processed, 5 new conn/s, 300 s duration, 100 req/s, 2 rule evals
ALB_MONTH = 95.63
XAZ_GB = 0.02                 # $0.01 out + $0.01 in per GB between AZs
# Alloy remote write, all clusters, compressed bytes on the wire
REMOTE_WRITE_MBS = 3.47

# scenario B line totals from the four calculator estimates: (1 AZ, 3 AZ)
CALCULATOR_B = {("SP", "Spot"): (2010.83, 2399.95), ("SP", "OD"): (2473.23, 2862.35),
                ("OD", "Spot"): (2417.29, 2806.41), ("OD", "OD"): (2879.69, 3268.81)}


def pods(plan, stateful, want):
    return [(n * c, n * m) for comp, (n, c, m, *_) in plan.items() if (comp in stateful) == want]


def pvc(plan):
    return sum(n * p[0] for n, _, _, *p in plan.values() if p)


def cross_az_gb():
    # distributor writes 2 of 3 replicas to other AZs; assumes gRPC compression (Mimir default unverified)
    mimir = REMOTE_WRITE_MBS * H * 3600 / 1e3
    loki = sum(b for b, _ in SENT_24H.values()) * 30.4 / COMPRESSION / 1e9
    return 2 * (mimir + loki)


def main():
    loki_tb = sum(b * RETENTION[k] / COMPRESSION for k, (b, _) in SENT_24H.items()) / 1e12
    mimir_tb = {"A production": 1.72, "B all clusters": 1.93}  # mimir.py: object storage with proposed retention
    ucpu, umem = USABLE["m7g.2xlarge"]
    for name, (stateful, stateless) in NODES.items():
        print(f"\n## {name} + Loki + Grafana")
        for label, want, count in (("stateful", True, stateful), ("stateless", False, stateless)):
            items = (pods(MIMIR[name], MIMIR_STATEFUL, want) + pods(LOKI, LOKI_STATEFUL, want)
                     + pods(GRAFANA, GRAFANA_STATEFUL, want))
            cpu, mem = sum(i[0] for i in items), sum(i[1] for i in items)
            print(f"{label}: {cpu:.1f} CPU / {mem:.1f} GiB on {count}x m7g.2xlarge "
                  f"usable {ucpu * count:.1f} / {umem * count:.1f} -> {cpu / ucpu / count:.0%} CPU, {mem / umem / count:.0%} mem")
            assert cpu <= ucpu * count and mem <= umem * count, f"{name} {label} does not fit"
        big = [(c, m) for _, c, m, *_ in list(MIMIR[name].values()) + list(LOKI.values())]
        assert max(c for c, _ in big) <= ucpu and max(m for _, m in big) <= umem, "largest pod does not fit one node"

        stateful_cost = {"SP": SP_H * H * stateful, "OD": OD_H * H * stateful}
        stateless_cost = {"Spot": OD_H * (1 - SPOT_DISCOUNT) * H * stateless, "OD": OD_H * H * stateless}
        gib = pvc(MIMIR[name]) + pvc(LOKI) + pvc(GRAFANA)
        s3_gb = (mimir_tb[name] + loki_tb) * 1000
        s3 = s3_gb * S3_GB + S3_PUTS / 1e3 * S3_PUT_1K + S3_GETS / 1e3 * S3_GET_1K
        fixed = EKS_MONTH + gib * GP3_GB + s3 + ALB_MONTH
        xaz = cross_az_gb()
        print(f"stateful: Savings Plan ${stateful_cost['SP']:,.0f}, on-demand ${stateful_cost['OD']:,.0f}; "
              f"stateless: Spot ${stateless_cost['Spot']:,.0f}, on-demand ${stateless_cost['OD']:,.0f}")
        print(f"EKS ${EKS_MONTH}, gp3 {gib} GiB ${gib * GP3_GB:,.0f}, S3 {s3_gb:,.0f} GB + requests ${s3:,.0f}, "
              f"ALB ${ALB_MONTH:,.0f}; cross-AZ (3 AZ only) {xaz / 1e3:.1f} TB ${xaz * XAZ_GB:,.0f}")
        print(f"{'stateful + stateless':<22}{'1 AZ':>10}{'3 AZ':>10}")
        for (sf, sl), calc in CALCULATOR_B.items():
            one = fixed + stateful_cost[sf] + stateless_cost[sl]
            three = one + xaz * XAZ_GB
            print(f"{sf + ' + ' + sl:<22}{one:>10,.0f}{three:>10,.0f}")
            if name == "B all clusters":
                # calculator rounds cross-AZ up to 19 TB of 1024 GB; everything else must match to the dollar
                assert abs(one - calc[0]) < 2 and abs(three - calc[1]) < 15, f"{sf}+{sl} drifts from calculator"


if __name__ == "__main__":
    main()
