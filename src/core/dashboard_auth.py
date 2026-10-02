"""Tokens assinados (HMAC-SHA256) para os links do dashboard.

Formato: ``base64url(json{uid, exp}) + "." + base64url(hmac)``.
Sem chave configurada, `sign` levanta ValueError e `verify` devolve None (fail-closed).
"""

import base64
import hashlib
import hmac
import json
import time
from typing import Optional

from src.config import settings


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key(key: Optional[str]) -> Optional[bytes]:
    k = key if key is not None else settings.dashboard_signing_key
    return k.encode("utf-8") if k else None


def sign(uid: str, ttl_seconds: int, key: Optional[str] = None) -> str:
    k = _key(key)
    if not k:
        raise ValueError("DASHBOARD_SIGNING_KEY não configurada.")
    payload = _b64(json.dumps({"uid": str(uid), "exp": int(time.time()) + int(ttl_seconds)},
                              separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(k, payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def verify(token: Optional[str], key: Optional[str] = None) -> Optional[dict]:
    k = _key(key)
    if not k or not token or not isinstance(token, str) or token.count(".") != 1:
        return None
    payload, sig = token.split(".")
    try:
        expected = _b64(hmac.new(k, payload.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(_unb64(payload))
        if not isinstance(data, dict) or int(data["exp"]) <= time.time():
            return None
        return data
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None
