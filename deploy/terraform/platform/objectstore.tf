# The raw store: SeaweedFS behind one S3 endpoint, laid out so that losing any one worker
# loses no object and keeps the endpoint up.
#   - 3 masters (raft quorum survives one loss), one per worker.
#   - 3 volume servers, one per worker, replication "001": every object gets one extra
#     copy on another server in the same rack. No rack or data center is set, so all
#     three are servers in one rack, and the two copies always sit on two nodes.
#   - 2 filers, each with its own embedded store (leveldb2 on its volume); filers
#     replay each other's metadata changes, so either one serves every bucket and
#     object. Each filer runs the S3 gateway; the chart's `seaweedfs-s3` Service
#     balances over the ready ones. The filers sync asynchronously, so a write-once put
#     (IfNoneMatch) is not linearizable across them; raw keys are unique per run and
#     versioning keeps every version, so no bytes can be lost.
# kind's volumes are node-local, so a pod never moves to another node: the chart's
# default required anti-affinity keeps one master, volume server and filer per node.
locals {
  s3_endpoint = "http://seaweedfs-s3.${kubernetes_namespace_v1.ingest.metadata[0].name}.svc.cluster.local:8333"
  raw_bucket  = "ingest-raw"
  # The gateway's identities file. The key pair is the only identity: with identities
  # configured, an unsigned request is refused. (The chart's own generated config would
  # add a second, read-only identity.)
  s3_config = jsonencode({
    identities = [{
      name        = "ingest"
      credentials = [{ accessKey = random_password.s3_access_key.result, secretKey = random_password.s3_secret_key.result }]
      actions     = ["Admin", "Read", "Write", "List"]
    }]
  })
  # Labels the chart puts on every SeaweedFS pod (masters, volume servers, filers).
  seaweedfs_pods = { "app.kubernetes.io/name" = "seaweedfs", "app.kubernetes.io/instance" = helm_release.seaweedfs.name }
}

resource "random_password" "s3_access_key" {
  length  = 20
  special = false
}

resource "random_password" "s3_secret_key" {
  length  = 40
  special = false
}

# What the application reads: each key, one by one (secretKeyRef).
resource "kubernetes_secret_v1" "s3" {
  metadata {
    name      = "ingest-s3"
    namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  }
  data = {
    AWS_ACCESS_KEY_ID     = random_password.s3_access_key.result
    AWS_SECRET_ACCESS_KEY = random_password.s3_secret_key.result
  }
}

resource "kubernetes_secret_v1" "s3_config" {
  metadata {
    name      = "seaweedfs-s3-config"
    namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  }
  data = {
    seaweedfs_s3_config = local.s3_config
  }
}

resource "helm_release" "seaweedfs" {
  name       = "seaweedfs"
  repository = "https://seaweedfs.github.io/seaweedfs/helm"
  chart      = "seaweedfs"
  version    = var.seaweedfs_chart_version
  namespace  = kubernetes_namespace_v1.ingest.metadata[0].name
  # First install pulls the image on three nodes and waits for raft and the filers.
  timeout = 900
  values = [yamlencode({
    global = {
      seaweedfs = {
        # Its only use is letting the pods delete pods cluster-wide; nothing here needs it.
        createClusterRole            = false
        automountServiceAccountToken = false
        # Sets the master's defaultReplication and the filer's defaultReplicaPlacement.
        enableReplication    = true
        replicationPlacement = "001"
      }
    }
    master = {
      replicas      = 3
      imageOverride = var.seaweedfs_image
      # Small volumes, so a few objects do not reserve gigabytes on a laptop.
      volumeSizeLimitMB = 128
      data              = { type = "persistentVolumeClaim", size = "1Gi", storageClass = "standard" }
      logs              = { type = "" }
      # GOMEMLIMIT makes the Go runtime collect garbage before the container limit.
      extraEnvironmentVars = { GOMEMLIMIT = "64MiB" }
      resources = {
        requests = { cpu = "25m", memory = "48Mi" }
        limits   = { memory = "80Mi" }
      }
    }
    volume = {
      replicas      = 3
      imageOverride = var.seaweedfs_image
      # At most 16 volumes of 128 MB, 2 GB per server. kind's storage class does not
      # enforce the 2Gi claim, and all nodes share the Docker VM's disk.
      dataDirs             = [{ name = "data", type = "persistentVolumeClaim", size = "2Gi", storageClass = "standard", maxVolumes = 16 }]
      resizeHook           = { enabled = false }
      extraEnvironmentVars = { GOMEMLIMIT = "76MiB" }
      resources = {
        requests = { cpu = "25m", memory = "48Mi" }
        limits   = { memory = "96Mi" }
      }
    }
    filer = {
      replicas      = 2
      imageOverride = var.seaweedfs_image
      data          = { type = "persistentVolumeClaim", size = "1Gi", storageClass = "standard" }
      logs          = { type = "" }
      s3 = {
        enabled              = true
        enableAuth           = true
        existingConfigSecret = kubernetes_secret_v1.s3_config.metadata[0].name
      }
      # The identities file is read at start: a new key pair must restart the filers.
      podAnnotations = { "checksum/ingest-s3-config" = nonsensitive(sha256(local.s3_config)) }
      # Out of the Service after 45s of failures, not the chart's 25 minutes. The probe
      # stays HTTP on the filer port (same process as the gateway): the chart can point
      # it at 8333 only as a TCP check, which a hung process still passes.
      readinessProbe = { failureThreshold = 3 }
      # The filer also runs the S3 gateway: the largest of the three (about 150Mi without GOMEMLIMIT).
      extraEnvironmentVars = { GOMEMLIMIT = "192MiB" }
      resources = {
        requests = { cpu = "50m", memory = "160Mi" }
        limits   = { memory = "240Mi" }
      }
    }
  })]
  depends_on = [kubernetes_secret_v1.s3_config]
}

# Only the S3 port is authenticated. The filer API (8888), volume servers (8080), masters
# (9333) and their gRPC and metrics ports take unsigned requests, and the filer API could
# overwrite or delete raw objects past S3 versioning. So other pods reach only 8333;
# SeaweedFS pods reach each other on every port. Today nothing else needs in (the
# application and the bucket Job use S3); a metrics scraper added later needs its own rule.
resource "kubernetes_network_policy_v1" "seaweedfs" {
  metadata {
    name      = "seaweedfs"
    namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  }
  spec {
    pod_selector {
      match_labels = local.seaweedfs_pods
    }
    policy_types = ["Ingress"]
    ingress {
      from {
        pod_selector {
          match_labels = local.seaweedfs_pods
        }
      }
    }
    ingress {
      ports {
        port     = "8333"
        protocol = "TCP"
      }
    }
  }
}

# Creates the bucket and turns versioning on. Safe to re-run: it creates the bucket only
# when it is missing and never deletes or resets anything.
resource "kubernetes_job_v1" "raw_bucket" {
  metadata {
    name      = "ingest-raw-bucket"
    namespace = kubernetes_namespace_v1.ingest.metadata[0].name
  }
  spec {
    backoff_limit = 6
    template {
      metadata {}
      spec {
        restart_policy                  = "Never"
        automount_service_account_token = false
        container {
          name  = "bucket"
          image = var.aws_cli_image
          command = ["/bin/sh", "-ec", <<-EOT
            aws configure set default.s3.addressing_style path
            aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null || aws s3api create-bucket --bucket "$BUCKET"
            aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
            status=$(aws s3api get-bucket-versioning --bucket "$BUCKET" --query Status --output text)
            echo "$BUCKET versioning $status"
            test "$status" = Enabled
          EOT
          ]
          env {
            name  = "BUCKET"
            value = local.raw_bucket
          }
          env {
            name  = "AWS_ENDPOINT_URL_S3"
            value = local.s3_endpoint
          }
          env {
            name  = "AWS_DEFAULT_REGION"
            value = "us-east-1"
          }
          env {
            name  = "AWS_CONFIG_FILE"
            value = "/tmp/aws-config"
          }
          env_from {
            secret_ref {
              name = kubernetes_secret_v1.s3.metadata[0].name
            }
          }
          resources {
            requests = { cpu = "50m", memory = "64Mi" }
            limits   = { memory = "192Mi" }
          }
        }
      }
    }
  }
  wait_for_completion = true
  timeouts {
    create = "10m"
  }
  depends_on = [helm_release.seaweedfs]
}
