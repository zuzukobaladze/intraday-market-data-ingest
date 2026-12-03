output "kubeconfig_path" {
  description = "Project-local kubeconfig of the kind cluster; pass it to every kubectl, helm and stage-2 call."
  value       = kind_cluster.ingest.kubeconfig_path
}
