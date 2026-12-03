output "s3_endpoint" {
  description = "In-cluster S3 endpoint of the object store (AWS_ENDPOINT_URL_S3 for the application)."
  value       = local.s3_endpoint
}

output "raw_bucket" {
  description = "Bucket of the raw store (INGEST_RAW_S3_BUCKET for the application)."
  value       = local.raw_bucket
}
