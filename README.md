# mimir-sizer

Collects the inputs from Grafana Mimir's
[capacity planning guide](https://grafana.com/docs/mimir/latest/manage/run-production-environment/planning-capacity/)
via any Prometheus-compatible query API and prints a Markdown sizing report for
**microservices** and **monolithic** mode, plus the samples/s Alloy sends via
`prometheus.remote_write` and the log entries/bytes per second it sends via `loki.write`.

## Usage

```sh
go build -o mimir-sizer .

# Query an existing Prometheus (or Mimir: --prom-url http://mimir/prometheus --tenant <org>)
kubectl port-forward svc/prometheus 9090 &
./mimir-sizer --prom-url http://localhost:9090 > report.md

# Offline calculator
./mimir-sizer --active-series 2000000 --scrape-interval 30s --qps 50
```

Every input can be set by flag, env (`PROM_URL`, `PROM_TENANT`, `PROM_TOKEN`, `PROM_USERNAME`, `PROM_PASSWORD`)
or YAML config (`--config file.yaml`, default `$XDG_CONFIG_HOME/mimir-sizer/config.yaml`; keys = flag names).
A flag value > 0 wins over a query. `./mimir-sizer --help` lists all flags.

## Where inputs come from

All queried values are the **peak** over `--window` (default 24h, 1m resolution). First query with data wins;
the report states the source of each value.

| Input | Queries, in order |
|---|---|
| Active series | Alloy `prometheus_remote_write_wal_storage_active_series`, `prometheus_tsdb_head_series`, Mimir `cortex_ingester_memory_series / RF` |
| Samples/s | Alloy `prometheus_remote_storage_{samples,histograms}_total` (filtered by `--mimir-url-regex`), the same for Prometheus remote_write, Mimir `cortex_distributor_received_samples_total`, `prometheus_tsdb_head_samples_appended_total`; else `series / scrape interval` |
| Scrape interval | flag; else measured `series / samples/s`; else 15s. Overriding series or samples/s rescales the other with this interval |
| Queries/s | Mimir `cortex_query_frontend_queries_total{op=~"query\|query_range"}`, Prometheus `prometheus_http_requests_total` |
| Rule evals/s | `cortex_prometheus_rule_evaluations_total`, `prometheus_rule_evaluations_total` |
| Alerts | `alertmanager_alerts_received_total`, `alertmanager_alerts` (and `cortex_` variants) |
| Cache evictions | `memcached_items_evicted_total` |

Alloy comes first because it scrapes each target once per cluster. Duplicates are counted once: Alloy self-metrics
per `(cluster, pod, component_id)` (they are often scraped twice, by `integrations/alloy` and a ServiceMonitor),
Prometheus HA pairs per `(cluster, namespace, job)` (Mimir's HA tracker keeps one replica).
`--cluster` (dashboard: **Cluster**) is a regex on the `cluster` label, so one source such as the Mimir Alloy writes to
can size one cluster or all of them together; `.*` also matches series without the label.

Alloy throughput needs Alloy's own metrics in the queried source (`prometheus.exporter.self` or a scrape of
`:12345/metrics`). Narrow them with `--alloy-selector 'job="integrations/alloy"'`.

## Grafana dashboard

`deploy/grafana/` renders the same report in Grafana for a selectable Prometheus datasource.
Peaks are taken over the dashboard time range; the CLI flags become dashboard variables
(replication factor, retention, Alloy matchers, Mimir URL regex, `Override:` textboxes, `0` = measured).

```sh
kubectl apply -k deploy/grafana   # ConfigMap (sidecar label grafana_dashboard=1) + GrafanaDashboard CR
```

- The ConfigMap is picked up by the Grafana sidecar (kube-prometheus-stack), folder `Mimir` via the `grafana_folder` annotation.
- The `GrafanaDashboard` (grafana-operator v5) reads the same ConfigMap via `configMapRef`. Adjust its
  `instanceSelector` to your Grafana CR's labels. If a cluster runs both sidecar and operator against the same
  Grafana, the dashboard is imported twice — drop the one you don't use.
- Without Kubernetes, import `deploy/grafana/mimir-sizer-dashboard.json` in the Grafana UI.
- The JSON is generated: edit `cmd/dashgen`, then `go generate ./...` (a test fails on drift).
- Textbox values are interpolated raw except that `\` and `'` get escaped by the Prometheus datasource, so avoid backslashes in the regex variables.

## Caveats

- Inputs that are neither set nor found are `0` (shown as `unknown`), so e.g. querier sizing comes out as 0.
  Set `--qps` for a new setup.
- Dedup assumes the label names above. A Prometheus pair without `namespace`/`job`, or Alloy without `pod`, is summed.
- Ratios are the doc's minimums for one tenant and default config. The `+50%` columns add the doc's headroom for traffic peaks.
  Ruler is sized for internal mode. Store-gateway disk scales with `--retention-days` and the scrape interval
  (about 13 GB per 1M series at 15s/365d).

## Sizing plan

`plan/` holds the scripts behind the concrete plan for our clusters: Mimir and Loki pods per component, node
packing, and an EKS variant with cost checked against the AWS Pricing Calculator, and C4 diagrams. See [plan/README.md](plan/README.md).
