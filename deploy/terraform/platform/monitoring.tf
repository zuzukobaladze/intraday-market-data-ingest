# What stands in for a workflow engine's run history: Prometheus with two alerts (a
# CronJob has not succeeded recently; a series is staler than its target) and one Grafana
# board. The alert rules and the dashboard live in the application chart, rendered from
# the same jobs list as the CronJobs, so a new source needs no change here.
#
# kube-prometheus-stack, trimmed for a laptop: no Kubernetes component scraping (etcd,
# scheduler, controller-manager, kube-proxy, and the API server and kubelet, whose
# metrics would dominate Prometheus's memory), no node exporter, none of the chart's
# default rules or dashboards. Kept: the operator, kube-state-metrics (CronJob status),
# one Prometheus, Alertmanager, Grafana. Every container has a small request and a
# limit; the limits add up to about 1.3 GiB with the exporter.
resource "kubernetes_namespace_v1" "monitoring" {
  metadata {
    name = "monitoring"
  }
}

resource "random_password" "grafana_admin" {
  length  = 24
  special = false
}

resource "kubernetes_secret_v1" "grafana_admin" {
  metadata {
    name      = "grafana-admin"
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
  }
  data = {
    admin-user     = "admin"
    admin-password = random_password.grafana_admin.result
  }
}

resource "helm_release" "monitoring" {
  name       = "monitoring"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-prometheus-stack"
  version    = var.kube_prometheus_stack_chart_version
  namespace  = kubernetes_namespace_v1.monitoring.metadata[0].name
  # First install pulls six images.
  timeout = 900
  values = [yamlencode({
    fullnameOverride                   = "monitoring"
    cleanPrometheusOperatorObjectNames = true
    defaultRules                       = { create = false }
    # One switch for every Kubernetes component scraper (etcd, scheduler,
    # controller-manager, kube-proxy, API server, kubelet, CoreDNS).
    kubernetesServiceMonitors = { enabled = false }
    nodeExporter              = { enabled = false }
    prometheusOperator = {
      # The webhook's certificate Job and the operator's TLS come together; a rule the
      # operator rejects is still reported, and the chart tests check the rule shape.
      admissionWebhooks = { enabled = false }
      tls               = { enabled = false }
      resources = {
        requests = { cpu = "20m", memory = "32Mi" }
        limits   = { memory = "96Mi" }
      }
      # Applies to the config-reloader sidecars of Prometheus and Alertmanager.
      prometheusConfigReloader = {
        resources = {
          requests = { cpu = "5m", memory = "16Mi" }
          limits   = { memory = "48Mi" }
        }
      }
    }
    kube-state-metrics = {
      resources = {
        requests = { cpu = "10m", memory = "32Mi" }
        limits   = { memory = "96Mi" }
      }
    }
    prometheus = {
      prometheusSpec = {
        replicas  = 1
        retention = "6h"
        # No storageSpec: an emptyDir; six hours of history is lost with the pod.
        # Select rules, ServiceMonitors and PodMonitors in every namespace, not only those
        # labelled with this release: ours live in `ingest`.
        ruleSelectorNilUsesHelmValues           = false
        serviceMonitorSelectorNilUsesHelmValues = false
        podMonitorSelectorNilUsesHelmValues     = false
        # About 130Mi in use with this trimmed set of targets.
        resources = {
          requests = { cpu = "50m", memory = "128Mi" }
          limits   = { memory = "256Mi" }
        }
      }
    }
    alertmanager = {
      # Alerts are looked at in Prometheus and Grafana; nothing is sent anywhere.
      config = {
        route     = { receiver = "null" }
        receivers = [{ name = "null" }]
      }
      alertmanagerSpec = {
        resources = {
          requests = { cpu = "5m", memory = "24Mi" }
          limits   = { memory = "64Mi" }
        }
      }
    }
    grafana = {
      defaultDashboardsEnabled = false
      testFramework            = { enabled = false }
      admin = {
        existingSecret = kubernetes_secret_v1.grafana_admin.metadata[0].name
        userKey        = "admin-user"
        passwordKey    = "admin-password"
      }
      # The sidecar loads dashboards from ConfigMaps labelled grafana_dashboard in the
      # application's namespace (the chart's ingest-dashboard). The one datasource is
      # provisioned directly instead of by a second sidecar (128Mi saved).
      sidecar = {
        dashboards  = { searchNamespace = kubernetes_namespace_v1.ingest.metadata[0].name }
        datasources = { enabled = false }
        # 96Mi was OOM-killed at start. A CPU limit, like Grafana's below.
        resources = {
          requests = { cpu = "5m", memory = "64Mi" }
          limits   = { cpu = "100m", memory = "128Mi" }
        }
      }
      datasources = {
        "datasources.yaml" = {
          apiVersion = 1
          datasources = [{
            name      = "Prometheus"
            uid       = "prometheus" # the dashboard's panels name this uid
            type      = "prometheus"
            access    = "proxy"
            url       = "http://monitoring-prometheus.monitoring:9090/"
            isDefault = true
            jsonData  = { timeInterval = "30s" }
          }]
        }
      }
      # The chart sets GOMEMLIMIT to 90% of the limit; at 256Mi Grafana 13 never finished
      # starting (garbage collection at the limit) and the liveness probe restarted it;
      # at 384Mi it was OOM-killed on restarts.
      # One of the two exceptions to memory-limits-only (the other is its sidecar above):
      # garbage collection thrashing near the memory limit saturated a node and starved
      # the API server and database probes.
      resources = {
        requests = { cpu = "25m", memory = "160Mi" }
        limits   = { cpu = "500m", memory = "512Mi" }
      }
    }
  })]
  depends_on = [kubernetes_secret_v1.grafana_admin]
}

# CloudNativePG's metrics endpoint on every instance (replication lag and state). The
# operator's own enablePodMonitor is deprecated, so the PodMonitor is declared here.
resource "helm_release" "database_monitoring" {
  name      = "ingest-db-monitoring"
  namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  chart     = "${path.module}/charts/manifests"
  values = [yamlencode({ manifests = [{
    apiVersion = "monitoring.coreos.com/v1"
    kind       = "PodMonitor"
    metadata   = { name = "ingest-db", namespace = kubernetes_namespace_v1.ingest.metadata[0].name }
    spec = {
      selector            = { matchLabels = { "cnpg.io/cluster" = "ingest-db", "cnpg.io/podRole" = "instance" } }
      podMetricsEndpoints = [{ port = "metrics" }]
    }
  }] })]
  depends_on = [helm_release.monitoring, helm_release.database]
}

# Series freshness and run counts from the database, as role `exporter` (database.tf)
# through the read-only service. The DSN, with its password, comes from a Secret.
resource "helm_release" "sql_exporter" {
  name       = "sql-exporter"
  repository = "https://burningalchemist.github.io/sql_exporter/"
  chart      = "sql-exporter"
  version    = var.sql_exporter_chart_version
  namespace  = kubernetes_namespace_v1.ingest.metadata[0].name
  values = [yamlencode({
    # The chart's own service account comes with a Role that reads every Secret in the
    # namespace (for an optional basic-auth feature); the exporter needs none.
    serviceAccount = { create = false }
    env = {
      SQLEXPORTER_TARGET_DSN = { from = { kind = "Secret", name = kubernetes_secret_v1.exporter.metadata[0].name, key = "dsn" } }
    }
    podSecurityContext = { runAsNonRoot = true, runAsUser = 65534, runAsGroup = 65534, seccompProfile = { type = "RuntimeDefault" } }
    securityContext    = { allowPrivilegeEscalation = false, readOnlyRootFilesystem = true, capabilities = { drop = ["ALL"] } }
    resources = {
      requests = { cpu = "10m", memory = "16Mi" }
      limits   = { memory = "64Mi" }
    }
    serviceMonitor = { interval = "30s" }
    config = {
      global = { scrape_timeout = "10s", max_connections = 2, max_idle_connections = 1 }
      # A placeholder the exporter requires at parse time; SQLEXPORTER_TARGET_DSN
      # replaces it before connecting.
      target = { data_source_name = "postgres://replaced-by-env", collectors = ["ingest"] }
      collectors = [{
        collector_name = "ingest"
        metrics = [
          {
            metric_name = "ingest_series_age_seconds"
            type        = "gauge"
            help        = "Seconds since a new value of the series was last learned (newest known_at). No sample for a series with no rows."
            key_labels  = ["source", "dataset", "area", "variable"]
            values      = ["age_seconds"]
            query       = "select source, dataset, area, variable, age_seconds from series_staleness where age_seconds is not null"
          },
          {
            metric_name = "ingest_series_freshness_target_seconds"
            type        = "gauge"
            help        = "The manifest's freshness for the series, in seconds."
            key_labels  = ["source", "dataset", "area", "variable"]
            values      = ["target_seconds"]
            query       = "select source, dataset, area, variable, target_seconds from series_staleness where target_seconds is not null"
          },
          {
            metric_name = "ingest_runs_total"
            type        = "counter"
            help        = "Finished runs by outcome."
            key_labels  = ["source", "dataset", "outcome"]
            values      = ["runs"]
            query_ref   = "runs"
          },
          {
            metric_name = "ingest_rows_inserted_total"
            type        = "counter"
            help        = "Observation rows inserted by finished runs."
            key_labels  = ["source", "dataset", "outcome"]
            values      = ["rows_inserted"]
            query_ref   = "runs"
          },
        ]
        # shortcut: counts every row of ingest_run on each scrape (about 200k rows a
        # year at today's schedules); add an index on finished_at and count a window
        # when the scrape slows.
        queries = [{
          query_name = "runs"
          query      = "select source, dataset, outcome, count(*)::float8 as runs, coalesce(sum(rows_inserted), 0)::float8 as rows_inserted from ingest_run where outcome is not null group by source, dataset, outcome"
        }]
      }]
    }
  })]
  # The ServiceMonitor CRD comes with the stack; the view with migration 0004, which the
  # application release's migrate hook applies.
  depends_on = [helm_release.monitoring, helm_release.ingest]
}
