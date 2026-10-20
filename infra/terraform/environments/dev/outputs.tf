output "aws_region" {
  description = "Region used by this stack."
  value       = data.aws_region.current.region
}

output "aws_account_id" {
  description = "AWS account ID that owns the created infrastructure."
  value       = data.aws_caller_identity.current.account_id
}

output "cluster_name" {
  description = "Amazon EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "Kubernetes API endpoint. Access is limited to the configured public CIDRs and VPC."
  value       = module.eks.cluster_endpoint
}

output "cluster_service_cidr" {
  description = "Kubernetes service CIDR, for runtime NetworkPolicy diagnostics."
  value       = module.eks.cluster_service_cidr
}

output "cluster_primary_security_group_id" {
  description = "EKS cluster security group allowed to initiate PostgreSQL connections."
  value       = module.eks.cluster_primary_security_group_id
}

output "kubeconfig_command" {
  description = "Command to merge this cluster into the active AWS CLI user's kubeconfig."
  value       = "aws eks update-kubeconfig --region ${data.aws_region.current.region} --name ${module.eks.cluster_name}"
}

output "ecr_registry_url" {
  description = "Private ECR registry hostname for this AWS account and region."
  value       = split("/", aws_ecr_repository.control_plane.repository_url)[0]
}

output "ecr_control_plane_repository_url" {
  description = "Immutable-tag ECR repository for the control-plane image."
  value       = aws_ecr_repository.control_plane.repository_url
}

output "ecr_agent_runner_repository_url" {
  description = "Immutable-tag ECR repository for the task and review runner image."
  value       = aws_ecr_repository.agent_runner.repository_url
}

output "rds_address" {
  description = "Private RDS PostgreSQL DNS address."
  value       = aws_db_instance.postgres.address
}

output "rds_port" {
  description = "PostgreSQL listener port."
  value       = aws_db_instance.postgres.port
}

output "rds_database_name" {
  description = "Initial PostgreSQL database name."
  value       = aws_db_instance.postgres.db_name
}

output "rds_username" {
  description = "RDS master username; its generated password is stored only in Secrets Manager."
  value       = aws_db_instance.postgres.username
}

output "rds_master_user_secret_arn" {
  description = "Secrets Manager ARN containing the AWS-generated RDS master credentials; the secret value is not output."
  value       = aws_db_instance.postgres.master_user_secret[0].secret_arn
}

output "kubernetes_namespaces" {
  description = "Namespaces created by deploy/kubernetes for the control plane and ephemeral workers."
  value       = ["frog", "frog-runners"]
}
