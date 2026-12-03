# Stage 1: the kind cluster. Its kubeconfig goes to a git-ignored file next to this
# stage, never into ~/.kube/config; every later command passes that file explicitly.
resource "kind_cluster" "ingest" {
  name       = "ingest"
  node_image = local.node_image
  # Absolute and ForceNew: moving the checkout plans a cluster replacement.
  kubeconfig_path = abspath("${path.module}/kubeconfig")
  wait_for_ready  = true

  kind_config {
    kind        = "Cluster"
    api_version = "kind.x-k8s.io/v1alpha4"

    node {
      role = "control-plane"
    }
    # Three workers so the three database instances each get their own node.
    node {
      role = "worker"
    }
    node {
      role = "worker"
    }
    node {
      role = "worker"
    }
  }
}
