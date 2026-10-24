# YouTubeFactory PRIVATE CLOUD BETA (AWS) — resources from docs/saas/CLOUD_BETA_PLAN.md.
# WRITTEN FOR REVIEW. NOT APPLIED. `terraform apply` creates BILLABLE resources and needs the owner's explicit approval.
# Secret VALUES are never in this code or in Terraform state: secret containers are created here, values are put with the AWS CLI
# afterwards; the RDS master password is managed by RDS in Secrets Manager (manage_master_user_password).

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.70" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = "youtubefactory", environment = var.environment, managed_by = "terraform" } }
}

data "aws_availability_zones" "az" { state = "available" }
data "aws_caller_identity" "me" {}

locals {
  name = "ytf-${var.environment}"
  azs  = slice(data.aws_availability_zones.az.names, 0, 2)
}

# ------------------------------------------------------------------ network: public (ALB, egress proxy) + private (app, db), NO NAT
resource "aws_vpc" "main" {
  cidr_block           = "10.40.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = local.name }
}

resource "aws_internet_gateway" "igw" { vpc_id = aws_vpc.main.id }

resource "aws_subnet" "public" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.40.${count.index}.0/24"
  availability_zone = local.azs[count.index]
  tags              = { Name = "${local.name}-public-${count.index}" }
}

resource "aws_subnet" "private" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.40.${count.index + 10}.0/24"
  availability_zone = local.azs[count.index]
  tags              = { Name = "${local.name}-private-${count.index}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.igw.id
  }
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# private route table has NO default route: tasks in private subnets cannot reach the internet except via the egress proxy
resource "aws_route_table" "private" { vpc_id = aws_vpc.main.id }

resource "aws_route_table_association" "private" {
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# ------------------------------------------------------------------ security groups
resource "aws_security_group" "alb" {
  name   = "${local.name}-alb"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = [aws_vpc.main.cidr_block]
  }
}

resource "aws_security_group" "app" {
  name   = "${local.name}-app"
  vpc_id = aws_vpc.main.id
  ingress {
    description     = "web from the ALB only"
    from_port       = 8080
    to_port         = 8080
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }
  egress {
    description = "inside the VPC only (db, proxy, VPC endpoints); no internet route exists anyway"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [aws_vpc.main.cidr_block]
  }
  egress {
    description     = "S3 gateway endpoint"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    prefix_list_ids = [aws_vpc_endpoint.s3.prefix_list_id]
  }
}

resource "aws_security_group" "proxy" {
  name   = "${local.name}-egress-proxy"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port       = 3128
    to_port         = 3128
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
  egress {
    description = "allowlisted HTTPS destinations are enforced by the proxy itself"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "DNS (VPC resolver)"
    from_port   = 53
    to_port     = 53
    protocol    = "udp"
    cidr_blocks = [aws_vpc.main.cidr_block]
  }
}

resource "aws_security_group" "db" {
  name   = "${local.name}-db"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
}

resource "aws_security_group" "endpoints" {
  name   = "${local.name}-endpoints"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id, aws_security_group.proxy.id]
  }
}

# ------------------------------------------------------------------ VPC endpoints (private access to AWS APIs without NAT)
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
}

resource "aws_vpc_endpoint" "interface" {
  for_each            = toset(["secretsmanager", "ecr.api", "ecr.dkr", "logs"])
  vpc_id              = aws_vpc.main.id
  service_name        = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = aws_subnet.private[*].id
  security_group_ids  = [aws_security_group.endpoints.id]
  private_dns_enabled = true
}

# ------------------------------------------------------------------ object storage: private, versioned, encrypted, lifecycle
resource "random_id" "bucket" { byte_length = 4 }

resource "aws_s3_bucket" "assets" {
  bucket        = "youtubefactory-${var.environment}-private-${random_id.bucket.hex}"
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "assets" {
  bucket                  = aws_s3_bucket.assets.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "assets" {
  bucket = aws_s3_bucket.assets.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

resource "aws_s3_bucket_versioning" "assets" {
  bucket = aws_s3_bucket.assets.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "assets" {
  bucket = aws_s3_bucket.assets.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "assets" {
  bucket = aws_s3_bucket.assets.id
  rule {
    id     = "abort-incomplete-multipart"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload { days_after_initiation = 7 }
  }
  rule {
    id     = "noncurrent-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration { noncurrent_days = 30 }
  }
  rule {
    id     = "working-files"
    status = "Enabled"
    filter { prefix = "ws/" }
    expiration { days = 3650 } # placeholder: per-kind expiry is enforced by the app; working/ objects are deleted after upload
  }
}

resource "aws_s3_bucket_policy" "assets" {
  bucket = aws_s3_bucket.assets.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "DenyInsecureTransport", Effect = "Deny", Principal = "*", Action = "s3:*",
      Resource = [aws_s3_bucket.assets.arn, "${aws_s3_bucket.assets.arn}/*"], Condition = { Bool = { "aws:SecureTransport" = "false" } } }
    ]
  })
  depends_on = [aws_s3_bucket_public_access_block.assets]
}

# ------------------------------------------------------------------ PostgreSQL 16: private, encrypted, PITR, managed password
resource "aws_db_subnet_group" "db" {
  name       = "${local.name}-db"
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_db_instance" "db" {
  identifier                  = "${local.name}-pg"
  engine                      = "postgres"
  engine_version              = "16"
  instance_class              = var.db_instance_class
  allocated_storage           = 20
  storage_type                = "gp3"
  storage_encrypted           = true
  db_name                     = "youtubefactory"
  username                    = "ytf_admin"
  manage_master_user_password = true # password generated + stored by RDS in Secrets Manager (never in Terraform state)
  db_subnet_group_name        = aws_db_subnet_group.db.name
  vpc_security_group_ids      = [aws_security_group.db.id]
  publicly_accessible         = false
  multi_az                    = false
  backup_retention_period     = 7 # automated backups + point-in-time restore
  deletion_protection         = true
  skip_final_snapshot         = false
  final_snapshot_identifier   = "${local.name}-pg-final"
  auto_minor_version_upgrade  = true
  copy_tags_to_snapshot       = true
}

# ------------------------------------------------------------------ secrets (containers only; values set with the AWS CLI)
resource "aws_secretsmanager_secret" "app" {
  for_each = toset(["TOKEN_ENCRYPTION_KEY", "SESSION_SECRET", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "GOOGLE_CLIENT_ID",
  "GOOGLE_CLIENT_SECRET", "EMAIL_PROVIDER_KEY", "OPENAI_API_KEY"])
  name                    = "${local.name}/${each.key}"
  recovery_window_in_days = 7
}

# ------------------------------------------------------------------ container registry
resource "aws_ecr_repository" "app" {
  name                 = "youtubefactory-saas"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
  encryption_configuration { encryption_type = "AES256" }
}

# ------------------------------------------------------------------ TLS + load balancer
resource "aws_acm_certificate" "cert" {
  domain_name       = var.domain
  validation_method = "DNS"
  lifecycle { create_before_destroy = true }
}

resource "aws_lb" "alb" {
  name                       = "${local.name}-alb"
  load_balancer_type         = "application"
  subnets                    = aws_subnet.public[*].id
  security_groups            = [aws_security_group.alb.id]
  drop_invalid_header_fields = true
  idle_timeout               = 120
}

resource "aws_lb_target_group" "web" {
  name        = "${local.name}-web"
  port        = 8080
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = aws_vpc.main.id
  health_check {
    path    = "/health"
    matcher = "200"
  }
}

resource "aws_lb_listener" "https" {
  load_balancer_arn = aws_lb.alb.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = aws_acm_certificate.cert.arn
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.web.arn
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.alb.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type = "redirect"
    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}

# ------------------------------------------------------------------ IAM: execution role (pull image, read secrets), task role (bucket only)
data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${local.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "execution_secrets" {
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["secretsmanager:GetSecretValue"],
    Resource = concat([for s in aws_secretsmanager_secret.app : s.arn], [aws_db_instance.db.master_user_secret[0].secret_arn]) }]
  })
}

resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy" "task_bucket" {
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = aws_s3_bucket.assets.arn },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"], Resource = "${aws_s3_bucket.assets.arn}/*" }
    ]
  })
}

# ------------------------------------------------------------------ logs + alarms
resource "aws_cloudwatch_log_group" "app" {
  for_each          = toset(["web", "worker", "scheduler", "egress-proxy", "jobs"])
  name              = "/${local.name}/${each.key}"
  retention_in_days = 14
}

resource "aws_sns_topic" "alerts" { name = "${local.name}-alerts" }

resource "aws_sns_topic_subscription" "alerts_email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_metric_alarm" "web_5xx" {
  alarm_name          = "${local.name}-web-5xx"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.alb.arn_suffix }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "db_storage" {
  alarm_name          = "${local.name}-db-free-storage"
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.db.identifier }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 2147483648
  comparison_operator = "LessThanThreshold"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# ------------------------------------------------------------------ ECS (Fargate): web, worker, scheduler, egress proxy
resource "aws_ecs_cluster" "main" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

locals {
  image = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
  common_env = [
    { name = "APP_MODE", value = "saas" }, { name = "APP_ENV", value = var.environment },
    { name = "PUBLIC_BASE_URL", value = "https://${var.domain}" }, { name = "CORS_ORIGINS", value = "https://${var.domain}" },
    { name = "GOOGLE_REDIRECT_URI", value = "https://${var.domain}/api/oauth/youtube/callback" },
    { name = "SECURE_COOKIES", value = "true" }, { name = "SIGNUP_MODE", value = "invite_only" }, { name = "ADMIN_EMAILS", value = var.admin_email },
    { name = "TRUSTED_PROXY_CIDRS", value = join(",", aws_subnet.public[*].cidr_block) },
    { name = "DB_HOST", value = aws_db_instance.db.address }, { name = "DB_PORT", value = "5432" }, { name = "DB_NAME", value = "youtubefactory" },
    { name = "STORAGE_BACKEND", value = "s3" }, { name = "OBJECT_STORAGE_BUCKET", value = aws_s3_bucket.assets.bucket },
    { name = "OBJECT_STORAGE_REGION", value = var.region }, { name = "OBJECT_STORAGE_SSE", value = "AES256" },
    { name = "YOUTUBE_MODE", value = var.youtube_mode }, { name = "YOUTUBE_REAL_TEST_CHANNEL_IDS", value = var.youtube_test_channel_ids },
    { name = "YOUTUBE_BLOCKED_CHANNEL_IDS", value = "UCWlvSA0Pl8dR5vcouJv0l0g" }, { name = "YOUTUBE_DERIVED_ANALYTICS_ENABLED", value = "false" },
    { name = "EMAIL_MODE", value = "sandbox" }, { name = "EMAIL_PROVIDER", value = var.email_provider }, { name = "EMAIL_FROM", value = var.email_from },
    { name = "EMAIL_SANDBOX_ALLOWLIST", value = var.email_allowlist },
    { name = "FACTORY_ENGINE", value = var.factory_engine },
    { name = "BETA_MAX_USERS", value = "5" }, { name = "BETA_MAX_TOTAL_CHANNELS", value = "5" }, { name = "BETA_MAX_CONCURRENT_JOBS", value = "1" },
    { name = "BETA_MAX_DAILY_GENERATIONS", value = "5" }, { name = "PLATFORM_MAX_PAID_GENERATIONS_PER_DAY", value = "3" },
    { name = "PLATFORM_MAX_COST_PER_VIDEO_USD", value = "0.75" }, { name = "PLATFORM_MAX_DAILY_SPEND_USD", value = "2.00" },
    { name = "PLATFORM_MAX_TOTAL_STAGING_SPEND_USD", value = "10.00" }, { name = "PLATFORM_MAX_AI_IMAGE_SPEND_PER_DAY_USD", value = "0.50" },
    { name = "FEATURE_AI_VISUALS", value = "false" },
    { name = "HTTPS_PROXY", value = "http://egress-proxy.${local.name}.internal:3128" },
    { name = "NO_PROXY", value = "${aws_db_instance.db.address},s3.${var.region}.amazonaws.com,.s3.${var.region}.amazonaws.com,secretsmanager.${var.region}.amazonaws.com,169.254.170.2" }
  ]
  common_secrets = concat(
    [for k, s in aws_secretsmanager_secret.app : { name = k, valueFrom = s.arn }],
    [{ name = "DB_USER", valueFrom = "${aws_db_instance.db.master_user_secret[0].secret_arn}:username::" },
    { name = "DB_PASSWORD", valueFrom = "${aws_db_instance.db.master_user_secret[0].secret_arn}:password::" }]
  )
  roles = {
    web       = { cpu = 512, memory = 1024, command = ["python", "-m", "saas.bootstrap", "web"], storage = 21 }
    worker    = { cpu = 2048, memory = 4096, command = ["python", "-m", "saas.bootstrap", "worker"], storage = 30 }
    scheduler = { cpu = 256, memory = 512, command = ["python", "-m", "saas.bootstrap", "scheduler"], storage = 21 }
  }
}

resource "aws_ecs_task_definition" "app" {
  for_each                 = local.roles
  family                   = "${local.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  ephemeral_storage { size_in_gib = each.value.storage }
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  volume { name = "tmp" }
  volume { name = "work" }
  container_definitions = jsonencode([{
    name                   = each.key
    image                  = local.image
    command                = each.value.command
    essential              = true
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    linuxParameters        = { capabilities = { drop = ["ALL"] }, initProcessEnabled = true }
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp" }, { sourceVolume = "work", containerPath = "/work" }]
    portMappings           = each.key == "web" ? [{ containerPort = 8080, protocol = "tcp" }] : []
    environment            = concat(local.common_env, [{ name = "PORT", value = "8080" }, { name = "YTF_ROLE", value = each.key }, { name = "WORK_ROOT", value = "/work" }])
    secrets                = local.common_secrets
    logConfiguration = { logDriver = "awslogs", options = { "awslogs-group" = aws_cloudwatch_log_group.app[each.key].name,
    "awslogs-region" = var.region, "awslogs-stream-prefix" = each.key } }
  }])
}

resource "aws_ecs_service" "app" {
  for_each        = local.roles
  name            = each.key
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.app[each.key].arn
  desired_count   = var.start_services ? 1 : 0
  launch_type     = "FARGATE"
  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = false
  }
  dynamic "load_balancer" {
    for_each = each.key == "web" ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.web.arn
      container_name   = "web"
      container_port   = 8080
    }
  }
  depends_on = [aws_lb_listener.https]
}

# egress proxy: the only component with a public IP; reachable by name through Cloud Map from the private tasks
resource "aws_service_discovery_private_dns_namespace" "ns" {
  name = "${local.name}.internal"
  vpc  = aws_vpc.main.id
}

resource "aws_service_discovery_service" "proxy" {
  name = "egress-proxy"
  dns_config {
    namespace_id = aws_service_discovery_private_dns_namespace.ns.id
    dns_records {
      ttl  = 10
      type = "A"
    }
  }
}

resource "aws_ecs_task_definition" "proxy" {
  family                   = "${local.name}-egress-proxy"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  container_definitions = jsonencode([{
    name                   = "egress-proxy"
    image                  = local.image
    command                = ["python", "/app/deploy/egress_proxy/proxy.py"]
    essential              = true
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    linuxParameters        = { capabilities = { drop = ["ALL"] } }
    portMappings           = [{ containerPort = 3128, protocol = "tcp" }]
    environment            = [{ name = "EGRESS_ALLOWLIST", value = var.egress_allowlist }]
    logConfiguration = { logDriver = "awslogs", options = { "awslogs-group" = aws_cloudwatch_log_group.app["egress-proxy"].name,
    "awslogs-region" = var.region, "awslogs-stream-prefix" = "proxy" } }
  }])
}

resource "aws_ecs_service" "proxy" {
  name            = "egress-proxy"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.proxy.arn
  desired_count   = var.start_services ? 1 : 0
  launch_type     = "FARGATE"
  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.proxy.id]
    assign_public_ip = true
  }
  service_registries { registry_arn = aws_service_discovery_service.proxy.arn }
}
