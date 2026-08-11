# Container Service that will run mcp-server (built and pushed separately —
# Terraform provisions the service, not the image; see README "Deploy").
resource "aws_lightsail_container_service" "mcp_server" {
  name        = "${var.project_name}-server"
  power       = var.container_power
  scale       = var.container_scale
  is_disabled = false
}

# Managed Postgres for the app's own storage (odoo_config, telegram_* tables) —
# unrelated to any Odoo instance itself, which stays external and self-hosted
# by each user.
resource "aws_lightsail_database" "postgres" {
  relational_database_name = "${var.project_name}-db"
  availability_zone         = "${var.aws_region}a"

  blueprint_id = "postgres_16"
  bundle_id    = var.db_bundle_id

  master_database_name = "odooassistant"
  master_username       = "odooassistant"
  master_password       = var.db_master_password

  # Simplest option for a small deployment: Lightsail container services and
  # Lightsail databases don't share a private VPC. Traffic is still encrypted
  # (PGSSLMODE=require in the app). Lock this down with the database's
  # firewall (aws_lightsail_database rule) if you need tighter access.
  publicly_accessible = true
  skip_final_snapshot  = true
}
