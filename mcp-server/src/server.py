import asyncio
import base64
import hashlib
import html
import secrets
import xmlrpc.client
from urllib.parse import quote, urlencode

import anyio
import httpx
from fastmcp import FastMCP
from fastmcp.server.auth.providers.aws import AWSCognitoProvider
from fastmcp.utilities.auth import decode_jwt_payload
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

import auth
import config
import store
import telegram_bot
from odoo_client import OdooClient


class CognitoProviderWithIdentity(AWSCognitoProvider):
    """AWSCognitoProvider issues its own reference tokens to MCP clients and
    only proxies to Cognito behind the scenes — by default those tokens
    carry no upstream user identity at all (no `sub`), just the dynamically
    registered client_id. Overriding this hook (documented, same pattern
    FastMCP's own Azure provider uses) embeds the Cognito `sub`/`email` into
    the token we issue, under `claims["upstream_claims"]`, so odoo_client.py
    can tell who's actually calling.
    """

    async def _extract_upstream_claims(self, idp_tokens: dict) -> dict | None:
        raw = idp_tokens.get("id_token") or idp_tokens.get("access_token")
        if not raw:
            return None
        try:
            payload = decode_jwt_payload(raw)
        except Exception:
            return None
        claims = {k: payload[k] for k in ("sub", "email", "username") if k in payload}
        return claims or None


# Cognito doesn't support Dynamic Client Registration, which MCP clients
# (e.g. Claude) expect. AWSCognitoProvider presents a DCR-compliant OAuth
# authorization server on our own domain and proxies the real exchange to
# Cognito behind the scenes using a fixed, pre-registered confidential
# client — so MCP clients never talk to Cognito directly.
cognito_auth = CognitoProviderWithIdentity(
    user_pool_id=config.COGNITO_USER_POOL_ID,
    client_id=config.COGNITO_MCP_CLIENT_ID,
    client_secret=config.COGNITO_MCP_CLIENT_SECRET,
    base_url=config.MCP_RESOURCE_URL,
    aws_region=config.AWS_REGION,
    redirect_path="/auth/callback",
    required_scopes=["openid", "email", "profile"],
)

mcp = FastMCP("odoo-assistant", auth=cognito_auth)
odoo = OdooClient()


def _check_model(model: str) -> None:
    if model in config.ODOO_MODEL_DENYLIST:
        raise PermissionError(f"Model '{model}' is not accessible through this server")


def _clamp(n: int) -> int:
    return max(0, min(n, config.MAX_LIMIT))


@mcp.tool()
def list_odoo_connections() -> list[dict]:
    """List the named Odoo connections configured for your account (name,
    URL, database, username — API keys are never exposed here). If you have
    more than one, pass its name as `connection_name` to the other tools;
    with only one configured, it's used automatically and the parameter can
    be omitted.
    """
    return odoo.list_connections()


@mcp.tool()
def list_models(search: str = "", limit: int = 100, connection_name: str | None = None) -> list[dict]:
    """List Odoo model technical names and labels, optionally filtered by a
    substring match on the model name or label. This is a catalog listing
    only: it does NOT guarantee read access to a model's records — Odoo's
    own access rights are enforced separately when you actually query it.
    Use `connection_name` if you have more than one Odoo connection
    configured (see list_odoo_connections).
    """
    domain = []
    if search:
        domain = ["|", ("model", "ilike", search), ("name", "ilike", search)]
    records = odoo.call_kw(
        connection_name,
        "ir.model",
        "search_read",
        [domain],
        {"fields": ["model", "name"], "limit": _clamp(limit)},
    )
    return records


@mcp.tool()
def get_model_fields(
    model: str, fields_filter: list[str] | None = None, connection_name: str | None = None
) -> dict:
    """Get the field schema of an Odoo model: type, label, relation target,
    required/readonly flags, help text and selection options. Use this
    before calling search_read_records/read_records so you know which
    field names and domains are valid for the model. Use `connection_name`
    if you have more than one Odoo connection configured.
    """
    _check_model(model)
    kwargs = {"attributes": ["string", "type", "relation", "required", "readonly", "help", "selection"]}
    if fields_filter:
        kwargs["allfields"] = fields_filter
    return odoo.call_kw(connection_name, model, "fields_get", [], kwargs)


@mcp.tool()
def search_read_records(
    model: str,
    domain: list = [],
    fields: list[str] | None = None,
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    connection_name: str | None = None,
) -> list[dict]:
    """Search and read records from an Odoo model in one call. `domain` uses
    Odoo's standard domain syntax, e.g. [["name", "ilike", "acme"]]. Use
    get_model_fields first to find valid field names for `fields`/`domain`.
    Read-only. Use `connection_name` if you have more than one Odoo
    connection configured.
    """
    _check_model(model)
    kwargs: dict = {"fields": fields, "limit": _clamp(limit), "offset": offset}
    if order:
        kwargs["order"] = order
    return odoo.call_kw(connection_name, model, "search_read", [domain], kwargs)


@mcp.tool()
def read_records(
    model: str, ids: list[int], fields: list[str] | None = None, connection_name: str | None = None
) -> list[dict]:
    """Read specific records of an Odoo model by id. Read-only. Use
    `connection_name` if you have more than one Odoo connection configured.
    """
    _check_model(model)
    ids = ids[: config.MAX_LIMIT]
    return odoo.call_kw(connection_name, model, "read", [ids], {"fields": fields})


@mcp.tool()
def search_count(model: str, domain: list = [], connection_name: str | None = None) -> int:
    """Count records matching a domain, without fetching them. Read-only.
    Use `connection_name` if you have more than one Odoo connection
    configured.
    """
    _check_model(model)
    return odoo.call_kw(connection_name, model, "search_count", [domain])


@mcp.custom_route("/health", methods=["GET"])
async def health(_request: Request) -> JSONResponse:
    """Liveness check for container orchestrators (e.g. ECS/Lightsail).
    Confirms the process is serving HTTP; does not check Odoo connectivity,
    since a transient Odoo outage shouldn't make the orchestrator kill this
    task.
    """
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/telegram/webhook", methods=["POST"])
async def telegram_webhook(request: Request) -> JSONResponse:
    """Receives Telegram's update POSTs. Validates the secret token Telegram
    echoes back (set via setWebhook — see README), then hands the update off
    to a background task so Telegram gets an immediate 200 and doesn't retry
    while Claude is still thinking.
    """
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_WEBHOOK_SECRET:
        return JSONResponse({"error": "not configured"}, status_code=404)
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != config.TELEGRAM_WEBHOOK_SECRET:
        return JSONResponse({"error": "forbidden"}, status_code=403)

    update = await request.json()
    asyncio.create_task(telegram_bot.handle_update(update))
    return JSONResponse({"ok": True})


class _TimeoutTransport(xmlrpc.client.Transport):
    def __init__(self, timeout: float):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    def __init__(self, timeout: float):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


def _test_odoo_connection_sync(cfg: dict, timeout: float = 8) -> tuple[bool, str]:
    transport = (
        _TimeoutSafeTransport(timeout)
        if cfg["odoo_url"].startswith("https")
        else _TimeoutTransport(timeout)
    )
    try:
        common = xmlrpc.client.ServerProxy(f"{cfg['odoo_url']}/xmlrpc/2/common", transport=transport)
        uid = common.authenticate(cfg["odoo_db"], cfg["odoo_username"], cfg["odoo_api_key"], {})
    except Exception as exc:  # noqa: BLE001 - surfaced to the user as a plain message
        return False, str(exc)
    if not uid:
        return False, "Authentication rejected — check the database, username and API key."
    return True, ""


async def _test_odoo_connection(cfg: dict) -> tuple[bool, str]:
    return await anyio.to_thread.run_sync(_test_odoo_connection_sync, cfg)

AUTHORIZE_ENDPOINT = f"https://{config.COGNITO_DOMAIN}/oauth2/authorize"
TOKEN_ENDPOINT = f"https://{config.COGNITO_DOMAIN}/oauth2/token"
USERINFO_ENDPOINT = f"https://{config.COGNITO_DOMAIN}/oauth2/userInfo"
COGNITO_LOGOUT_ENDPOINT = f"https://{config.COGNITO_DOMAIN}/logout"
REDIRECT_URI = f"{config.MCP_RESOURCE_URL.rstrip('/')}/config/callback"
LOGOUT_REDIRECT_URI = f"{config.MCP_RESOURCE_URL.rstrip('/')}/config"

# Our own OAuth proxy's endpoints (not Cognito's) — used by the Telegram
# linking flow below, since it needs a DCR-issued, /mcp-usable token, the
# same kind mcp-remote or Claude obtain, rather than a raw Cognito token.
MCP_REGISTER_ENDPOINT = f"{config.MCP_RESOURCE_URL.rstrip('/')}/register"
MCP_AUTHORIZE_ENDPOINT = f"{config.MCP_RESOURCE_URL.rstrip('/')}/authorize"
MCP_TOKEN_ENDPOINT = f"{config.MCP_RESOURCE_URL.rstrip('/')}/token"
TELEGRAM_LINK_REDIRECT_URI = f"{config.MCP_RESOURCE_URL.rstrip('/')}/telegram/connect/callback"

SESSION_COOKIE = "mcp_session"
PKCE_COOKIE = "mcp_pkce"
TELEGRAM_PKCE_COOKIE = "mcp_telegram_pkce"
PKCE_TTL_SECONDS = 600

# Shown in the API key field instead of the real value when one is already
# set, so the form doesn't look empty. Submitting it unchanged is treated as
# "keep the current key" (see config_submit) — it's never itself a value we
# save.
API_KEY_DOTS = "•" * 24

FAVICON_LINK = (
    '<link rel="icon" href="data:image/svg+xml,'
    '<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22>'
    '<text y=%22.9em%22 font-size=%2290%22>🔌</text></svg>">'
)

PAGE_STYLE = """
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       max-width: 640px; margin: 3rem auto; padding: 0 1.5rem;
       color: #1a1a2e; background: #f7f7fb; }
.topbar { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 2rem; }
.topbar .who { font-size: 0.85rem; color: #6b6b7b; text-align: right; }
.topbar .who a { color: #6b6b7b; }
h1 { font-size: 1.5rem; margin: 0 0 0.25rem; }
.subtitle { color: #6b6b7b; font-size: 0.95rem; margin: 0; }
.card { background: white; border: 1px solid #e6e6ef; border-radius: 12px;
        padding: 1.25rem 1.5rem; margin-bottom: 1.25rem; box-shadow: 0 1px 2px rgba(0,0,0,0.03); }
.conn-row { display: flex; justify-content: space-between; align-items: center;
            padding: 0.85rem 0; border-bottom: 1px solid #eee; gap: 1rem; }
.conn-row:last-child { border-bottom: none; }
.conn-name { font-weight: 600; }
.conn-meta { color: #6b6b7b; font-size: 0.85rem; margin-top: 0.15rem; }
.badge { display: inline-block; font-size: 0.7rem; padding: 0.15rem 0.5rem; border-radius: 999px;
         background: #e6f7ed; color: #1a7f4b; font-weight: 600; margin-left: 0.5rem; }
.badge.warn { background: #fdeaea; color: #c0392b; }
.conn-actions { display: flex; align-items: center; gap: 0.9rem; white-space: nowrap; }
.conn-actions a { font-size: 0.85rem; color: #4a4ae0; text-decoration: none; }
.conn-actions a:hover { text-decoration: underline; }
.empty { color: #6b6b7b; font-size: 0.9rem; padding: 0.25rem 0; }
.form-title { font-size: 1.05rem; font-weight: 600; margin-bottom: 0.25rem; }
label { display: block; margin-top: 1rem; font-size: 0.85rem; font-weight: 600; color: #333; }
input { width: 100%; padding: 0.55rem 0.7rem; margin-top: 0.3rem; box-sizing: border-box;
        font-size: 0.95rem; border: 1px solid #d8d8e2; border-radius: 8px; }
input:focus { outline: none; border-color: #4a4ae0; box-shadow: 0 0 0 3px rgba(74,74,224,0.12); }
input.readonly-field { background: #f2f2f7; color: #666; }
button, a.btn { margin-top: 1.5rem; padding: 0.6rem 1.3rem; font-size: 0.95rem;
         background: #1a1a2e; color: white; border: none; border-radius: 8px;
         cursor: pointer; font-weight: 600; text-decoration: none; display: inline-block; }
.btn.secondary { background: transparent; color: #6b6b7b; border: 1px solid #d8d8e2; }
button.danger-link { background: none; border: none; color: #c0392b; font-size: 0.85rem;
                      font-weight: 600; padding: 0; margin: 0; cursor: pointer; }
button.danger-link:hover { text-decoration: underline; }
.hint { color: #9a9aa8; font-size: 0.8rem; margin-top: 0.35rem; }
.notice { background: #e6f7ed; color: #1a7f4b; padding: 0.6rem 1rem; border-radius: 8px;
          font-size: 0.9rem; margin-bottom: 1.25rem; }
.notice.error-notice { background: #fdeaea; color: #c0392b; }
"""


def _connection_row(cfg: dict) -> str:
    esc = html.escape
    name = esc(cfg["config_name"])
    badge = (
        '<span class="badge">key set</span>'
        if cfg.get("odoo_api_key")
        else '<span class="badge warn">no key</span>'
    )
    return f"""
    <div class="conn-row">
      <div>
        <div class="conn-name">{name}{badge}</div>
        <div class="conn-meta">{esc(cfg['odoo_url'])} · {esc(cfg['odoo_db'])} · {esc(cfg['odoo_username'])}</div>
      </div>
      <div class="conn-actions">
        <a href="/config?edit={quote(cfg['config_name'])}">Edit</a>
        <form method="post" action="/config/delete" onsubmit="return confirm('Delete this connection?');">
          <input type="hidden" name="config_name" value="{name}">
          <button type="submit" class="danger-link">Delete</button>
        </form>
      </div>
    </div>
    """


def _config_page(
    email: str,
    connections: list[dict],
    form_values: dict | None = None,
    editing_existing: bool = False,
    saved: bool = False,
    error: str | None = None,
    connection_ok: bool | None = None,
    connection_error: str = "",
) -> str:
    esc = html.escape

    if error:
        notice = f'<p class="notice error-notice">{esc(error)}</p>'
    elif connection_ok is True:
        notice = (
            '<p class="notice">Saved — connected to Odoo successfully. '
            '<a href="/connect">Connect a client &rarr;</a></p>'
        )
    elif connection_ok is False:
        notice = f'<p class="notice error-notice">Saved, but couldn’t connect to Odoo: {esc(connection_error)}</p>'
    elif saved:
        notice = '<p class="notice">Saved.</p>'
    else:
        notice = ""

    if connections:
        list_html = '<div class="card">' + "".join(_connection_row(c) for c in connections) + "</div>"
    else:
        list_html = '<div class="card"><p class="empty">No Odoo connections yet — add your first one below.</p></div>'

    fv = form_values or {}
    name_val = fv.get("config_name", "")
    form_title = f"Edit “{esc(name_val)}”" if editing_existing else "Add a connection"
    if editing_existing:
        name_field = f'<input type="text" name="config_name" value="{esc(name_val)}" readonly class="readonly-field">'
    else:
        name_field = (
            f'<input type="text" name="config_name" value="{esc(name_val)}" '
            'placeholder="e.g. main, client-acme" required>'
        )
    cancel_link = '<a href="/config" class="btn secondary">Cancel</a>' if editing_existing else ""

    has_key = bool(fv.get("odoo_api_key"))
    key_value = API_KEY_DOTS if has_key else ""
    key_placeholder = "paste your generated key" if not has_key else ""
    key_clear_on_focus = (
        f"""onfocus="if(this.value==='{API_KEY_DOTS}'){{this.value='';}}\""""
        if has_key
        else ""
    )

    return f"""<!doctype html><html><head><title>Odoo Connections</title>
{FAVICON_LINK}
<style>{PAGE_STYLE}</style></head><body>
<div class="topbar">
  <div>
    <h1>Your Odoo connections</h1>
    <p class="subtitle">Each one is available to your MCP tools by name.</p>
  </div>
  <div class="who">{esc(email)}<br><a href="/connect">Connect a client</a> · <a href="/logout">Log out</a></div>
</div>
{notice}
{list_html}
<div class="card">
  <div class="form-title">{form_title}</div>
  <form method="post" action="/config">
    <label>Connection name</label>
    {name_field}
    <p class="hint">Used to tell your tools apart, e.g. when asking Claude which Odoo to query.</p>

    <label>Odoo URL</label>
    <input type="text" name="odoo_url" value="{esc(fv.get('odoo_url', ''))}"
           placeholder="https://your-odoo-instance.example.com" required>

    <label>Odoo database</label>
    <input type="text" name="odoo_db" value="{esc(fv.get('odoo_db', ''))}" required>

    <label>Odoo username</label>
    <input type="text" name="odoo_username" value="{esc(fv.get('odoo_username', ''))}" required>

    <label>Odoo API key</label>
    <input type="password" name="odoo_api_key" value="{esc(key_value)}"
           placeholder="{key_placeholder}" {key_clear_on_focus}>
    <p class="hint">{'Click to replace it — leave the dots untouched to keep it.' if has_key else 'Odoo → My Profile → Account Security → New API Key.'}</p>

    <button type="submit">Save &amp; test connection</button>
    {cancel_link}
  </form>
</div>
</body></html>"""


# The URL people paste into Claude's own "Add custom connector" UI. Claude
# talks to it as a standard OAuth-protected MCP endpoint — it discovers our
# /.well-known metadata and registers itself dynamically (DCR, handled by
# CognitoProviderWithIdentity above), so nothing client-specific needs to be
# generated per user; this is just the fixed, public MCP URL.
MCP_URL = f"{config.MCP_RESOURCE_URL.rstrip('/')}/mcp"

CONNECT_PAGE_EXTRA_STYLE = """
pre { background: #1a1a2e; color: #e6e6ef; padding: 1rem; border-radius: 8px;
      overflow-x: auto; font-size: 0.85rem; line-height: 1.5; white-space: pre-wrap; word-break: break-all; }
.copy-btn { margin-top: 0.75rem; }
.steps { padding-left: 1.2rem; }
.steps li { margin-bottom: 0.6rem; }
code { background: #f0f0f5; padding: 0.1rem 0.4rem; border-radius: 4px; font-size: 0.9em; }
"""


def _telegram_card(linked: bool) -> str:
    if not config.TELEGRAM_BOT_TOKEN:
        return ""
    if linked:
        return """
<div class="card">
  <div class="form-title">Telegram <span class="badge">connected</span></div>
  <p class="hint">Message the bot directly from Telegram to ask about your Odoo data.</p>
  <form method="post" action="/telegram/disconnect" onsubmit="return confirm('Disconnect Telegram?');">
    <button type="submit" class="danger-link">Disconnect</button>
  </form>
</div>
"""
    bot_note = ""
    if config.TELEGRAM_BOT_USERNAME:
        bot_link = html.escape(f"https://t.me/{config.TELEGRAM_BOT_USERNAME}")
        bot_note = f'<p class="hint">Bot: <a href="{bot_link}" target="_blank">{bot_link}</a></p>'
    return f"""
<div class="card">
  <div class="form-title">Telegram <span class="badge warn">not connected</span></div>
  <p class="hint">Ask about your Odoo data from a Telegram chat instead of Claude.</p>
  <a href="/telegram/connect/start" class="btn">Connect Telegram</a>
  {bot_note}
</div>
"""


def _connect_page(email: str, telegram_linked: bool = False) -> str:
    esc = html.escape
    return f"""<!doctype html><html><head><title>Connect a client</title>
{FAVICON_LINK}
<style>{PAGE_STYLE}{CONNECT_PAGE_EXTRA_STYLE}</style></head><body>
<div class="topbar">
  <div>
    <h1>Connect a client</h1>
    <p class="subtitle">Claude, or a Telegram chat — either one talks to your Odoo data.</p>
  </div>
  <div class="who">{esc(email)}<br><a href="/config">Back to connections</a> · <a href="/logout">Log out</a></div>
</div>
<div class="card">
  <div class="form-title">Claude</div>
  <p class="hint" style="margin-top:0">1. Copy this URL</p>
  <pre id="snippet">{esc(MCP_URL)}</pre>
  <button class="copy-btn" onclick="navigator.clipboard.writeText(document.getElementById('snippet').textContent); this.textContent='Copied!';">Copy</button>
  <p class="hint">2. Add it as a custom connector</p>
  <ol class="steps">
    <li><strong>Claude Desktop or claude.ai:</strong> Settings → Connectors → Add custom connector, and paste the URL.</li>
    <li><strong>Claude Code:</strong> <code>claude mcp add --transport http odoo-assistant {esc(MCP_URL)}</code></li>
  </ol>
  <p class="hint">3. Log in when prompted — a browser window opens, using the same account you used to reach this page. It stays connected after that.</p>
</div>
{_telegram_card(telegram_linked)}
</body></html>"""


def _telegram_linked_page(link_code: str) -> str:
    esc = html.escape
    bot_target = f"@{config.TELEGRAM_BOT_USERNAME}" if config.TELEGRAM_BOT_USERNAME else "the bot"
    bot_link = f"https://t.me/{config.TELEGRAM_BOT_USERNAME}" if config.TELEGRAM_BOT_USERNAME else ""
    open_bot = f'<a href="{esc(bot_link)}" target="_blank" class="btn">Open {esc(bot_target)}</a>' if bot_link else ""
    return f"""<!doctype html><html><head><title>Connect Telegram</title>
{FAVICON_LINK}
<style>{PAGE_STYLE}{CONNECT_PAGE_EXTRA_STYLE}</style></head><body>
<div class="topbar">
  <div>
    <h1>Almost done</h1>
    <p class="subtitle">One message finishes the connection.</p>
  </div>
  <div class="who"><a href="/connect">Back</a></div>
</div>
<div class="card">
  <div class="form-title">Send this to {esc(bot_target)} on Telegram</div>
  <pre id="snippet">/link {esc(link_code)}</pre>
  <button class="copy-btn" onclick="navigator.clipboard.writeText(document.getElementById('snippet').textContent); this.textContent='Copied!';">Copy</button>
  <p class="hint">Expires in 10 minutes. If it expires, come back to /connect and click Connect Telegram again.</p>
  {open_bot}
</div>
</body></html>"""


# -- /config: each signed-up person logs in with their own Cognito account
# (same User Pool used for /mcp, but a separate browser Authorization Code +
# PKCE flow) and manages one or more named Odoo connections. Nobody can see
# or edit anyone else's — isolation is enforced by keying every Postgres row
# on the session's `sub`, never on anything the client can choose.


def _current_session(request: Request) -> dict | None:
    token = request.cookies.get(SESSION_COOKIE)
    return auth.verify_signed_token(config.SESSION_SECRET, token) if token else None


@mcp.custom_route("/", methods=["GET"])
async def index(request: Request) -> RedirectResponse:
    session = _current_session(request)
    return RedirectResponse("/config" if session else "/config/start", status_code=303)


@mcp.custom_route("/config/start", methods=["GET"])
async def config_start(_request: Request) -> RedirectResponse:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)

    pkce_token = auth.create_signed_token(
        config.SESSION_SECRET, {"verifier": verifier, "state": state}, ttl_seconds=PKCE_TTL_SECONDS
    )

    params = {
        "response_type": "code",
        "client_id": config.COGNITO_CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "state": state,
        "scope": "openid email profile",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    response = RedirectResponse(f"{AUTHORIZE_ENDPOINT}?{urlencode(params)}", status_code=303)
    response.set_cookie(
        PKCE_COOKIE, pkce_token, httponly=True, secure=config.COOKIE_SECURE,
        samesite="lax", max_age=PKCE_TTL_SECONDS,
    )
    return response


@mcp.custom_route("/config/callback", methods=["GET"])
async def config_callback(request: Request):
    pkce_token = request.cookies.get(PKCE_COOKIE)
    pkce_data = auth.verify_signed_token(config.SESSION_SECRET, pkce_token) if pkce_token else None
    code = request.query_params.get("code")
    state = request.query_params.get("state")

    if not pkce_data or not code or state != pkce_data.get("state"):
        return HTMLResponse("Login failed: invalid or expired request. Go back to /config and try again.", status_code=400)

    async with httpx.AsyncClient() as client:
        token_resp = await client.post(
            TOKEN_ENDPOINT,
            data={
                "grant_type": "authorization_code",
                "client_id": config.COGNITO_CLIENT_ID,
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "code_verifier": pkce_data["verifier"],
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if token_resp.status_code != 200:
        return HTMLResponse(f"Login failed: {html.escape(token_resp.text)}", status_code=400)

    access_token = token_resp.json()["access_token"]

    async with httpx.AsyncClient() as client:
        userinfo_resp = await client.get(USERINFO_ENDPOINT, headers={"Authorization": f"Bearer {access_token}"})
    if userinfo_resp.status_code != 200:
        return HTMLResponse("Login failed: could not fetch user info.", status_code=400)

    userinfo = userinfo_resp.json()
    session_token = auth.create_signed_token(
        config.SESSION_SECRET, {"sub": userinfo["sub"], "email": userinfo.get("email", "")}
    )

    response = RedirectResponse("/config", status_code=303)
    response.delete_cookie(PKCE_COOKIE)
    response.set_cookie(
        SESSION_COOKIE, session_token, httponly=True, secure=config.COOKIE_SECURE,
        samesite="lax", max_age=auth.SESSION_TTL_SECONDS,
    )
    return response


@mcp.custom_route("/config", methods=["GET"])
async def config_page(request: Request):
    session = _current_session(request)
    if not session:
        return RedirectResponse("/config/start", status_code=303)

    connections = store.list_odoo_configs(session["sub"], use_cache=False)
    edit_name = request.query_params.get("edit")
    editing = next((c for c in connections if c["config_name"] == edit_name), None) if edit_name else None
    return HTMLResponse(
        _config_page(session["email"], connections, form_values=editing, editing_existing=bool(editing))
    )


@mcp.custom_route("/config", methods=["POST"])
async def config_submit(request: Request):
    session = _current_session(request)
    if not session:
        return RedirectResponse("/config/start", status_code=303)

    form = await request.form()
    submitted = {
        "config_name": str(form.get("config_name", "")).strip(),
        "odoo_url": str(form.get("odoo_url", "")).strip(),
        "odoo_db": str(form.get("odoo_db", "")).strip(),
        "odoo_username": str(form.get("odoo_username", "")).strip(),
    }
    odoo_api_key = str(form.get("odoo_api_key", "")).strip()
    if odoo_api_key == API_KEY_DOTS:
        odoo_api_key = ""  # untouched placeholder -> keep the existing key

    connections = store.list_odoo_configs(session["sub"], use_cache=False)
    is_existing = any(c["config_name"] == submitted["config_name"] for c in connections)

    error = None
    if not submitted["config_name"]:
        error = "Connection name is required."
    elif not is_existing and not odoo_api_key:
        error = "API key is required for a new connection."

    if error:
        return HTMLResponse(
            _config_page(
                session["email"], connections, form_values=submitted,
                editing_existing=is_existing, error=error,
            ),
            status_code=400,
        )

    store.set_odoo_config(
        user_id=session["sub"],
        config_name=submitted["config_name"],
        odoo_url=submitted["odoo_url"],
        odoo_db=submitted["odoo_db"],
        odoo_username=submitted["odoo_username"],
        odoo_api_key=odoo_api_key,
    )
    connections = store.list_odoo_configs(session["sub"], use_cache=False)
    saved_cfg = next(c for c in connections if c["config_name"] == submitted["config_name"])
    connection_ok, connection_error = await _test_odoo_connection(saved_cfg)

    return HTMLResponse(
        _config_page(
            session["email"], connections, saved=True,
            connection_ok=connection_ok, connection_error=connection_error,
        )
    )


@mcp.custom_route("/connect", methods=["GET"])
async def connect_page(request: Request):
    session = _current_session(request)
    if not session:
        return RedirectResponse("/config/start", status_code=303)
    telegram_linked = store.get_telegram_link_for_user(session["sub"]) is not None
    return HTMLResponse(_connect_page(session["email"], telegram_linked=telegram_linked))


@mcp.custom_route("/telegram/connect/start", methods=["GET"])
async def telegram_connect_start(request: Request):
    session = _current_session(request)
    if not session:
        return RedirectResponse("/config/start", status_code=303)
    if not config.TELEGRAM_BOT_TOKEN:
        return HTMLResponse("Telegram isn't configured on this server.", status_code=404)

    # A fresh DCR registration per attempt, rather than reusing a cached
    # client_id: this server's OAuth-proxy client storage lives on the
    # container's local disk, which a redeploy wipes — a stale cached
    # client_id would silently break every future linking attempt.
    async with httpx.AsyncClient() as client:
        register_resp = await client.post(
            MCP_REGISTER_ENDPOINT,
            json={
                "redirect_uris": [TELEGRAM_LINK_REDIRECT_URI],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
    if register_resp.status_code != 201:
        return HTMLResponse("Could not start the Telegram connection — try again in a moment.", status_code=502)
    client_id = register_resp.json()["client_id"]

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)

    pkce_token = auth.create_signed_token(
        config.SESSION_SECRET,
        {"verifier": verifier, "state": state, "client_id": client_id, "user_id": session["sub"]},
        ttl_seconds=PKCE_TTL_SECONDS,
    )

    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": TELEGRAM_LINK_REDIRECT_URI,
        "state": state,
        "scope": "openid email profile",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MCP_URL,
    }
    response = RedirectResponse(f"{MCP_AUTHORIZE_ENDPOINT}?{urlencode(params)}", status_code=303)
    response.set_cookie(
        TELEGRAM_PKCE_COOKIE, pkce_token, httponly=True, secure=config.COOKIE_SECURE,
        samesite="lax", max_age=PKCE_TTL_SECONDS,
    )
    return response


@mcp.custom_route("/telegram/connect/callback", methods=["GET"])
async def telegram_connect_callback(request: Request):
    pkce_token = request.cookies.get(TELEGRAM_PKCE_COOKIE)
    pkce_data = auth.verify_signed_token(config.SESSION_SECRET, pkce_token) if pkce_token else None
    code = request.query_params.get("code")
    state = request.query_params.get("state")

    if not pkce_data or not code or state != pkce_data.get("state"):
        return HTMLResponse(
            "Connection failed: invalid or expired request. Go back to /connect and try again.",
            status_code=400,
        )

    async with httpx.AsyncClient() as client:
        token_resp = await client.post(
            MCP_TOKEN_ENDPOINT,
            data={
                "grant_type": "authorization_code",
                "client_id": pkce_data["client_id"],
                "code": code,
                "redirect_uri": TELEGRAM_LINK_REDIRECT_URI,
                "code_verifier": pkce_data["verifier"],
                "resource": MCP_URL,
            },
        )
    if token_resp.status_code != 200:
        return HTMLResponse(f"Connection failed: {html.escape(token_resp.text)}", status_code=400)

    data = token_resp.json()
    user_id = pkce_data["user_id"]
    store.save_telegram_credential(user_id, pkce_data["client_id"], data["refresh_token"])
    link_code = store.create_telegram_link_code(user_id)

    response = HTMLResponse(_telegram_linked_page(link_code))
    response.delete_cookie(TELEGRAM_PKCE_COOKIE)
    return response


@mcp.custom_route("/telegram/disconnect", methods=["POST"])
async def telegram_disconnect(request: Request):
    session = _current_session(request)
    if not session:
        return RedirectResponse("/config/start", status_code=303)
    store.unlink_telegram_user(session["sub"])
    return RedirectResponse("/connect", status_code=303)


@mcp.custom_route("/config/delete", methods=["POST"])
async def config_delete(request: Request):
    session = _current_session(request)
    if not session:
        return RedirectResponse("/config/start", status_code=303)

    form = await request.form()
    config_name = str(form.get("config_name", "")).strip()
    if config_name:
        store.delete_odoo_config(session["sub"], config_name)
    return RedirectResponse("/config", status_code=303)


@mcp.custom_route("/logout", methods=["GET"])
async def logout(_request: Request) -> RedirectResponse:
    # Clearing our own cookie isn't enough: Cognito keeps its own hosted-UI
    # session, so a plain redirect to /config would silently re-authenticate
    # via SSO instead of showing the login page again. Route through
    # Cognito's own /logout to actually end that session too.
    params = {"client_id": config.COGNITO_CLIENT_ID, "logout_uri": LOGOUT_REDIRECT_URI}
    response = RedirectResponse(f"{COGNITO_LOGOUT_ENDPOINT}?{urlencode(params)}", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host=config.MCP_HOST, port=config.MCP_PORT, path="/mcp")
