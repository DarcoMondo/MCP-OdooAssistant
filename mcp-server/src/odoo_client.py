import xmlrpc.client

from fastmcp.server.dependencies import get_access_token

import store


class OdooClient:
    """Single chokepoint for all Odoo XML-RPC calls.

    Multi-tenant and multi-connection: each authenticated Cognito user
    (identified by their `sub`, embedded in the access token by
    CognitoProviderWithIdentity in server.py) can have
    several named Odoo connections (via store.py). Every tool call resolves
    which one to use — explicitly via `connection_name`, or automatically
    when the user only has one — and caches its own XML-RPC session, keyed
    on (user, connection name), so nobody's calls can ever reuse another
    user's or another connection's credentials. Every tool in server.py
    must go through call_kw() so the method allowlist is enforced no matter
    what a tool implementation does later.
    """

    ALLOWED_METHODS = frozenset(
        {"search_read", "read", "fields_get", "search_count", "search"}
    )

    def __init__(self):
        self._sessions: dict[tuple, dict] = {}

    def _current_user_id(self) -> str:
        token = get_access_token()
        sub = None
        if token:
            # The OAuth proxy (server.py) issues its own reference tokens to
            # MCP clients and embeds the upstream Cognito identity under
            # claims["upstream_claims"] rather than the top-level `subject`
            # field, which only reflects the dynamically registered client.
            upstream = (token.claims or {}).get("upstream_claims") or {}
            sub = upstream.get("sub") or token.subject
        if not sub:
            raise RuntimeError("No authenticated user for this request")
        return sub

    def _resolve_config(self, user_id: str, connection_name: str | None) -> dict:
        configs = store.list_odoo_configs(user_id)
        if not configs:
            raise RuntimeError(
                "No Odoo connection configured yet - go to /config to add one"
            )

        if connection_name:
            for cfg in configs:
                if cfg["config_name"] == connection_name:
                    return cfg
            names = ", ".join(c["config_name"] for c in configs)
            raise RuntimeError(
                f"No connection named '{connection_name}'. Available: {names}"
            )

        if len(configs) == 1:
            return configs[0]

        names = ", ".join(c["config_name"] for c in configs)
        raise RuntimeError(
            f"You have multiple Odoo connections configured — pass "
            f"connection_name to say which one. Available: {names}"
        )

    def _session(self, session_key: tuple, cfg: dict) -> dict:
        key = (cfg["odoo_url"], cfg["odoo_db"], cfg["odoo_username"], cfg["odoo_api_key"])
        session = self._sessions.get(session_key)
        if session and session["key"] == key:
            return session

        session = {
            "key": key,
            "common": xmlrpc.client.ServerProxy(f"{cfg['odoo_url']}/xmlrpc/2/common"),
            "models": xmlrpc.client.ServerProxy(f"{cfg['odoo_url']}/xmlrpc/2/object"),
            "uid": None,
        }
        self._sessions[session_key] = session
        return session

    def list_connections(self) -> list[dict]:
        user_id = self._current_user_id()
        return [
            {
                "connection_name": cfg["config_name"],
                "odoo_url": cfg["odoo_url"],
                "odoo_db": cfg["odoo_db"],
                "odoo_username": cfg["odoo_username"],
            }
            for cfg in store.list_odoo_configs(user_id)
        ]

    def call_kw(
        self,
        connection_name: str | None,
        model: str,
        method: str,
        args: list,
        kwargs: dict | None = None,
    ):
        if method not in self.ALLOWED_METHODS:
            raise PermissionError(
                f"Method '{method}' is not permitted (allowlist: {sorted(self.ALLOWED_METHODS)})"
            )
        user_id = self._current_user_id()
        cfg = self._resolve_config(user_id, connection_name)
        session_key = (user_id, cfg["config_name"])
        session = self._session(session_key, cfg)

        if session["uid"] is None:
            uid = session["common"].authenticate(
                cfg["odoo_db"], cfg["odoo_username"], cfg["odoo_api_key"], {}
            )
            if not uid:
                raise RuntimeError(
                    f"Odoo authentication failed for connection "
                    f"'{cfg['config_name']}' - check the settings at /config"
                )
            session["uid"] = uid

        return session["models"].execute_kw(
            cfg["odoo_db"], session["uid"], cfg["odoo_api_key"], model, method, args, kwargs or {}
        )
