# OdooAssistant

## Introduction

**OdooAssistant** is a self-hosted [MCP](https://modelcontextprotocol.io) server that lets you ask questions about your Odoo data in plain language, from Claude or from a Telegram chat — no dashboards to open, no reports to build. It acts as a small, read-only bridge between an AI model and your own Odoo instance: the model decides what to look up, and the server fetches exactly that, one question at a time.

<div align="center">
  <img src="docs/img/odooassistant-mcp-tools.png" alt="OdooAssistant MCP tools" width="700"/>
</div>

## Description

**OdooAssistant** changes the way you get answers out of Odoo using AI:

- **Plain-Language Questions**: Ask "which invoices are overdue?" and Claude works out which Odoo models and fields to query on its own
- **Works Everywhere**: Use it from Claude Desktop, claude.ai, Claude Code, or a Telegram chat
- **Bring Your Own Odoo**: Every user signs up and connects their own Odoo instance (URL, database, username, API key) from a small dashboard — nobody can see anybody else's connection or data
- **Read-Only, Always**: The server can only search, read and count records — never create, edit or delete — and sensitive models such as user accounts and system parameters are blocked outright
- **Secure Login**: Authentication is handled by Amazon Cognito; the server never sees a password

Every request goes through the same path: the client (Claude, or the Telegram bot calling the Claude API) talks MCP to the server, the server authenticates the user with Cognito, looks up *their* Odoo connection in Postgres, and queries Odoo over XML-RPC.

<div align="center">
  <img src="docs/img/odooassistant-request-flow.png" alt="OdooAssistant request flow" width="700"/>
</div>

The model has six read-only tools at its disposal:

- `list_odoo_connections` — the Odoo connections saved for your account
- `list_models` — the Odoo models available, optionally filtered by name
- `get_model_fields` — the field schema of a model (types, labels, relations)
- `search_read_records` — search records with an Odoo domain and read their fields
- `read_records` — read specific records by id
- `search_count` — count matching records without fetching them

If you save more than one connection (for example, one per client), just tell Claude which one to use by name.

### Technologies Used

#### Backend

- **[FastMCP](https://gofastmcp.com/)**: Python framework for the MCP server, its OAuth proxy and the dashboard routes
- **[Odoo External API](https://www.odoo.com/documentation/18.0/developer/reference/external_api.html)**: XML-RPC interface used to read Odoo data with each user's API key
- **[PostgreSQL](https://www.postgresql.org/)**: Stores each user's Odoo connections and Telegram links
- **[Claude API](https://docs.anthropic.com/)**: Lets the Telegram bot answer with Claude through the MCP connector
- **[Telegram Bot API](https://core.telegram.org/bots/api)**: Receives chat messages through a webhook

#### Cloud & Infrastructure

- **[Amazon Lightsail](https://aws.amazon.com/lightsail/)**: Container service for the server (HTTPS out of the box) and managed Postgres database
- **[Amazon Cognito](https://aws.amazon.com/cognito/)**: User sign-up and login (Authorization Code + PKCE)
- **[Terraform](https://www.terraform.io/)**: Provisions the AWS infrastructure as code
- **[Docker](https://www.docker.com/)**: Packages the server, and runs a local Odoo + Postgres for development

## Getting started

```bash
# Clone the repository
git clone https://github.com/DarcoMondo/MCP-OdooAssistant.git
cd MCP-OdooAssistant

# Start a local Odoo 18 + Postgres to test against
docker compose up -d
# Odoo: http://localhost:8069 — create a database, then generate an API key
# from My Profile → Account Security → New API Key

# Configure environment variables
cp .env.example mcp-server/.env
# Fill in your Cognito values. For PGHOST/PGUSER/PGPASSWORD/PGDATABASE you can reuse
# the Postgres started above: localhost / odoo / myodoo / postgres (PGSSLMODE=disable).
# The server creates its own tables on first run.

# Install dependencies and start the server
cd mcp-server
python -m venv .venv
.venv/bin/pip install -r requirements.txt
set -a && . ./.env && set +a
.venv/bin/python src/server.py

# Dashboard: http://localhost:8000/config
# MCP endpoint: http://localhost:8000/mcp
```

Then add your Odoo connection on the dashboard and connect a client:

```bash
claude mcp add --transport http odoo-assistant http://localhost:8000/mcp
```

The Cognito app client used by `/mcp` must list `http://localhost:8000/auth/callback` among its callback URLs for the local login to work.

## Deploy

The server runs as a container on **Amazon Lightsail**, which runs the Docker image and serves it over HTTPS with no load balancer or certificate to manage. The whole AWS side — container service, managed Postgres and Cognito User Pool with its two app clients — is defined in [`terraform/`](terraform/).

<div align="center">
  <img src="docs/img/odooassistant-aws-architecture.png" alt="OdooAssistant AWS architecture" width="700"/>
</div>

```bash
# 1. Provision the infrastructure
cd terraform
cp terraform.tfvars.example terraform.tfvars   # fill in your values
export TF_VAR_db_master_password="$(openssl rand -hex 16)"
terraform init
terraform apply
# Copy the values from `terraform output` into the container's environment
# variables — each output's description names the matching .env variable.

# 2. Build and push the image (linux/amd64, also from Apple Silicon)
cd ../mcp-server
docker build --platform linux/amd64 -t odoo-assistant .
aws lightsail push-container-image \
  --region <aws-region> --service-name odooassistant-server \
  --label mcp-server --image odoo-assistant

# 3. Create a deployment with that image: port 8000, health check on /health
aws lightsail create-container-service-deployment ...   # or use the Lightsail console
```

*(Optional)* Create a Telegram bot with **@BotFather**, set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, `TELEGRAM_WEBHOOK_SECRET` and `ANTHROPIC_API_KEY`, and point the bot's webhook to `https://<your-server>/telegram/webhook`.

**Known limitation:** redeploying currently logs everyone out, because OAuth token storage lives on the container's disk — fine for personal use, on the roadmap for anything bigger.

## Result

After logging in, the dashboard is where you add, edit or delete your Odoo connections — each one is tested against Odoo as soon as you save it, and an API key is never shown again once stored. A second page gives you the URL to paste into Claude and a button to link your Telegram account with a one-time code.

<div align="left">
<table>
  <tr>
    <td><img src="docs/img/odooassistant-connect-demo.gif" alt="OdooAssistant connect demo" width="600"/></td>
  </tr>
</table>
</div>
