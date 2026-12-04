#!/usr/bin/env python3
"""EKS node plan for Mimir + Loki in one cluster, from the pod plans in mimir.py and loki.py.

Stateful pods (PVC-bound, zone-pinned) run on on-demand Graviton nodes, 1-2 per AZ.
Stateless pods run on a Karpenter Spot pool that scales with queriers/distributors.
Run: python3 plan/eks.py
"""
from mimir import PLAN as MIMIR, ZONE as MIMIR_ZONE
from loki import PLAN as LOKI, STATEFUL as LOKI_STATEFUL

# shortcut: allocatable estimated (EKS AMI reserve) minus ~0.4 CPU / 0.8 GiB DaemonSets; check `kubectl describe node`
USABLE = {"m7g.2xlarge": (7.91 - 0.4, 29.4 - 0.8)}
# Mimir pods that need a PVC or are zone-aware; queriers and ruler are stateless on EKS
MIMIR_STATEFUL = (MIMIR_ZONE - {"querier"}) | {"compactor"}
# (on-demand stateful m7g.2xlarge nodes, baseline Spot m7g.2xlarge-equivalents)
NODES = {"A production": (3, 3), "B all clusters": (6, 3)}

# shortcut: eu-central-1 list prices recalled, not verified; check the AWS pricing calculator
PRICE_H = {"m7g.2xlarge": 0.3888}
SPOT_DISCOUNT, SAVINGS_PLAN = 0.64, 0.28
EKS_MONTH, GP3_GB, S3_GB, H = 73, 0.0952, 0.0245, 730


def pods(plan, stateful, want):
    return [(n * c, n * m, n * p[0] if p else 0) for comp, (n, c, m, *p) in plan.items() if (comp in stateful) == want]


def main():
    from loki import SENT_24H, RETENTION, COMPRESSION
    loki_tb = sum(b * RETENTION[k] / COMPRESSION for k, (b, _) in SENT_24H.items()) / 1e12
    mimir_tb = {"A production": 1.72, "B all clusters": 1.93}  # mimir.py: object storage with proposed retention
    for name, (od, spot) in NODES.items():
        print(f"\n## {name} + Loki")
        ucpu, umem = USABLE["m7g.2xlarge"]
        cost = 0
        for label, want, count in (("stateful on-demand", True, od), ("stateless Spot baseline", False, spot)):
            items = pods(MIMIR[name], MIMIR_STATEFUL, want) + pods(LOKI, LOKI_STATEFUL, want)
            cpu, mem = sum(i[0] for i in items), sum(i[1] for i in items)
            print(f"{label}: {cpu:.1f} CPU / {mem:.1f} GiB on {count}x m7g.2xlarge "
                  f"usable {ucpu * count:.1f} / {umem * count:.1f} -> {cpu / ucpu / count:.0%} CPU, {mem / umem / count:.0%} mem")
            assert cpu <= ucpu * count and mem <= umem * count, f"{name} {label} does not fit"
            price = PRICE_H["m7g.2xlarge"] * H * count * ((1 - SAVINGS_PLAN) if want else (1 - SPOT_DISCOUNT))
            cost += price
            print(f"  ~${price:,.0f}/month ({'1y compute savings plan' if want else 'Spot'})")
        big = [(c, m) for _, c, m, *_ in list(MIMIR[name].values()) + list(LOKI.values())]
        assert max(c for c, _ in big) <= ucpu and max(m for _, m in big) <= umem, "largest pod does not fit one node"
        pvc = sum(n * p for n, _, _, p, _ in MIMIR[name].values()) + sum(n * p for n, _, _, p in LOKI.values())
        s3 = mimir_tb[name] + loki_tb
        extra = EKS_MONTH + pvc * GP3_GB + s3 * 1000 * S3_GB
        print(f"EKS ${EKS_MONTH}, gp3 {pvc} GiB ~${pvc * GP3_GB:,.0f}, S3 {s3:.2f} TB ~${s3 * 1000 * S3_GB:,.0f} (storage only)")
        print(f"TOTAL ~${cost + extra:,.0f}/month before cross-AZ traffic, S3 requests and NLB")


if __name__ == "__main__":
    main()
