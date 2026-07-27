"""Unit tests for ``ApiKeyCipher`` (T130 / US6 / FR-026).

Covers:
- Round-trip (encrypt → decrypt) returns the original plaintext.
- Two encrypts of the same plaintext produce different ciphertexts
  (random nonce — guards against nonce reuse regressions).
- Tampered ciphertext raises ``SecurityError`` (fail-closed).
- ``masked`` truncates and adds the ``***`` separator.
- Bad KEK configuration raises ``SecurityError`` (32-byte requirement).

Deferred to batch pytest run: live execution.
"""
from __future__ import annotations

import base64
import os

import pytest

from app.domain.shared.errors import SecurityError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def kek_b64() -> str:
    """Fresh 32-byte KEK encoded as base64."""
    return base64.b64encode(os.urandom(32)).decode("ascii")


@pytest.fixture
def cipher(kek_b64: str) -> ApiKeyCipher:
    return ApiKeyCipher(kek_b64=kek_b64)


# ------------------------------------------------------------------
# Round-trip
# ------------------------------------------------------------------


def test_encrypt_decrypt_round_trip(cipher: ApiKeyCipher) -> None:
    plaintext = "sk-test-1234567890abcdef"
    blob = cipher.encrypt(plaintext)
    assert isinstance(blob, str)
    assert cipher.decrypt(blob) == plaintext


def test_encrypt_produces_nonce_randomized_ciphertext(cipher: ApiKeyCipher) -> None:
    """Same plaintext, different nonces → different ciphertext blobs."""
    plaintext = "sk-test-fixed-plaintext"
    blobs = {cipher.encrypt(plaintext) for _ in range(5)}
    assert len(blobs) == 5  # nonce is 12 random bytes per call


def test_decrypt_returns_correct_utf8(cipher: ApiKeyCipher) -> None:
    plaintext = "中文 api key 还可以 🎉"
    assert cipher.decrypt(cipher.encrypt(plaintext)) == plaintext


# ------------------------------------------------------------------
# Tampering / failure modes
# ------------------------------------------------------------------


def test_tampered_ciphertext_raises_security_error(cipher: ApiKeyCipher) -> None:
    blob = cipher.encrypt("sk-test")
    # Flip the last base64 character → ciphertext bytes change → tag fails.
    head, tail = blob[:-1], blob[-1]
    flipped = "A" if tail != "A" else "B"
    tampered = head + flipped
    with pytest.raises(SecurityError):
        cipher.decrypt(tampered)


def test_garbage_base64_raises_security_error(cipher: ApiKeyCipher) -> None:
    with pytest.raises(SecurityError):
        cipher.decrypt("@@@@")


def test_short_ciphertext_raises_security_error(cipher: ApiKeyCipher) -> None:
    """< 12 bytes means the nonce prefix is incomplete."""
    short = base64.b64encode(b"abc").decode("ascii")
    with pytest.raises(SecurityError):
        cipher.decrypt(short)


def test_non_str_plaintext_raises(cipher: ApiKeyCipher) -> None:
    with pytest.raises(SecurityError):
        cipher.encrypt(b"bytes-not-str")  # type: ignore[arg-type]


# ------------------------------------------------------------------
# masked
# ------------------------------------------------------------------


def test_masked_short_key_returns_all_asterisks(cipher: ApiKeyCipher) -> None:
    assert cipher.masked("ab") == "**"
    assert cipher.masked("12345678") == "********"


def test_masked_long_key_truncates(cipher: ApiKeyCipher) -> None:
    out = cipher.masked("sk-verylongapikeyasdf")
    assert out.startswith("sk-")
    assert out.endswith("sdf")
    assert "***" in out
    assert len(out) < len("sk-verylongapikeyasdf")


# ------------------------------------------------------------------
# KEK validation
# ------------------------------------------------------------------


def test_invalid_kek_length_raises_security_error() -> None:
    short_kek = base64.b64encode(b"too-short").decode("ascii")
    with pytest.raises(SecurityError):
        ApiKeyCipher(kek_b64=short_kek)


def test_non_base64_kek_raises_security_error() -> None:
    with pytest.raises(SecurityError):
        ApiKeyCipher(kek_b64="!!!not-base64@@@")


def test_different_kek_cannot_decrypt() -> None:
    """Rotating the KEK must immediately invalidate prior ciphertexts.

    Re-encryption of stored rows is the caller's job — but the cipher must
    refuse to decrypt under the wrong key (FR-026 fail-closed)."""
    plain = "sk-old"
    a = ApiKeyCipher(kek_b64=base64.b64encode(os.urandom(32)).decode("ascii"))
    b = ApiKeyCipher(kek_b64=base64.b64encode(os.urandom(32)).decode("ascii"))
    blob = a.encrypt(plain)
    with pytest.raises(SecurityError):
        b.decrypt(blob)