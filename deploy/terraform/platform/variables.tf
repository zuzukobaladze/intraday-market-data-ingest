variable "kubeconfig_path" {
  description = "Kubeconfig written by stage 1 (deploy/terraform/cluster). `make up` passes it; ~/.kube/config is never read."
  type        = string
}

variable "postgres_image" {
  description = "CloudNativePG operand image: PostgreSQL 18 on Debian trixie, no extensions baked in."
  type        = string
  default     = "ghcr.io/cloudnative-pg/postgresql:18.7-system-trixie@sha256:bd21f0fc02b23e32e05f17102d6facd6c55c5fcde38687b2c1ccbeebd306788f"
}

variable "timescaledb_image" {
  description = "TimescaleDB extension image mounted by the operator; must match the operand's PostgreSQL major, distribution and architecture. Same TimescaleDB version as `make db` and CI."
  type        = string
  default     = "ghcr.io/cloudnative-pg/timescaledb-oss:2.32.0-202611301201-18-trixie@sha256:ed7f34dd1689e1de50a645a5952cfc631b6f1285e3d464b4d81b56e994e91d9f"
}

variable "cnpg_chart_version" {
  description = "CloudNativePG Helm chart. 0.29.2 installs operator 1.30.2 (the chart's appVersion)."
  type        = string
  default     = "0.29.2"
}

variable "kube_prometheus_stack_chart_version" {
  description = "kube-prometheus-stack Helm chart (https://prometheus-community.github.io/helm-charts). 94.4.0 ships Prometheus Operator 0.95.2, Prometheus 3.16.0, Alertmanager 0.35.1, Grafana 13.3.2, kube-state-metrics 2.20.0; the chart version pins every image tag."
  type        = string
  default     = "94.4.0"
}

variable "sql_exporter_chart_version" {
  description = "burningalchemist/sql_exporter Helm chart (https://burningalchemist.github.io/sql_exporter/). 0.18.16 ships sql_exporter 0.24.14."
  type        = string
  default     = "0.18.16"
}

variable "seaweedfs_chart_version" {
  description = "Official SeaweedFS Helm chart (https://seaweedfs.github.io/seaweedfs/helm). 4.56.0 ships SeaweedFS 4.56."
  type        = string
  default     = "4.56.0"
}

variable "seaweedfs_image" {
  description = "SeaweedFS image for every object-store pod: the same 4.56 as `make s3`, where the raw-store S3 tests run."
  type        = string
  default     = "docker.io/chrislusf/seaweedfs:4.56@sha256:01e431db4f26c46be5c9a038e52931e7a067066b4d1fa3cbf08f720481f8466d"
}

variable "aws_cli_image" {
  description = "S3 client for the bucket Job."
  type        = string
  default     = "docker.io/amazon/aws-cli:2.40.3@sha256:33a16c53ea442e918b58df67301ad76a8fb57082c39f7e78753b898c3f3e87c2"
}

variable "image_tag" {
  description = "Tag of the application image `ingest:<tag>` that `make up` built and loaded into kind."
  type        = string
}

variable "image_id" {
  description = "ID of that image (`docker image inspect -f '{{.Id}}'`): any content change upgrades the release, which re-runs the migrate hook, even under the same tag."
  type        = string
}

variable "jobs_file" {
  description = "YAML from `ingest render-jobs` (`jobs:` list) that `make up` writes to a git-ignored file; the chart's CronJobs."
  type        = string
}

variable "source_secrets" {
  description = "Credentials for sources that need one, as INGEST_SECRET_<SOURCE_ID>_* environment variables; each source gets only the key its manifest names. Set only in an untracked terraform.tfvars; empty means no Secret."
  type        = map(string)
  default     = {}
  sensitive   = true
  validation {
    condition     = alltrue([for k in keys(var.source_secrets) : can(regex("^INGEST_SECRET_[A-Z0-9_]+$", k))])
    error_message = "Every source_secrets key must match ^INGEST_SECRET_[A-Z0-9_]+$."
  }
}
