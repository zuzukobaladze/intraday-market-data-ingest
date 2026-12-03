# The application: the chart in deploy/chart/ingest, with one CronJob per entry of the
# jobs file that `make up` renders from the manifests (`ingest render-jobs`). Nothing
# here names a source.
locals {
  chart_dir = "${path.module}/../../chart/ingest"
  # The provider notices a local chart's changes only through its version or values;
  # this hash of every chart file makes any template change an upgrade.
  chart_hash = sha1(join("", [for f in sort(fileset(local.chart_dir, "**")) : filesha1("${local.chart_dir}/${f}")]))
  # Key names are not secret; only the values are.
  has_source_secrets = nonsensitive(length(var.source_secrets) > 0)
}

resource "kubernetes_secret_v1" "source_secrets" {
  count = local.has_source_secrets ? 1 : 0
  metadata {
    name      = "ingest-source-secrets"
    namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  }
  data = var.source_secrets
}

resource "helm_release" "ingest" {
  name      = "ingest"
  namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  chart     = local.chart_dir
  # Includes the migrate hook; the database is Ready before this release starts.
  timeout = 900
  values = [
    file(var.jobs_file),
    yamlencode({
      chartHash         = local.chart_hash
      image             = { repository = "ingest", tag = var.image_tag, id = var.image_id }
      database          = { secretName = "ingest-db-app" }
      s3                = { bucket = local.raw_bucket, endpoint = local.s3_endpoint, secretName = kubernetes_secret_v1.s3.metadata[0].name }
      sourceSecretsName = "ingest-source-secrets" # referenced key by key, optional
      probe             = { enabled = true }
    }),
  ]
  # The monitoring release installs the PrometheusRule CRD the chart's alerts need.
  depends_on = [terraform_data.database_ready, kubernetes_job_v1.raw_bucket, kubernetes_secret_v1.source_secrets, helm_release.monitoring]
}
