variable "aws_region" {
  description = "AWS Region. If null, the AWS provider uses its normal environment/profile configuration."
  type        = string
  default     = null
  nullable    = true
}

variable "environment" {
  description = "Environment name used in AWS resource names and tags."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,15}$", var.environment))
    error_message = "environment must be 1-16 lowercase letters, digits, or hyphens and start with a letter or digit."
  }
}

variable "cluster_name" {
  description = "Optional EKS cluster name. Defaults to frog-<environment>."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.cluster_name == null || can(regex("^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$", var.cluster_name))
    error_message = "cluster_name must be at most 100 letters, digits, underscores, or hyphens and start with a letter or digit."
  }
}

variable "kubernetes_version" {
  description = "EKS Kubernetes minor version. Confirm regional EKS Auto Mode availability before upgrading."
  type        = string
  default     = "1.34"

  validation {
    condition     = can(regex("^1\\.[0-9]+$", var.kubernetes_version))
    error_message = "kubernetes_version must use the major.minor form, such as 1.34."
  }
}

variable "vpc_cidr" {
  description = "IPv4 CIDR for the VPC. The selected /16-/20 range leaves room for private and public subnets."
  type        = string
  default     = "10.42.0.0/16"

  validation {
    condition = (
      can(cidrhost(var.vpc_cidr, 0)) &&
      tonumber(split("/", var.vpc_cidr)[1]) >= 16 &&
      tonumber(split("/", var.vpc_cidr)[1]) <= 20
    )
    error_message = "vpc_cidr must be a valid IPv4 CIDR with a prefix between /16 and /20."
  }
}

variable "availability_zones" {
  description = "Two or more AZ names. Leave empty to select the first two available AZs in aws_region."
  type        = list(string)
  default     = []

  validation {
    condition = length(var.availability_zones) == 0 || (
      length(var.availability_zones) >= 2 &&
      length(var.availability_zones) <= 16 &&
      length(distinct(var.availability_zones)) == length(var.availability_zones)
    )
    error_message = "availability_zones must be empty or contain 2-16 distinct AZ names."
  }
}

variable "cluster_endpoint_public_access_cidrs" {
  description = "Restricted IPv4 CIDRs allowed to reach the Kubernetes API public endpoint. The /0 route is not allowed."
  type        = list(string)

  validation {
    condition = length(var.cluster_endpoint_public_access_cidrs) > 0 && alltrue([
      for cidr in var.cluster_endpoint_public_access_cidrs : (
        can(cidrnetmask(cidr)) &&
        try(tonumber(split("/", cidr)[1]) > 0, false)
      )
    ])
    error_message = "Provide one or more valid IPv4 CIDRs with prefixes /1 through /32; do not use 0.0.0.0/0 for the EKS API endpoint."
  }
}

variable "postgres_engine_major_version" {
  description = "PostgreSQL major version. The latest AWS-supported minor version for this major is selected during plan."
  type        = string
  default     = "16"

  validation {
    condition     = can(regex("^[0-9]+$", var.postgres_engine_major_version))
    error_message = "postgres_engine_major_version must contain only digits, for example 16."
  }
}

variable "postgres_instance_class" {
  description = "RDS instance class for the disposable development environment."
  type        = string
  default     = "db.t4g.micro"

  validation {
    condition     = can(regex("^db\\.[A-Za-z0-9.]+$", var.postgres_instance_class))
    error_message = "postgres_instance_class must be an RDS DB instance class such as db.t4g.micro."
  }
}

variable "postgres_allocated_storage_gib" {
  description = "Initial encrypted gp3 storage for PostgreSQL, in GiB."
  type        = number
  default     = 20

  validation {
    condition     = var.postgres_allocated_storage_gib >= 20 && var.postgres_allocated_storage_gib <= 65536
    error_message = "postgres_allocated_storage_gib must be between 20 and 65536 GiB."
  }
}

variable "database_name" {
  description = "Initial PostgreSQL database name."
  type        = string
  default     = "frog"

  validation {
    condition     = can(regex("^[A-Za-z][A-Za-z0-9_]{0,62}$", var.database_name))
    error_message = "database_name must start with a letter and contain at most 63 letters, digits, or underscores."
  }
}

variable "database_username" {
  description = "RDS master username. RDS generates and stores its password in Secrets Manager."
  type        = string
  default     = "frog_admin"

  validation {
    condition     = can(regex("^[A-Za-z][A-Za-z0-9_]{0,62}$", var.database_username))
    error_message = "database_username must start with a letter and contain at most 63 letters, digits, or underscores."
  }
}

variable "postgres_backup_retention_days" {
  description = "RDS automated backup retention. One day is the low-cost dev default."
  type        = number
  default     = 1

  validation {
    condition     = var.postgres_backup_retention_days >= 1 && var.postgres_backup_retention_days <= 35
    error_message = "postgres_backup_retention_days must be between 1 and 35."
  }
}

variable "postgres_deletion_protection" {
  description = "Protect the RDS instance from deletion. Keep false only for the explicitly disposable dev stack."
  type        = bool
  default     = false
}

variable "postgres_skip_final_snapshot" {
  description = "Skip the final RDS snapshot during destroy. Set true explicitly only when discarding dev data is intended."
  type        = bool
  default     = false
}

variable "ecr_retained_images" {
  description = "Maximum recent images retained in each immutable ECR repository."
  type        = number
  default     = 10

  validation {
    condition     = var.ecr_retained_images >= 1 && floor(var.ecr_retained_images) == var.ecr_retained_images
    error_message = "ecr_retained_images must be a positive whole number."
  }
}
