# Every output below maps directly to a variable in .env.example — copy
# these into the container service's environment after `terraform apply`.

output "mcp_container_service_url" {
  description = "Public URL of the Lightsail container service (empty until the first deployment exists)"
  value       = aws_lightsail_container_service.mcp_server.url
}

output "cognito_user_pool_id" {
  description = "-> COGNITO_USER_POOL_ID"
  value       = aws_cognito_user_pool.main.id
}

output "cognito_client_id" {
  description = "-> COGNITO_CLIENT_ID (public PKCE client)"
  value       = aws_cognito_user_pool_client.public_pkce.id
}

output "cognito_mcp_client_id" {
  description = "-> COGNITO_MCP_CLIENT_ID (confidential client)"
  value       = aws_cognito_user_pool_client.mcp_proxy.id
}

output "cognito_mcp_client_secret" {
  description = "-> COGNITO_MCP_CLIENT_SECRET"
  value       = aws_cognito_user_pool_client.mcp_proxy.client_secret
  sensitive   = true
}

output "cognito_domain" {
  description = "-> COGNITO_DOMAIN"
  value       = "${aws_cognito_user_pool_domain.main.domain}.auth.${var.aws_region}.amazoncognito.com"
}

output "pg_host" {
  description = "-> PGHOST"
  value       = aws_lightsail_database.postgres.master_endpoint_address
}

output "pg_port" {
  description = "-> PGPORT"
  value       = aws_lightsail_database.postgres.master_endpoint_port
}

output "pg_database" {
  description = "-> PGDATABASE"
  value       = aws_lightsail_database.postgres.master_database_name
}

output "pg_user" {
  description = "-> PGUSER"
  value       = aws_lightsail_database.postgres.master_username
}
