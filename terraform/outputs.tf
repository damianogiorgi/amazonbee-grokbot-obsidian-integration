output "bucket_name" {
  value = aws_s3_bucket.export.bucket
}

output "bucket_arn" {
  value = aws_s3_bucket.export.arn
}

output "pipeline_policy_arn" {
  value = aws_iam_policy.pipeline.arn
}

output "bedrock_project_arn" {
  value = local.project_arn
}

output "env_snippet" {
  description = "Values to copy into the environment file, for example /etc/bee-grokbot-export/bee-grokbot-export.env"
  value       = <<-EOT
    AWS_REGION=${var.region}
    S3_BUCKET=${aws_s3_bucket.export.bucket}
    S3_PREFIX=${var.export_prefix}
    BEDROCK_MODEL_ID=${var.bedrock_inference_profile_id}
    BEDROCK_PROJECT_ID=${var.bedrock_project_id}
  EOT
}
