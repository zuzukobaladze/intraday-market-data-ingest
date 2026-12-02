terraform {
  required_version = ">= 1.6"
  required_providers {
    helm = {
      source  = "hashicorp/helm"
      version = "3.3.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "3.6.0"
    }
  }
}

locals {
  # CloudNativePG chart 0.29.2 installs operator 1.30.2 (the chart's appVersion).
  cnpg_chart_version = "0.29.2"
}
