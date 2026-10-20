locals {
  cluster_name = coalesce(var.cluster_name, "frog-${var.environment}")
  name_prefix  = "frog-${var.environment}"

  availability_zones = length(var.availability_zones) > 0 ? var.availability_zones : slice(
    data.aws_availability_zones.available.names,
    0,
    2,
  )

  private_subnets = [
    for index in range(length(local.availability_zones)) : cidrsubnet(var.vpc_cidr, 4, index)
  ]
  public_subnets = [
    for index in range(length(local.availability_zones)) : cidrsubnet(var.vpc_cidr, 8, index + 240)
  ]

  common_tags = {
    Project     = "Frog-Agent-Platform"
    Environment = var.environment
    ManagedBy   = "Terraform"
  }

  cluster_subnet_tags = {
    "kubernetes.io/cluster/${local.cluster_name}" = "shared"
  }
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.7.3"

  name = local.name_prefix
  cidr = var.vpc_cidr
  azs  = local.availability_zones

  private_subnets = local.private_subnets
  public_subnets  = local.public_subnets

  enable_dns_support   = true
  enable_dns_hostnames = true

  enable_nat_gateway = true
  single_nat_gateway = true

  private_subnet_tags = merge(local.cluster_subnet_tags, {
    "kubernetes.io/role/internal-elb" = "1"
  })
  public_subnet_tags = merge(local.cluster_subnet_tags, {
    "kubernetes.io/role/elb" = "1"
  })

  tags = local.common_tags
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.26.0"

  name                = local.cluster_name
  kubernetes_version  = var.kubernetes_version
  authentication_mode = "API"

  endpoint_private_access                  = true
  endpoint_public_access                   = true
  endpoint_public_access_cidrs             = var.cluster_endpoint_public_access_cidrs
  enable_cluster_creator_admin_permissions = true

  compute_config = {
    enabled    = true
    node_pools = ["general-purpose"]
  }
  create_auto_mode_iam_resources           = true
  enable_auto_mode_block_storage_policy_v2 = true
  enable_auto_mode_custom_tags             = true
  enable_irsa                              = false

  vpc_id                   = module.vpc.vpc_id
  subnet_ids               = module.vpc.private_subnets
  control_plane_subnet_ids = module.vpc.private_subnets

  enabled_log_types                      = ["api", "audit", "authenticator"]
  create_cloudwatch_log_group            = true
  cloudwatch_log_group_retention_in_days = 7

  tags = local.common_tags
}

resource "aws_ecr_repository" "control_plane" {
  name                 = "frog-control-plane"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }

  tags = merge(local.common_tags, { Name = "frog-control-plane" })
}

resource "aws_ecr_repository" "agent_runner" {
  name                 = "frog-agent-runner"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }

  tags = merge(local.common_tags, { Name = "frog-agent-runner" })
}

resource "aws_ecr_lifecycle_policy" "control_plane" {
  repository = aws_ecr_repository.control_plane.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep only the most recent immutable development images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = var.ecr_retained_images
      }
      action = { type = "expire" }
    }]
  })
}

resource "aws_ecr_lifecycle_policy" "agent_runner" {
  repository = aws_ecr_repository.agent_runner.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep only the most recent immutable development images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = var.ecr_retained_images
      }
      action = { type = "expire" }
    }]
  })
}

resource "aws_security_group" "postgres" {
  name        = "${local.name_prefix}-postgres"
  description = "Allow PostgreSQL from EKS cluster networking only"
  vpc_id      = module.vpc.vpc_id

  ingress {
    description     = "PostgreSQL from EKS cluster security group"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [module.eks.cluster_primary_security_group_id]
  }

  egress = []

  tags = merge(local.common_tags, { Name = "${local.name_prefix}-postgres" })
}

resource "aws_db_subnet_group" "postgres" {
  name       = "${local.name_prefix}-postgres"
  subnet_ids = module.vpc.private_subnets

  tags = merge(local.common_tags, { Name = "${local.name_prefix}-postgres" })
}

resource "aws_db_instance" "postgres" {
  identifier     = "${local.name_prefix}-postgres"
  engine         = "postgres"
  engine_version = data.aws_rds_engine_version.postgres.version_actual
  instance_class = var.postgres_instance_class

  db_name  = var.database_name
  username = var.database_username
  port     = 5432

  manage_master_user_password = true

  allocated_storage      = var.postgres_allocated_storage_gib
  storage_type           = "gp3"
  storage_encrypted      = true
  publicly_accessible    = false
  db_subnet_group_name   = aws_db_subnet_group.postgres.name
  vpc_security_group_ids = [aws_security_group.postgres.id]

  multi_az                   = false
  backup_retention_period    = var.postgres_backup_retention_days
  auto_minor_version_upgrade = true
  deletion_protection        = var.postgres_deletion_protection
  skip_final_snapshot        = var.postgres_skip_final_snapshot
  final_snapshot_identifier  = var.postgres_skip_final_snapshot ? null : "${local.name_prefix}-postgres-final"
  copy_tags_to_snapshot      = true

  tags = merge(local.common_tags, { Name = "${local.name_prefix}-postgres" })
}

# The generated master password is copied into a Kubernetes Secret by the
# operator. Disable the service's default rotation so that the copied value
# does not silently expire while this disposable cluster is running.
resource "aws_secretsmanager_secret_rotation" "postgres_master" {
  secret_id        = aws_db_instance.postgres.master_user_secret[0].secret_arn
  rotation_enabled = false
}
