# The CloudNativePG Cluster. Custom resources go through the local `manifests` chart, not
# kubernetes_manifest: that resource needs the CRD at plan time, which fails on a first
# apply that installs the operator in the same run.
locals {
  database = {
    apiVersion = "postgresql.cnpg.io/v1"
    kind       = "Cluster"
    metadata   = { name = "ingest-db", namespace = kubernetes_namespace_v1.ingest.metadata[0].name }
    spec = {
      instances = 3
      imageName = var.postgres_image
      postgresql = {
        shared_preload_libraries = ["timescaledb"]
        parameters = {
          "timescaledb.telemetry_level" = "off"
          max_locks_per_transaction     = "128"
          shared_buffers                = "64MB"
          # Bound WAL on a 1Gi volume (kind's local-path does not enforce the size, a real
          # volume does): at most about max_slot_wal_keep_size + max_wal_size, about 640MB,
          # however long a replica is away. A replica further behind is re-cloned instead.
          max_wal_size           = "256MB"
          wal_keep_size          = "128MB"
          max_slot_wal_keep_size = "384MB"
        }
        synchronous = {
          method = "any"
          number = 1
          # Promote only a replica that is certain to hold every synchronous commit
          # (R + W > N); losing one of three instances still fails over.
          failoverQuorum = true
        }
        extensions = [{ name = "timescaledb-oss", image = { reference = var.timescaledb_image } }]
      }
      bootstrap = {
        initdb = {
          database = "ingest"
          owner    = "ingest"
          # Runs as superuser at bootstrap, before the cluster is ever Ready, so the
          # extension exists before migrations run as the (non-superuser) owner.
          postInitApplicationSQL = ["create extension if not exists timescaledb"]
        }
      }
      affinity = {
        enablePodAntiAffinity = true
        topologyKey           = "kubernetes.io/hostname"
        podAntiAffinityType   = "required"
      }
      resources = {
        requests = { cpu = "100m", memory = "128Mi" }
        limits   = { memory = "384Mi" }
      }
      storage = { size = "1Gi" }
      # The SQL exporter's login (monitoring.tf): reads everything, writes nothing. The
      # instance manager reconciles roles in place, without a restart; no grant lives
      # in a migration.
      managed = {
        roles = [{
          name            = "exporter"
          ensure          = "present"
          login           = true
          inRoles         = ["pg_read_all_data"]
          connectionLimit = 4
          passwordSecret  = { name = kubernetes_secret_v1.exporter.metadata[0].name }
        }]
      }
    }
  }
}

resource "random_password" "exporter" {
  length  = 32
  special = false # it is also embedded in the DSN below, unescaped
}

# username and password for CloudNativePG (it requires a basic-auth Secret); dsn for the
# exporter, through the read-only service (replicas only).
resource "kubernetes_secret_v1" "exporter" {
  metadata {
    name      = "ingest-db-exporter"
    namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  }
  type = "kubernetes.io/basic-auth"
  data = {
    username = "exporter"
    password = random_password.exporter.result
    dsn      = "postgres://exporter:${random_password.exporter.result}@ingest-db-ro.${kubernetes_namespace_v1.ingest.metadata[0].name}.svc.cluster.local:5432/ingest?sslmode=require"
  }
}

resource "helm_release" "database" {
  name       = "ingest-db"
  namespace  = kubernetes_namespace_v1.ingest.metadata[0].name
  chart      = "${path.module}/charts/manifests"
  values     = [yamlencode({ manifests = [local.database] })]
  depends_on = [helm_release.cnpg, kubernetes_secret_v1.exporter]
}

# The application release (its pre-install migrate hook) starts only once the database is
# Ready, so a slow first bootstrap never races the hook's retry budget.
resource "terraform_data" "database_ready" {
  triggers_replace = [helm_release.database.id]
  provisioner "local-exec" {
    command     = "kubectl --kubeconfig \"$KC\" -n \"$NS\" wait cluster/ingest-db --for=condition=Ready --timeout=15m"
    environment = { KC = var.kubeconfig_path, NS = helm_release.database.namespace }
  }
}
