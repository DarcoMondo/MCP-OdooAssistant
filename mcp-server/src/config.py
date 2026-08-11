import os


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


MCP_HOST = os.environ.get("MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.environ.get("MCP_PORT", "8000"))

MAX_LIMIT = 200

ODOO_MODEL_DENYLIST = frozenset(
    m.strip()
    for m in os.environ.get(
        "ODOO_MODEL_DENYLIST",
        "res.users,res.groups,ir.config_parameter,ir.cron,ir.mail_server",
    ).split(",")
    if m.strip()
)

# Session cookie for the browser-based /config login (Cognito Authorization
# Code + PKCE flow). Odoo connection settings themselves are never read from
# the environment — each signed-up user enters their own through /config,
# stored in Postgres keyed by their Cognito `sub`.
SESSION_SECRET = _require("SESSION_SECRET")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"

# Postgres (per-user Odoo connection settings)
PGHOST = _require("PGHOST")
PGPORT = os.environ.get("PGPORT", "5432")
PGDATABASE = _require("PGDATABASE")
PGUSER = _require("PGUSER")
PGPASSWORD = _require("PGPASSWORD")
PGSSLMODE = os.environ.get("PGSSLMODE", "require")

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# Cognito: authorization server for both the /mcp OAuth proxy (any MCP
# client, e.g. Claude) and the /config browser login (any signed-up person
# configuring their own Odoo connection).
COGNITO_USER_POOL_ID = _require("COGNITO_USER_POOL_ID")
COGNITO_CLIENT_ID = _require("COGNITO_CLIENT_ID")  # public/PKCE client, used by /config's own login
COGNITO_DOMAIN = _require("COGNITO_DOMAIN")  # hosted UI domain, e.g. xxx.auth.<region>.amazoncognito.com
MCP_RESOURCE_URL = _require("MCP_RESOURCE_URL")  # this server's own public URL

# Confidential client (has a secret) that /mcp's OAuth proxy uses upstream
# against Cognito. Cognito doesn't support Dynamic Client Registration, which
# MCP clients expect — fastmcp's AWSCognitoProvider presents a DCR-compliant
# authorization server to them (on our own domain) while using this fixed
# client behind the scenes. Distinct from COGNITO_CLIENT_ID, which /config's
# own hand-rolled login flow still uses directly.
COGNITO_MCP_CLIENT_ID = _require("COGNITO_MCP_CLIENT_ID")
COGNITO_MCP_CLIENT_SECRET = _require("COGNITO_MCP_CLIENT_SECRET")

# Telegram bot: lets any signed-up user ask Odoo questions from a Telegram
# chat instead of Claude Desktop, once they link their Telegram account via
# /connect (see server.py's /telegram/connect/* routes and telegram_bot.py's
# /link command). One shared bot serves every user. Optional: if unset, the
# /telegram/webhook route just 404s.
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_BOT_USERNAME = os.environ.get("TELEGRAM_BOT_USERNAME", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")

# Used to call Claude (Messages API + MCP connector) on the bot's behalf.
# Separate from any Claude.ai/Desktop subscription — billed per token.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
