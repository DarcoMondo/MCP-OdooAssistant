"""Telegram bot backend for the Odoo MCP server.

One shared bot serves every signed-up user. Claude (via the Messages API's
MCP connector) calls this same server's own /mcp tools on the sender's
behalf, using a bearer token obtained through the per-user OAuth linking
flow in server.py (/telegram/connect/*) and refreshed here from then on.
A Telegram account only gets served once it's linked to a Cognito user via
the /link command (see handle_update) — see store.py's telegram_links /
telegram_credentials / telegram_link_codes tables.
"""
import asyncio
import time
from collections import defaultdict

import anthropic
import httpx

import config
import store

MODEL = "claude-haiku-4-5"
MCP_BETA = "mcp-client-2025-11-20"
TELEGRAM_API = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"

_anthropic = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY)

# access tokens are cheap to re-derive but expensive to refresh (each
# refresh rotates the stored refresh token), so cache per user in memory.
_access_tokens: dict[str, tuple[str, float]] = {}  # user_id -> (token, expires_at)
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _get_access_token(user_id: str) -> str:
    """Returns a valid bearer token for this server's own /mcp, scoped to
    `user_id`, refreshing it when needed. The refresh token rotates on
    every use, so the stored row is overwritten each time.
    """
    cached = _access_tokens.get(user_id)
    if cached and time.time() < cached[1] - 60:
        return cached[0]

    async with _locks[user_id]:
        cached = _access_tokens.get(user_id)
        if cached and time.time() < cached[1] - 60:
            return cached[0]

        cred = store.get_telegram_credential(user_id)
        if not cred:
            raise RuntimeError("Telegram account not linked to an Odoo account")

        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{config.MCP_RESOURCE_URL.rstrip('/')}/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": cred["refresh_token"],
                    "client_id": cred["client_id"],
                },
            )
        resp.raise_for_status()
        data = resp.json()

        store.save_telegram_credential(user_id, cred["client_id"], data["refresh_token"])
        token = data["access_token"]
        _access_tokens[user_id] = (token, time.time() + data.get("expires_in", 3600))
        return token


async def _ask_claude(user_id: str, text: str) -> str:
    access_token = await _get_access_token(user_id)
    response = await _anthropic.beta.messages.create(
        model=MODEL,
        max_tokens=1024,
        betas=[MCP_BETA],
        system=(
            "You are a helpful assistant answering questions about the "
            "user's Odoo data via the connected MCP tools. This is a "
            "Telegram chat - keep replies short and to the point."
        ),
        mcp_servers=[
            {
                "type": "url",
                "url": f"{config.MCP_RESOURCE_URL.rstrip('/')}/mcp",
                "name": "odoo-assistant",
                "authorization_token": access_token,
            }
        ],
        tools=[{"type": "mcp_toolset", "mcp_server_name": "odoo-assistant"}],
        messages=[{"role": "user", "content": text}],
    )
    parts = [block.text for block in response.content if block.type == "text"]
    return "\n".join(parts) or "(no response)"


async def _send_message(chat_id: int, text: str) -> None:
    async with httpx.AsyncClient() as client:
        await client.post(f"{TELEGRAM_API}/sendMessage", json={"chat_id": chat_id, "text": text})


async def _handle_link(chat_id: int, telegram_user_id: int, text: str) -> None:
    code = text.removeprefix("/link").strip()
    if not code:
        await _send_message(chat_id, "Usage: /link <code> (from the dashboard's Connect Telegram page)")
        return

    user_id = store.consume_telegram_link_code(code)
    if not user_id:
        await _send_message(
            chat_id,
            "That code is invalid or expired. Go back to /connect on the dashboard and generate a new one.",
        )
        return

    store.link_telegram_user(telegram_user_id, user_id)
    await _send_message(chat_id, "Linked! Ask me anything about your Odoo data.")


async def handle_update(update: dict) -> None:
    """Processes one Telegram update in the background."""
    message = update.get("message") or {}
    from_id = message.get("from", {}).get("id")
    text = message.get("text")
    chat_id = message.get("chat", {}).get("id")

    if not text or not chat_id or not from_id:
        return

    if text.startswith("/link"):
        await _handle_link(chat_id, from_id, text)
        return

    if text.startswith("/start"):
        await _send_message(
            chat_id,
            "Hi! To use this bot, link your account first: open the dashboard, "
            "go to /connect, and follow the Telegram steps there.",
        )
        return

    user_id = store.get_linked_telegram_user(from_id)
    if not user_id:
        await _send_message(
            chat_id,
            "This Telegram account isn't linked yet. Open the dashboard's "
            "/connect page and follow the Telegram steps to link it.",
        )
        return

    try:
        reply = await _ask_claude(user_id, text)
    except Exception as exc:  # noqa: BLE001 - surfaced to the user as a plain message
        reply = f"Error: {exc}"

    await _send_message(chat_id, reply)
