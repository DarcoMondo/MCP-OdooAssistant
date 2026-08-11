# OdooAssistant

## Introduction

**OdooAssistant** is a read-only, multi-tenant [MCP](https://modelcontextprotocol.io) server
for Odoo. Connect your own Odoo instance and query it in plain English from Claude or
Telegram — no dashboard, no app, just ask.

## Description

- **Natural-language queries** — Claude picks the right Odoo model, domain and fields on its own
- **Multi-client** — Claude Desktop, claude.ai, Claude Code, or Telegram
- **Multi-tenant** — every user connects their own Odoo instance; nothing is shared
- **Read-only by design** — method allowlist + model denylist, enforced server-side
- **No shared passwords** — AWS Cognito handles sign-up/login

### Technologies Used

- **[FastMCP](https://gofastmcp.com/)** (Python)
- **Odoo XML-RPC**
- **[AWS Cognito](https://aws.amazon.com/cognito/)** + **AWS Lightsail** (Container Service + Postgres)
- **[Anthropic Claude API](https://docs.claude.com/)** / **Telegram Bot API**
- **Docker**

## Architecture

<div align="center">
  <img src="docs/img/architecture-schema.png" alt="OdooAssistant architecture schema" width="700"/>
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

<div align="left">
  <img src="docs/img/aws-lightsail-logo.png" alt="AWS Lightsail" width="80" height="80"/>
</div>
<a href="https://aws.amazon.com/lightsail/" target="_blank" rel="noopener noreferrer">AWS Lightsail</a>
builds the Docker image and serves it over HTTPS out of the box.
<br/><br/>

1. Create a **Lightsail Container Service** and a **Lightsail managed Postgres** database.
2. Create a Cognito **User Pool** with two app clients (public PKCE + confidential) as
   described in `.env.example`.
3. Set the container service's environment variables and deploy.
4. *(Optional)* Set up a Telegram bot via **@BotFather** and register its webhook.

## Result

<div align="center">
  <img src="docs/img/hero-schema.png" alt="OdooAssistant preview" width="600"/>
</div>

## Security

- **Method allowlist** — only `search_read`, `read`, `fields_get`, `search_count`, `search`; no writes
- **Model denylist** — blocks `res.users`, `res.groups`, `ir.config_parameter`, and other sensitive models
- **Per-tenant isolation** — every call is scoped to the caller's own Postgres rows and Odoo session
- **Cognito PKCE login** — signed session cookie, API key never re-displayed in the form
