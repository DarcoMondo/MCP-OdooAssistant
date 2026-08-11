import datetime
import secrets
import threading
import time

from psycopg2.pool import SimpleConnectionPool

import config

_LINK_CODE_TTL_SECONDS = 600

_CACHE_TTL_SECONDS = 30

_pool: SimpleConnectionPool | None = None
_pool_lock = threading.Lock()
_list_cache: dict[str, tuple] = {}  # user_id -> (list[dict], fetched_at)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS odoo_config (
    user_id TEXT NOT NULL,
    config_name TEXT NOT NULL,
    odoo_url TEXT NOT NULL,
    odoo_db TEXT NOT NULL,
    odoo_username TEXT NOT NULL,
    odoo_api_key TEXT NOT NULL,
    PRIMARY KEY (user_id, config_name)
);

-- One row per user who has connected Telegram: the OAuth client_id +
-- refresh_token the bot uses to call /mcp on their behalf. The refresh
-- token rotates on every use (see telegram_bot.py._get_access_token), so
-- this row is overwritten often.
CREATE TABLE IF NOT EXISTS telegram_credentials (
    user_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    refresh_token TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Short-lived codes generated from /connect (while the user is already
-- logged into the dashboard) and redeemed via a /link command sent to the
-- bot, to prove which Telegram account belongs to which Cognito user.
CREATE TABLE IF NOT EXISTS telegram_link_codes (
    code TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

-- The resulting Telegram <-> Cognito user mapping, once a code is redeemed.
CREATE TABLE IF NOT EXISTS telegram_links (
    telegram_user_id BIGINT PRIMARY KEY,
    user_id TEXT NOT NULL,
    linked_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def _get_pool() -> SimpleConnectionPool:
    """Double-checked locking: concurrent requests on a cold start must not
    race to create the pool, and a pool is only ever published to the
    module-level `_pool` once its schema init has actually succeeded — a
    transient failure here must not permanently poison the process into
    thinking the table exists when it doesn't.
    """
    global _pool
    if _pool is not None:
        return _pool

    with _pool_lock:
        if _pool is not None:
            return _pool

        pool = SimpleConnectionPool(
            1,
            5,
            host=config.PGHOST,
            port=config.PGPORT,
            dbname=config.PGDATABASE,
            user=config.PGUSER,
            password=config.PGPASSWORD,
            sslmode=config.PGSSLMODE,
        )
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(_SCHEMA)
            conn.commit()
        finally:
            pool.putconn(conn)

        _pool = pool
    return _pool


def _invalidate(user_id: str) -> None:
    _list_cache.pop(user_id, None)


def list_odoo_configs(user_id: str, use_cache: bool = True) -> list[dict]:
    """Returns all named Odoo connections for this Cognito user (identified
    by their `sub`), ordered by name. Each user only ever sees their own
    rows.
    """
    now = time.time()
    cached = _list_cache.get(user_id)
    if use_cache and cached and now - cached[1] < _CACHE_TTL_SECONDS:
        return cached[0]

    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT config_name, odoo_url, odoo_db, odoo_username, odoo_api_key "
                "FROM odoo_config WHERE user_id = %s ORDER BY config_name",
                (user_id,),
            )
            rows = cur.fetchall()
    finally:
        pool.putconn(conn)

    items = [
        {
            "config_name": row[0],
            "odoo_url": row[1],
            "odoo_db": row[2],
            "odoo_username": row[3],
            "odoo_api_key": row[4],
        }
        for row in rows
    ]
    _list_cache[user_id] = (items, now)
    return items


def _get_odoo_config(user_id: str, config_name: str) -> dict | None:
    for item in list_odoo_configs(user_id):
        if item["config_name"] == config_name:
            return item
    return None


def set_odoo_config(
    user_id: str,
    config_name: str,
    odoo_url: str,
    odoo_db: str,
    odoo_username: str,
    odoo_api_key: str,
) -> None:
    """Creates or updates one named connection. An empty odoo_api_key keeps
    whatever key is already stored for that name, so the form never needs
    to re-display the real key to let someone update the other fields.
    """
    current = _get_odoo_config(user_id, config_name) or {}
    final_key = odoo_api_key or current.get("odoo_api_key", "")

    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO odoo_config
                    (user_id, config_name, odoo_url, odoo_db, odoo_username, odoo_api_key)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id, config_name) DO UPDATE SET
                    odoo_url = EXCLUDED.odoo_url,
                    odoo_db = EXCLUDED.odoo_db,
                    odoo_username = EXCLUDED.odoo_username,
                    odoo_api_key = EXCLUDED.odoo_api_key
                """,
                (user_id, config_name, odoo_url, odoo_db, odoo_username, final_key),
            )
        conn.commit()
    finally:
        pool.putconn(conn)
    _invalidate(user_id)


def delete_odoo_config(user_id: str, config_name: str) -> None:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM odoo_config WHERE user_id = %s AND config_name = %s",
                (user_id, config_name),
            )
        conn.commit()
    finally:
        pool.putconn(conn)
    _invalidate(user_id)


def get_telegram_credential(user_id: str) -> dict | None:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT client_id, refresh_token FROM telegram_credentials WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()
    finally:
        pool.putconn(conn)
    return {"client_id": row[0], "refresh_token": row[1]} if row else None


def save_telegram_credential(user_id: str, client_id: str, refresh_token: str) -> None:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO telegram_credentials (user_id, client_id, refresh_token, updated_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (user_id) DO UPDATE SET
                    client_id = EXCLUDED.client_id,
                    refresh_token = EXCLUDED.refresh_token,
                    updated_at = EXCLUDED.updated_at
                """,
                (user_id, client_id, refresh_token),
            )
        conn.commit()
    finally:
        pool.putconn(conn)


def create_telegram_link_code(user_id: str) -> str:
    """Generates a short one-time code the user pastes into a /link command
    to the bot, proving they own both the browser session (already
    Cognito-authenticated) and the Telegram account they message from.
    """
    code = secrets.token_hex(4)
    expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
        seconds=_LINK_CODE_TTL_SECONDS
    )
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM telegram_link_codes WHERE user_id = %s",
                (user_id,),
            )
            cur.execute(
                "INSERT INTO telegram_link_codes (code, user_id, expires_at) VALUES (%s, %s, %s)",
                (code, user_id, expires_at),
            )
        conn.commit()
    finally:
        pool.putconn(conn)
    return code


def consume_telegram_link_code(code: str) -> str | None:
    """Redeems a /link code: returns the Cognito user_id it belongs to (and
    deletes it) if still valid, or None if unknown/expired. Single-use.
    """
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM telegram_link_codes WHERE code = %s AND expires_at > now() "
                "RETURNING user_id",
                (code,),
            )
            row = cur.fetchone()
        conn.commit()
    finally:
        pool.putconn(conn)
    return row[0] if row else None


def link_telegram_user(telegram_user_id: int, user_id: str) -> None:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO telegram_links (telegram_user_id, user_id, linked_at)
                VALUES (%s, %s, now())
                ON CONFLICT (telegram_user_id) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    linked_at = EXCLUDED.linked_at
                """,
                (telegram_user_id, user_id),
            )
        conn.commit()
    finally:
        pool.putconn(conn)


def get_linked_telegram_user(telegram_user_id: int) -> str | None:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id FROM telegram_links WHERE telegram_user_id = %s",
                (telegram_user_id,),
            )
            row = cur.fetchone()
    finally:
        pool.putconn(conn)
    return row[0] if row else None


def get_telegram_link_for_user(user_id: str) -> int | None:
    """Returns the linked Telegram user id for this Cognito user, if any —
    used by the dashboard to show connected/not-connected state.
    """
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT telegram_user_id FROM telegram_links WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()
    finally:
        pool.putconn(conn)
    return row[0] if row else None


def unlink_telegram_user(user_id: str) -> None:
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM telegram_links WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM telegram_credentials WHERE user_id = %s", (user_id,))
        conn.commit()
    finally:
        pool.putconn(conn)
