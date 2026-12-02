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
