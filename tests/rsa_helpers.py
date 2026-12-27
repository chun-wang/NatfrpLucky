"""RSA test helpers (test-only key; never use outside the test suite)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

TEST_KEY = json.loads(
    (Path(__file__).with_name("rsa_test_key.json")).read_text(encoding="utf-8")
)
_MODULUS = int(TEST_KEY["n_hex"], 16)
_PRIVATE_EXPONENT = int(TEST_KEY["d_hex"], 16)
_KEY_BYTES = (_MODULUS.bit_length() + 7) // 8


def decrypt_cipher_text(cipher_text: str) -> str:
    """Decrypt Lucky's ``chunk.chunk`` ciphertext using the test private key."""
    parts: list[bytes] = []
    for chunk in cipher_text.split("."):
        raw = base64.b64decode(chunk)
        if len(raw) != _KEY_BYTES:
            raise AssertionError("unexpected RSA ciphertext length")
        number = pow(int.from_bytes(raw, "big"), _PRIVATE_EXPONENT, _MODULUS)
        encoded = number.to_bytes(_KEY_BYTES, "big")
        if not encoded.startswith(b"\x00\x02"):
            raise AssertionError("invalid PKCS#1 v1.5 padding")
        separator = encoded.find(b"\x00", 2)
        if separator < 0:
            raise AssertionError("missing PKCS#1 v1.5 separator")
        parts.append(encoded[separator + 1 :])
    return b"".join(parts).decode("utf-8")
