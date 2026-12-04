#!/usr/bin/env python3
"""Loki sizing from measured Alloy loki.write inputs, snapshot 2026-12-04.

Alloy ships every pod, journal and event log once per cluster to the OaaS Loki. A second
pipeline sends the same sources to an in-cluster Loki; it is not additive, so size on OaaS.

Docs: https://grafana.com/docs/loki/latest/setup/size/
      https://grafana.com/docs/loki/latest/get-started/deployment-modes/
      https://grafana.com/docs/loki/latest/configure/bp-configure/
Run: python3 plan/loki.py
"""
import math

# increase(loki_write_sent_{bytes,entries}_total[24h]) per cluster, OaaS pipeline: (bytes, lines)
SENT_24H = {"production": (26.51e9, 92.4e6), "staging": (25.33e9, 78.3e6), "management": (4.44e9, 10.9e6)}
# same metric, in-cluster pipeline (same sources, different processing); shown for comparison only
SENT_24H_LOCAL = {"production": (16.78e9, 96.4e6), "staging": (16.49e9, 86.6e6)}
# 7d average per day, OaaS pipeline
AVG_7D = {"production": (20.6e9, 65.5e6), "staging": (22.6e9, 63.6e6), "management": (4.25e9, 10.4e6)}
# max over 7d of 5m rate, per cluster (MB/s, lines/s); all clusters together peak at 4.27 MB/s, 19.2k lines/s
PEAK = {"production": (3.55, 16_300), "staging": (3.23, 14_500), "management": (0.43, 1_850)}
PEAK_ALL = (4.27, 19_200)
STREAMS_24H = 3_827 + 4_768 + 1_606  # Loki index stats on OaaS, per cluster

# shortcut: assumed chunk compression ratio for snappy; measure from chunk stats after go-live
COMPRESSION = 5
RETENTION = {"production": 90, "staging": 30, "management": 30}  # assumption, days

# docs sizing table, smallest tier (< 3 TB/day): (replicas, cpu, mem GiB) — for comparison
DOC_TIER = {
    "ingester": (6, 2, 4), "distributor": (4, 2, 0.5), "index-gateway": (4, 0.5, 2), "querier": (10, 1, 1),
    "query-frontend": (2, 1, 2), "query-scheduler": (2, 1, 0.5), "compactor": (1, 2, 10),
}

# Recommended pods (microservices / distributed chart): (replicas, cpu_req, mem_req_GiB, pvc_GiB)
PLAN = {
    "distributor":       (2, 0.5, 0.5, 0),
    "ingester":          (3, 1.0, 4, 20),   # RF3, zone-aware, WAL on PVC
    "querier":           (3, 1.0, 2, 0),    # HPA 3..8 on scheduler queue length
    "query-frontend":    (2, 0.5, 1, 0),
    "query-scheduler":   (2, 0.25, 0.5, 0),
    "index-gateway":     (2, 0.5, 1, 10),
    "compactor":         (1, 1.0, 2, 20),   # also applies retention
    "ruler":             (1, 0.5, 1, 0),
    "gateway (nginx)":   (2, 0.2, 0.25, 0),
    "memcached-chunks":  (2, 0.5, 2.5, 0),
    "memcached-results": (1, 0.25, 1.5, 0),
}
STATEFUL = {"ingester", "index-gateway", "compactor", "memcached-chunks"}


def totals(plan):
    return (sum(n * c for n, c, *_ in plan.values()), sum(n * m for n, _, m, *_ in plan.values()),
            sum(n * d for n, _, _, d in plan.values()))


def main():
    gb_day = sum(b for b, _ in SENT_24H.values()) / 1e9
    lines_day = sum(l for _, l in SENT_24H.values()) / 1e6
    avg_mbs = gb_day * 1e3 / 86400
    print(f"## Volume (OaaS pipeline, uncompressed): {gb_day:.1f} GB/day, {lines_day:.0f}M lines/day, {STREAMS_24H:,} streams")
    print(f"average {avg_mbs:.2f} MB/s, peak {PEAK_ALL[0]} MB/s / {PEAK_ALL[1]:,} lines/s -> peak/avg {PEAK_ALL[0] / avg_mbs:.1f}x")
    print("| cluster | GB/day 24h | lines/day 24h | GB/day 7d avg | peak MB/s | peak lines/s | in-cluster pipeline GB/day | ingestion_rate_mb |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for c, (b, l) in SENT_24H.items():
        loc = SENT_24H_LOCAL.get(c, (0, 0))[0]
        print(f"| {c} | {b/1e9:.1f} | {l/1e6:.1f}M | {AVG_7D[c][0]/1e9:.1f} | {PEAK[c][0]} | {PEAK[c][1]:,} | {loc/1e9:.1f} | {max(2, math.ceil(PEAK[c][0] * 2))} |")

    store = {c: b * RETENTION[c] / COMPRESSION / 1e12 for c, (b, _) in SENT_24H.items()}
    print(f"object storage @ {COMPRESSION}:1, retention {RETENTION}: {sum(store.values()):.2f} TB "
          f"({', '.join(f'{c} {v:.2f}' for c, v in store.items())})")

    dc, dm = sum(n * c for n, c, _ in DOC_TIER.values()), sum(n * m for n, _, m in DOC_TIER.values())
    tc, tm, td = totals(PLAN)
    print(f"docs smallest tier (<3 TB/day, ~{3000 / gb_day:.0f}x our volume): {dc:.0f} CPU / {dm:.0f} GiB")
    print("| component | replicas | CPU req | mem req GiB | PVC GiB |")
    print("|---|---:|---:|---:|---:|")
    for c, (n, cpu, mem, pvc) in PLAN.items():
        print(f"| {c} | {n} | {cpu} | {mem} | {pvc or '-'} |")
    print(f"TOTAL requests: {tc:.1f} CPU, {tm:.1f} GiB mem, {td} GiB PVC")
    # shortcut: 10 MB/s per ingester is a rule of thumb, not from the docs; load-test if volume grows 3x
    per_ing = PEAK_ALL[0] * 3 / PLAN["ingester"][0]
    assert per_ing < 10, f"ingester write load {per_ing:.1f} MB/s, add ingesters"
    print(f"per-ingester write load at peak: {per_ing:.1f} MB/s")


if __name__ == "__main__":
    main()
