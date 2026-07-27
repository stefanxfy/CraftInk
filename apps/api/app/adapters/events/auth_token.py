"""WebSocket short-lived token issuer / verifier (T019 / WS protocol)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from app.core.settings import get_settings
from app.domain.shared.errors import SecurityError

logger = logging.getLogger(__name__)


@dataclass
class WsToken:
    user_id: str
    expires_at: int
    nonce: str
    payload: dict[str, Any]

    def encode(self, secret: str) -> str:
        head = json.dumps(self.payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        body = f"{head.decode('utf-8')}|{self.user_id}|{self.expires_at}|{self.nonce}".encode("utf-8")
        digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        return f"{head.decode('utf-8')}.{self.expires_at}.{self.nonce}.{digest}"

    @staticmethod
    def decode(token: str, secret: str) -> "WsToken":
        try:
            head_b64, exp_raw, nonce, digest = token.split(".")
        except ValueError as exc:
            raise SecurityError("WS_TOKEN_MALFORMED") from exc
        body = f"{head_b64}|{head_b64_decode_user(head_b64)}|{exp_raw}|{nonce}".encode("utf-8")
        expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, digest):
            raise SecurityError("WS_TOKEN_INVALID")
        expires = int(exp_raw)
        if expires < int(time.time()):
            raise SecurityError("WS_TOKEN_EXPIRED")
        payload = json.loads(head_b64)
        return WsToken(
            user_id=str(payload.get("user_id", "")),
            expires_at=expires,
            nonce=nonce,
            payload=payload,
        )


def head_b64_decode_user(head: str) -> str:
    try:
        payload = json.loads(head)
    except Exception:  # noqa: BLE001
        return ""
    return str(payload.get("user_id", ""))


def issue_ws_token(user_id: str, *, ttl_seconds: int | None = None, scopes: list[str] | None = None) -> str:
    settings = get_settings()
    ttl = ttl_seconds or settings.ws_token_ttl_seconds
    payload: dict[str, Any] = {"user_id": user_id, "scopes": scopes or []}
    token = WsToken(
        user_id=user_id,
        expires_at=int(time.time()) + ttl,
        nonce=hashlib.sha1(f"{user_id}-{time.time()}".encode("utf-8")).hexdigest()[:16],
        payload=payload,
    )
    return token.encode(settings.jwt_secret)


def verify_ws_token(token: str) -> WsToken:
    settings = get_settings()
    return WsToken.decode(token, settings.jwt_secret)


class WsTokenIssuer:
    def issue(self, user_id: str, *, ttl_seconds: int | None = None, scopes: list[str] | None = None) -> str:
        return issue_ws_token(user_id, ttl_seconds=ttl_seconds, scopes=scopes)

    def verify(self, token: str) -> WsToken:
        return verify_ws_token(token)
