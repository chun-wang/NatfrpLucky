"""Helpers for Lucky 3.x's challenge-based login.

Lucky 3.x no longer accepts a plaintext password at ``POST /api/login``.  The
login page fetches an RSA public key from ``GET /api/login/challenge``, encrypts
a small JSON payload with RSAES-PKCS1-v1_5 and sends the base64 ciphertext
(one or more chunks joined by ``.``) back to ``POST /api/login``.

Only public-key encryption is needed, so this module intentionally uses the
Python standard library instead of adding a cryptography dependency.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
from typing import Any

# The Lucky web client splits at 120 UTF-8 bytes, measured without splitting a
# Unicode code point.
CLIENT_CHUNK_BYTES = 120


def _read_der(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset + 2 > len(data):
        raise ValueError("DER 数据不完整")
    tag = data[offset]
    offset += 1
    length = data[offset]
    offset += 1
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 4 or offset + count > len(data):
            raise ValueError("DER 长度字段无效")
        length = int.from_bytes(data[offset : offset + count], "big")
        offset += count
    end = offset + length
    if end > len(data):
        raise ValueError("DER 数据长度超出范围")
    return tag, data[offset:end], end


def _rsa_public_from_der(data: bytes) -> tuple[int, int]:
    tag, body, end = _read_der(data, 0)
    if tag != 0x30 or end != len(data):
        raise ValueError("RSA 公钥 DER 格式无法识别")

    # PKCS#1 RSAPublicKey is a SEQUENCE of two INTEGERs.
    if body and body[0] == 0x02:
        _, modulus_bytes, pos = _read_der(body, 0)
        tag, exponent_bytes, pos = _read_der(body, pos)
        if tag != 0x02 or pos != len(body):
            raise ValueError("RSA 公钥格式无法识别")
        return int.from_bytes(modulus_bytes, "big"), int.from_bytes(exponent_bytes, "big")

    # SubjectPublicKeyInfo: AlgorithmIdentifier + BIT STRING(RSAPublicKey).
    tag, _algorithm, pos = _read_der(body, 0)
    if tag != 0x30:
        raise ValueError("RSA 公钥算法标识格式无法识别")
    tag, bit_string, pos = _read_der(body, pos)
    if tag != 0x03 or not bit_string or pos != len(body) or bit_string[0] != 0:
        raise ValueError("RSA 公钥 BIT STRING 格式无法识别")
    tag, inner, inner_end = _read_der(bit_string[1:], 0)
    if tag != 0x30 or inner_end != len(bit_string) - 1:
        raise ValueError("RSA 公钥内部结构无法识别")
    tag, modulus_bytes, pos = _read_der(inner, 0)
    if tag != 0x02:
        raise ValueError("RSA 公钥缺少模数")
    tag, exponent_bytes, pos = _read_der(inner, pos)
    if tag != 0x02 or pos != len(inner):
        raise ValueError("RSA 公钥缺少指数")
    return int.from_bytes(modulus_bytes, "big"), int.from_bytes(exponent_bytes, "big")


def parse_rsa_public_key(pem: str) -> tuple[int, int]:
    """Parse a PEM RSA public key into ``(modulus, exponent)``."""
    text = (pem or "").strip()
    if not text:
        raise ValueError("RSA 公钥为空")
    if "BEGIN" in text:
        lines = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.strip().startswith("-----")
        ]
        encoded = "".join(lines)
    else:
        encoded = "".join(text.split())
    try:
        der = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise ValueError("RSA 公钥不是有效的 Base64/PEM") from exc
    modulus, exponent = _rsa_public_from_der(der)
    if modulus <= 0 or exponent <= 1:
        raise ValueError("RSA 公钥参数无效")
    return modulus, exponent


def _pkcs1_v1_5_encrypt(message: bytes, modulus: int, exponent: int) -> str:
    key_bytes = (modulus.bit_length() + 7) // 8
    if len(message) > key_bytes - 11:
        raise ValueError("RSA 明文长度超过密钥限制")
    padding_length = key_bytes - len(message) - 3
    padding = bytearray()
    while len(padding) < padding_length:
        padding.extend(
            byte for byte in secrets.token_bytes(padding_length - len(padding) + 8) if byte
        )
    encoded = b"\x00\x02" + bytes(padding[:padding_length]) + b"\x00" + message
    encrypted = pow(int.from_bytes(encoded, "big"), exponent, modulus)
    return base64.b64encode(encrypted.to_bytes(key_bytes, "big")).decode("ascii")


def chunk_utf8(text: str, limit: int = CLIENT_CHUNK_BYTES) -> list[str]:
    """Split *text* into chunks of at most *limit* UTF-8 bytes, by code point."""
    if limit <= 0:
        raise ValueError("分块大小必须大于 0")
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for character in text:
        char_size = len(character.encode("utf-8"))
        if current and size + char_size > limit:
            chunks.append("".join(current))
            current = []
            size = 0
        current.append(character)
        size += char_size
    if current:
        chunks.append("".join(current))
    return chunks


def _json_for_login(payload: dict[str, Any]) -> str:
    """Serialize like the Lucky web client (compact UTF-8 JSON)."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Well-formed JSON.stringify escapes lone UTF-16 surrogates; JSON parsers
    # such as Python's may also surface them as lone code points.
    return re.sub(
        r"[\ud800-\udfff]", lambda match: f"\\u{ord(match.group(0)):04x}", text
    )


def encrypt_login_payload(payload: dict[str, Any], public_key_pem: str) -> str:
    """Encrypt a Lucky 3.x login payload and return the ``cipherText`` string."""
    modulus, exponent = parse_rsa_public_key(public_key_pem)
    key_bytes = (modulus.bit_length() + 7) // 8
    max_plaintext = key_bytes - 11
    if max_plaintext <= 0:
        raise ValueError("RSA 公钥长度不足")
    limit = min(CLIENT_CHUNK_BYTES, max_plaintext)
    text = _json_for_login(payload)
    chunks = chunk_utf8(text, limit)
    if not chunks:
        raise ValueError("登录载荷为空")
    return ".".join(
        _pkcs1_v1_5_encrypt(chunk.encode("utf-8"), modulus, exponent)
        for chunk in chunks
    )
