output "alb_dns_name" { value = aws_lb.alb.dns_name }
output "acm_validation_records" {
  value = [for o in aws_acm_certificate.cert.domain_validation_options : { name = o.resource_record_name, type = o.resource_record_type, value = o.resource_record_value }]
}
output "ecr_repository_url" { value = aws_ecr_repository.app.repository_url }
output "bucket" { value = aws_s3_bucket.assets.bucket }
output "db_endpoint" { value = aws_db_instance.db.address }
output "db_master_secret_arn" { value = aws_db_instance.db.master_user_secret[0].secret_arn }
output "secret_names" { value = [for s in aws_secretsmanager_secret.app : s.name] }
output "cluster" { value = aws_ecs_cluster.main.name }
