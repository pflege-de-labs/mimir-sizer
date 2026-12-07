#!/usr/bin/env python3
"""SaaS list prices for scenario A (production) and B (all clusters), EUR/month incl. SysEleven egress.

Inputs measured 2026-12-07 over 7 days (Alloy, kube-state-metrics); list prices fetched 2026-12-07:
datadoghq.com/pricing/list, grafana.com/pricing + docs, AWS Price List API eu-central-1,
newrelic.com/pricing, dynatrace.com/pricing/rate-card.
Run: python3 plan/saas.py
"""
FX = 0.86  # EUR per USD, same as Sizing 5
D = 30.4
# shortcut: active Grafana users assumed (API lookup denied); count real users before deciding
USERS, FULL_USERS = 20, 5
# production share of non-system series (platform + business jobs); used for every cluster, unverified for staging/management
NON_SYSTEM = (135_252 + 73_719) / 549_350

S = {
    "A": dict(hosts=11, containers=642, pods=428, series=(547_486, 615_793), sps=(19_843, 27_213),
              gb=20.6 * D, lines=65.5 * D, logs_ret=[(20.6, 90)], qsp=7.3e12 * 13.2 / 34.9,
              mimir_gb=1720, egress=169.26),
    "B": dict(hosts=28, containers=1692, pods=1117, series=(1_453_584, 2_057_705), sps=(47_510, 69_118),
              gb=47.45 * D, lines=139.5 * D, logs_ret=[(20.6, 90), (22.6, 30), (4.25, 30)], qsp=7.3e12,
              mimir_gb=1930, egress=321.60),
}
for s in S.values():
    s["rw_gb"] = 3.47 * s["sps"][0] / 47_510 * 730 * 3600 / 1e3  # Alloy remote-write bytes on the wire, compressed


def datadog(s, share):
    """Infra Pro annual; returns (base, logs variants). share = fraction of series billed as custom metrics."""
    custom = s["series"][0] * share - 100 * s["hosts"]
    base = 15 * s["hosts"] + max(0, s["containers"] - 5 * s["hosts"]) * 1 + custom / 100 * 5 + s["gb"] * 0.10
    m = s["lines"]  # million events/month
    # Flex Starter list says "per 1M events stored": low = billed on monthly volume, high = stock over 6-month minimum
    return base, {"index 30 d": m * 2.50, "Flex Starter low": m * 0.60, "Flex Starter high": m * 0.60 * 6}


def grafana_cloud(s, scrape_s, rate):
    dpm = 60 / scrape_s
    # billable = max(p95 active series, total DPM / 1); p95 lies between 7-day avg and peak
    billable = [max(ser, sps * 60 * (dpm / 2)) for ser, sps in zip(s["series"], s["sps"])]  # measured sps is at 30 s
    logs = s["gb"] * 0.05 + max(0, s["gb"] - 50) * 0.40 + sum(g * D * ((r - 1) // 30) for g, r in s["logs_ret"]) * 0.10
    fixed = 19 + logs + max(0, USERS - 3) * 8
    return [fixed + (b - 10_000) / 1e3 * rate for b in billable]


def aws_managed(s):
    n = s["sps"][0] * 730 * 3600
    ingest = (min(n, 2e9) - 4e7) * 0.90e-7 + max(0, min(n, 252e9) - 2e9) * 0.35e-7 + max(0, n - 252e9) * 0.16e-7
    parts = dict(ingest=ingest, storage=s["mimir_gb"] * 0.03, rule_queries=max(0, s["qsp"] - 2e11) * 1e-10,
                 logs=s["gb"] * 0.63 + sum(g * r for g, r in s["logs_ret"]) / 5 * 0.0324,  # stored ~5:1 compressed (assumed)
                 grafana=FULL_USERS * 9 + (USERS - FULL_USERS) * 5)
    return parts


def new_relic(s):
    # shortcut: compressed remote-write bytes as data floor; NR bills its own stored bytes. Measure with a trial.
    data = max(0, s["rw_gb"] + s["gb"] - 100) * (0.40 + 0.05)  # + EU data center
    return data, FULL_USERS * 349 + (USERS - FULL_USERS) * 49


def dynatrace(s, share):
    dp = s["sps"][0] * 730 * 3600 * share
    hosts = s["hosts"] * 0.04 * 730 + s["pods"] * 0.002 * 730
    metrics = max(0, dp - s["hosts"] * 4.4e6) / 1e5 * 0.15
    logs = s["gb"] / 1.0737 * 0.20 + sum(g * r for g, r in s["logs_ret"]) / 1.0737 * D * 0.0007
    return hosts + metrics + logs


def main():
    out = {}
    for k, s in S.items():
        eur = lambda usd: round(usd * FX + s["egress"])
        dd_n, dd_logs = datadog(s, NON_SYSTEM)
        dd_a, _ = datadog(s, 1)
        aws = aws_managed(s)
        nr_data, nr_seats = new_relic(s)
        out[k] = {
            "Datadog native, logs index 30 d / Flex low / Flex high": [eur(dd_n + v) for v in dd_logs.values()],
            "Datadog all series as custom metrics, same logs": [eur(dd_a + v) for v in dd_logs.values()],
            "Grafana Cloud 30 s scrape, list $6.50 (avg/peak)": [eur(x) for x in grafana_cloud(s, 30, 6.50)],
            "Grafana Cloud 60 s scrape, list $6.50 (avg/peak)": [eur(x) for x in grafana_cloud(s, 60, 6.50)],
            "Grafana Cloud 60 s scrape, enterprise $3 (avg/peak)": [eur(x) for x in grafana_cloud(s, 60, 3.00)],
            "AWS AMP + CloudWatch Logs + Managed Grafana": [eur(sum(aws.values()))],
            "New Relic floor: data / seats / total": [round(nr_data * FX), round(nr_seats * FX), eur(nr_data + nr_seats)],
            "Dynatrace native / all series": [eur(dynatrace(s, NON_SYSTEM)), eur(dynatrace(s, 1))],
        }
        print(f"\n## {k}: EUR/month incl. egress EUR {s['egress']}, {USERS} users assumed")
        print(f"Datadog base native ${dd_n:,.0f}, logs {({a: round(b) for a, b in dd_logs.items()})}; "
              f"AWS parts {({a: round(b) for a, b in aws.items()})}")
        for name, v in out[k].items():
            print(f"{name:<58}" + " / ".join(f"{x:>8,}" for x in v))
    return out


if __name__ == "__main__":
    out = main()
    b = S["B"]
    # hand math: AMP B = first 2B at $0.90/10M (40M free) + rest at $0.35/10M
    assert abs(aws_managed(b)["ingest"] - ((2e9 - 4e7) * 0.90 / 1e7 + (47_510 * 730 * 3600 - 2e9) * 0.35 / 1e7)) < 1
    # hand math: Grafana Cloud B, 60 s scrape, avg series: 1,453,584 - 10k series at $6.50/1k
    gc = grafana_cloud(b, 60, 6.50)[0]
    assert abs(gc - (19 + (1_453_584 - 10_000) / 1e3 * 6.5 + b["gb"] * 0.05 + (b["gb"] - 50) * 0.4 + 20.6 * D * 2 * 0.1 + 17 * 8)) < 1
