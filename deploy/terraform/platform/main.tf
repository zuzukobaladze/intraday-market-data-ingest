# Stage 2: everything inside the kind cluster. It reads only the kubeconfig file that
# stage 1 wrote, passed in as a variable.
provider "kubernetes" {
  config_path = var.kubeconfig_path
}

provider "helm" {
  kubernetes = {
    config_path = var.kubeconfig_path
  }
}

resource "kubernetes_namespace_v1" "ingest" {
  metadata {
    name = "ingest"
  }
}

resource "helm_release" "cnpg" {
  name             = "cnpg"
  repository       = "https://cloudnative-pg.github.io/charts"
  chart            = "cloudnative-pg"
  version          = local.cnpg_chart_version
  namespace        = "cnpg-system"
  create_namespace = true
  values = [yamlencode({
    # The operator performs failover, so it must survive the node it runs on: two
    # replicas (built-in leader election) that never share a node.
    replicaCount = 2
    affinity = {
      podAntiAffinity = {
        requiredDuringSchedulingIgnoredDuringExecution = [{
          labelSelector = { matchLabels = { "app.kubernetes.io/name" = "cloudnative-pg" } }
          topologyKey   = "kubernetes.io/hostname"
        }]
      }
    }
    resources = {
      requests = { cpu = "50m", memory = "64Mi" }
      limits   = { memory = "256Mi" }
    }
  })]
}
