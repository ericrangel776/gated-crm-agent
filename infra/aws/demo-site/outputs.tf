output "site_url" {
  value = "https://${aws_cloudfront_distribution.site.domain_name}"
}

output "bucket_name" {
  value = aws_s3_bucket.site.id
}

output "deploy_role_arn" {
  value = aws_iam_role.deploy.arn
}

output "plan_status" {
  description = "Nothing deploys before this is ACTIVE."
  value       = aws_pricingplanmanager_subscription.site.status
}
