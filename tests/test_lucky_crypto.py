from __future__ import annotations

import json
import unittest

from natfrp_lucky.lucky_crypto import (
    chunk_utf8,
    encrypt_login_payload,
    parse_rsa_public_key,
)
from tests.rsa_helpers import TEST_KEY, decrypt_cipher_text


class LuckyCryptoTests(unittest.TestCase):
    def test_public_key_parses_and_matches_fixture(self) -> None:
        modulus, exponent = parse_rsa_public_key(TEST_KEY["public_pem"])
        self.assertEqual(modulus, int(TEST_KEY["n_hex"], 16))
        self.assertEqual(exponent, 65537)

    def test_chunking_keeps_utf8_code_points_intact(self) -> None:
        text = "中文😀" * 30
        chunks = chunk_utf8(text, 20)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(chunk.encode("utf-8")) <= 20 for chunk in chunks))
        # Each chunk must still be valid UTF-8 text (no split code point).
        self.assertTrue(all(chunk.encode("utf-8").decode("utf-8") == chunk for chunk in chunks))

    def test_short_payload_is_one_rsa_block(self) -> None:
        payload = {
            "account": "admin",
            "password": "secret",
            "twoFA": "",
            "challengeId": "c1",
            "nonce": "n1",
        }
        cipher = encrypt_login_payload(payload, TEST_KEY["public_pem"])
        self.assertEqual(len(cipher.split(".")), 1)
        self.assertEqual(json.loads(decrypt_cipher_text(cipher)), payload)

    def test_long_payload_is_chunked_and_roundtrips(self) -> None:
        payload = {
            "account": "admin",
            "password": "密码😀" * 60,
            "twoFA": "123456",
            "challengeId": "c1",
            "nonce": "n1",
        }
        cipher = encrypt_login_payload(payload, TEST_KEY["public_pem"])
        parts = cipher.split(".")
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) > 0 for part in parts))
        self.assertEqual(json.loads(decrypt_cipher_text(cipher)), payload)


if __name__ == "__main__":
    unittest.main()
