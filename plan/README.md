# Sizing plan: Mimir, Loki and EKS nodes

Scripts that turn measured inputs into the recommendations in the Confluence write-up
([Mimir & Loki Sizing](https://pflegede.atlassian.net/wiki/spaces/infra/pages/4223729678), INFRA space). Snapshot: 2026-12-04. Python 3 stdlib only.

```sh
python3 plan/mimir.py   # Mimir pods per component, node packing on the current clusters
python3 plan/loki.py    # log volume, Loki pods, object storage
python3 plan/eks.py     # Mimir + Loki + Grafana on one EKS cluster: node pools, monthly cost 1 AZ / 3 AZ
python3 plan/saas.py    # SaaS list prices (Datadog, Grafana Cloud, AWS managed, New Relic, Dynatrace)
python3 plan/central.py # central OSS stack in the management cluster: Mimir, Thanos, VictoriaMetrics resources
```

Each script asserts that its pods fit the nodes it proposes. Update the input constants at the
top of each script and rerun when the volumes change.

## Inputs

All inputs come from Alloy's own metrics in the Mimir that Alloy writes to, one `alloy-metrics`
and one Alloy logs pipeline per cluster. Alloy's self-metrics are scraped twice, so every query
dedups with `max by (cluster, pod, component_id, ...)`.

| Input | Query | Window |
|---|---|---|
| Active series | `sum by (cluster) (max by (cluster, pod, component_id) (prometheus_remote_write_wal_storage_active_series))` | peak and avg, 7d |
| Samples/s | `rate(prometheus_remote_storage_samples_total[5m])` + histograms, same dedup | peak, 7d |
| Rule evals/s | `rate(prometheus_rule_evaluations_total[5m])`, HA pairs dedup `max by (cluster, namespace, job)` | avg, 7d |
| Log bytes, lines | `increase(loki_write_sent_{bytes,entries}_total[24h])` by `cluster, host` | 24h, and 7d avg |
| Log peak | `rate(loki_write_sent_{bytes,entries}_total[5m])` | max, 7d |
| Log drops | `increase(loki_write_dropped_bytes_total[24h])` by `reason` | 24h |
| Streams | Loki index stats `{cluster="<c>"}` | 24h |

`loki_write_sent_bytes_total` matches the bytes in Loki's index stats, so it counts uncompressed
log lines, the unit the Loki sizing table and `ingestion_rate_mb` use.

## Formulas

- Mimir: [planning capacity](https://grafana.com/docs/mimir/latest/manage/run-production-environment/planning-capacity/),
  +50% memory and disk headroom. Components below 0.5 core get an HA floor of replicas.
- Loki: [sizing](https://grafana.com/docs/loki/latest/setup/size/). Our volume is about 50 times below the smallest tier,
  so the Loki plan is an HA floor and not taken from a formula.
- EKS: prices from the AWS Pricing Calculator (eu-central-1, 2026-12-07); `eks.py` asserts scenario B
  against the four estimates. Allocatable and S3 request counts are estimates marked `shortcut:`.
  Check them before you order capacity.

## Architecture

C4 views of the EKS target, sources in [`docs/diagrams`](../docs/diagrams):

![Context](../docs/diagrams/context.svg)
![Containers](../docs/diagrams/container.svg)
![Deployment, 3 AZ](../docs/diagrams/deployment-3az.svg)
![Deployment, 1 AZ](../docs/diagrams/deployment-1az.svg)

C4 views of the self-hosted central stack in the SysEleven management cluster (`central.py`):

![Context, central stack](../docs/diagrams/central-context.svg)
![Containers, Mimir + Loki](../docs/diagrams/central-container-mimir-loki.svg)
![Containers, Thanos Receive + Loki](../docs/diagrams/central-container-thanos-receive.svg)
![Containers, Thanos Sidecar + Loki](../docs/diagrams/central-container-thanos-sidecar.svg)
![Containers, VictoriaMetrics + VictoriaLogs](../docs/diagrams/central-container-victoria.svg)
