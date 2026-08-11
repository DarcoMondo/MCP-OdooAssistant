import base64
import hashlib
import hmac
import json
import time

SESSION_TTL_SECONDS = 86400


def create_signed_token(secret: str, data: dict, ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    """Encode `data` plus an expiry into an HMAC-signed, base64url token.

    Used for the /config browser session and PKCE cookies — not a JWT, just
    enough to let this server trust its own cookies without a database
    lookup on every request.
    """
    payload = json.dumps({**data, "exp": time.time() + ttl_seconds}).encode()
    sig = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
    return f"{base64.urlsafe_b64encode(payload).decode()}.{base64.urlsafe_b64encode(sig).decode()}"


def verify_signed_token(secret: str, token: str) -> dict | None:
    """Return the original data if `token` has a valid signature and hasn't
    expired, otherwise None. Never raises on malformed input.
    """
    try:
        payload_b64, sig_b64 = token.split(".")
        payload = base64.urlsafe_b64decode(payload_b64.encode())
        sig = base64.urlsafe_b64decode(sig_b64.encode())
    except (ValueError, base64.binascii.Error):
        return None

    expected_sig = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected_sig):
        return None

    try:
        data = json.loads(payload)
        if data["exp"] > time.time():
            return data
    except (ValueError, KeyError):
        pass
    return None
