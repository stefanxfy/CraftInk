"""AES-GCM API key cipher (T137).

Encryption shape (per FR-026):
    ciphertext = base64( nonce_12B || aes_gcm( kek, nonce, plaintext, None ) )
Decryption is fail-closed: any tampering raises SecurityError so we never
accidentally store plaintext after a failed key rotation.
"""
from __future__ import annotations

import base64
import logging
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.settings import get_settings
from app.domain.shared.errors import SecurityError

logger = logging.getLogger(__name__)


class ApiKeyCipher:
    """Stateless wrapper around AES-GCM with a single 256-bit KEK.

    Supports key rotation: `rotate(...)` returns a NEW cipher using a freshly
    supplied KEK. Re-encryption of stored ciphertexts is the caller's job.
    """

    def __init__(self, kek_b64: str | None = None) -> None:
        settings = get_settings()
        raw = kek_b64 or settings.api_key_encryption_kek
        if not raw:
            raise SecurityError(
                "API_KEY_ENCRYPTION_KEK is not configured (32-byte base64 expected)."
            )
        try:
            raw_bytes = base64.b64decode(raw, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise SecurityError("API_KEY_ENCRYPTION_KEK must be valid base64.") from exc
        if len(raw_bytes) != 32:
            raise SecurityError(
                f"API_KEY_ENCRYPTION_KEK must be 32 bytes (got {len(raw_bytes)})."
            )
        self._kek = AESGCM(raw_bytes)

    def encrypt(self, plaintext: str) -> str:
        if not isinstance(plaintext, str):
            raise SecurityError("api key must be str")
        nonce = os.urandom(12)
        ciphertext = self._kek.encrypt(nonce, plaintext.encode("utf-8"), None)
        return base64.b64encode(nonce + ciphertext).decode("ascii")

    def decrypt(self, blob: str) -> str:
        try:
            raw = base64.b64decode(blob, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise SecurityError("ciphertext is not valid base64") from exc
        if len(raw) <= 12:
            raise SecurityError("ciphertext too short")
        nonce, ciphertext = raw[:12], raw[12:]
        try:
            plaintext = self._kek.decrypt(nonce, ciphertext, None)
        except InvalidTag as exc:
            logger.warning("api key decrypt: invalid tag")
            raise SecurityError("api key decryption failed") from exc
        return plaintext.decode("utf-8")

    def masked(self, plaintext: str) -> str:
        if len(plaintext) <= 8:
            return "*" * len(plaintext)
        return f"{plaintext[:3]}***{plaintext[-3:]}"
