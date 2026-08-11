resource "aws_cognito_user_pool" "main" {
  name = "${var.project_name}-users"

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]

  password_policy {
    minimum_length    = 8
    require_lowercase = true
    require_numbers   = true
    require_symbols   = false
    require_uppercase = true
  }

  admin_create_user_config {
    allow_admin_create_user_only = false # anyone can self sign up
  }
}

resource "aws_cognito_user_pool_domain" "main" {
  domain       = var.cognito_domain_prefix
  user_pool_id = aws_cognito_user_pool.main.id
}

# Public client (no secret, PKCE) — used by /config's own browser login.
# Maps to COGNITO_CLIENT_ID.
resource "aws_cognito_user_pool_client" "public_pkce" {
  name         = "${var.project_name}-config-dashboard"
  user_pool_id = aws_cognito_user_pool.main.id

  generate_secret = false

  allowed_oauth_flows                 = ["code"]
  allowed_oauth_scopes                = ["openid", "email", "profile"]
  allowed_oauth_flows_user_pool_client = true
  supported_identity_providers        = ["COGNITO"]

  callback_urls = ["${var.mcp_resource_url}/config/callback"]
  logout_urls   = ["${var.mcp_resource_url}/config"]

  explicit_auth_flows = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
}

# Confidential client (has a secret) — used only by the /mcp OAuth proxy to
# talk to Cognito upstream. MCP clients (e.g. Claude) never see this one.
# Maps to COGNITO_MCP_CLIENT_ID / COGNITO_MCP_CLIENT_SECRET.
resource "aws_cognito_user_pool_client" "mcp_proxy" {
  name         = "${var.project_name}-mcp-proxy"
  user_pool_id = aws_cognito_user_pool.main.id

  generate_secret = true

  allowed_oauth_flows                 = ["code"]
  allowed_oauth_scopes                = ["openid", "email", "profile"]
  allowed_oauth_flows_user_pool_client = true
  supported_identity_providers        = ["COGNITO"]

  callback_urls = ["${var.mcp_resource_url}/auth/callback"]

  explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]
}
