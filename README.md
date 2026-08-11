# OdooAssistant

## Introduction

**OdooAssistant** lets you ask questions about your Odoo data in plain English, from Claude
or from a Telegram chat — no dashboard, no app to open. It's a self-hosted [MCP](https://modelcontextprotocol.io)
server: a small bridge that gives Claude read-only access to your own Odoo instance, one
question at a time.

## What it does

- **Ask in plain English** — "which invoices are overdue?" — and Claude figures out what to
  look up in Odoo on its own
- **Works from anywhere** — Claude Desktop, claude.ai, Claude Code, or Telegram
- **Everyone connects their own Odoo** — sign up, enter your own Odoo URL and API key on a
  simple dashboard, and your data stays yours; nobody else can see it
- **Read-only, always** — the server can only search and read records, never create, edit,
  or delete anything, and a few sensitive tables (like user accounts) are blocked outright
- **No shared passwords** — login goes through AWS Cognito; this server never sees one

## How it works

Sign up once, then add your Odoo connection (URL, database, username, API key) on a small
dashboard. From there, Claude Desktop can connect directly, or you can link a Telegram
account — either way, every question you ask gets routed to *your* Odoo connection, and
only yours.

<div align="center">
  <img src="docs/img/architecture-diagram.png" alt="OdooAssistant request flow" width="700"/>
</div>

Under the hood it's a Python server ([FastMCP](https://gofastmcp.com/)) deployed on AWS
Lightsail, with AWS Cognito handling logins and a small Postgres database storing each
user's own Odoo connection details.

## The dashboard

After logging in, a small dashboard is where you manage your Odoo connections: add one, edit
it, or delete it. You can save more than one — handy if you manage more than one Odoo
instance — and give each a name so you can tell Claude which one to use. Saving a connection
tests it against Odoo right away, so you know immediately if the URL, database, username or
API key is wrong. Once a key is saved, it's never shown again — only replaced.

From there, a second page walks you through connecting a client: it gives you the URL to
paste into Claude, and, if enabled, a button to link a Telegram account with a one-time code.

<div align="center">
  <img src="docs/img/dashboard-screenshot.png" alt="The OdooAssistant connection dashboard" width="600"/>
</div>

## Getting started

```bash
git clone https://github.com/DarcoMondo/MCP-OdooAssistant.git
cd MCP-OdooAssistant

docker compose up -d              # local Odoo + Postgres, for testing against

cp .env.example mcp-server/.env
# Fill in your Cognito credentials. For PGHOST/PGUSER/PGPASSWORD/PGDATABASE you
# can reuse the Postgres started above: localhost / odoo / myodoo / postgres —
# the server creates its own tables in it on first run.
cd mcp-server
pip install -r requirements.txt
python src/server.py              # served at http://localhost:8000
```

## Deploy

This project runs as a container on **AWS Lightsail** — it builds the Docker image and
serves it over HTTPS out of the box, no load balancer or certificate to manage. The AWS side
(container service, managed Postgres, Cognito User Pool with its two app clients) is defined
as code in [`terraform/`](terraform/).

1. Provision the infrastructure:
   ```bash
   cd terraform
   cp terraform.tfvars.example terraform.tfvars   # fill in your values
   export TF_VAR_db_master_password="$(openssl rand -hex 16)"
   terraform init
   terraform apply
   ```
2. Copy the values from `terraform output` into the container service's environment
   variables — they map 1:1 to `.env.example` (each output's description says which one).
3. Build and push the app image, then create a deployment pointing at it (port `8000`, health
   check `/health`) with those environment variables:
   ```bash
   cd ../mcp-server
   aws lightsail push-container-image \
     --region <aws-region> --service-name odooassistant-server \
     --label mcp-server --image .
   # then: aws lightsail create-container-service-deployment (or use the Lightsail console)
   ```
4. *(Optional)* Set up a Telegram bot via **@BotFather** to enable the Telegram integration.

**Known limitation:** redeploying currently logs everyone out (token storage lives on the
container's disk) — fine for personal use, on the roadmap to fix for anything bigger.

## Preview

<div align="center">
  <img src="docs/img/hero.png" alt="An Odoo answer delivered as a Telegram reply" width="500"/>
</div>

## Security

- **Read-only** — only search/read operations ever reach Odoo; no writes, ever
- **Sensitive tables blocked** — user accounts and a few other tables are off-limits by
  default, regardless of what access rights exist inside Odoo itself
- **Per-user isolation** — every request is scoped to the logged-in user; nobody can see
  another user's Odoo connection or data
- **Cognito login** (Authorization Code + PKCE) with a signed, expiring session cookie
- **API keys are never shown again** once saved — only re-enterable, not readable
