"""Compatibility with teresis-sync/1 bundles written before acceleration."""

import sys
import unittest
from unittest.mock import patch

from teresis import sync


class SyncCryptoTests(unittest.TestCase):
    def test_fixed_bundle(self):
        payload = b"teresis-sync/1\n" * 5
        expected = {
            "format": "teresis-sync/1",
            "kdf": {"name": "pbkdf2-hmac-sha256", "iterations": 200000,
                    "salt": "AAECAwQFBgcICQoLDA0ODw=="},
            "cipher": {"name": "chacha20-hmac-sha256", "nonce": "AAECAwQFBgcICQoL"},
            "mac": "TPAiHK93+frshxPsL0Npi7CaAQqEkwdEU4MDbvk7DC0=",
            "ciphertext": (
                "SJapOxrSiL4ijfbmKNABiPu6vlUdpCkuhWVo8M0ArMWTxLyHWoPWqtgE/5QTTQy8"
                "ZR0VO4zQW9DxID6e3u+BYZG+21GCfFOubv6r"
            ),
            "plain_bytes": 75,
        }
        with patch.object(sync.os, "urandom", side_effect=lambda n: bytes(range(n))):
            current = sync.encrypt(payload, "test passphrase")
            with patch.dict(sys.modules, {"cryptography.hazmat.primitives.ciphers": None}):
                fallback = sync.encrypt(payload, "test passphrase")
                self.assertEqual(sync.decrypt(current, "test passphrase"), payload)
        self.assertEqual(current, expected)
        self.assertEqual(fallback, expected)
        self.assertEqual(sync.decrypt(fallback, "test passphrase"), payload)

    def test_zero_key_and_nonce(self):
        expected = bytes.fromhex(
            "76b8e0ada0f13d90405d6ae55386bd28bdd219b8a08ded1aa836efcc8b770dc7"
            "da41597c5157488d7724e03fb8d84a376a43b8f41518a11cc387b669b2ee6586"
        )
        self.assertEqual(sync.chacha20_xor(bytes(32), bytes(12), bytes(64)), expected)

    def test_native_matches_python_at_block_boundaries(self):
        key = bytes(range(32))
        nonce = bytes.fromhex("ffffffff0102030405060708")
        if sync._chacha20_native(key, nonce, b"") is None:
            self.skipTest("native ChaCha20 unavailable")
        for length in (0, 1, 63, 64, 65, 127, 128, 129, 4095, 4096, 4097):
            with self.subTest(length=length):
                data = (bytes(range(256)) * 17)[:length]
                expected = sync._chacha20_python(key, nonce, data)
                with patch.object(sync, "_chacha20_python", side_effect=AssertionError):
                    self.assertEqual(sync.chacha20_xor(key, nonce, data), expected)
                    self.assertEqual(sync.chacha20_xor(key, nonce, expected), data)

    def test_unsupported_backend_uses_python(self):
        try:
            from cryptography.exceptions import UnsupportedAlgorithm
        except ImportError:
            self.skipTest("cryptography unavailable")
        with patch("cryptography.hazmat.primitives.ciphers.Cipher",
                   side_effect=UnsupportedAlgorithm("ChaCha20 unavailable")):
            args = (bytes(32), bytes(12), b"payload")
            self.assertEqual(sync.chacha20_xor(*args), sync._chacha20_python(*args))

    def test_invalid_lengths(self):
        for key_size, nonce_size in ((31, 12), (33, 12), (32, 11), (32, 13)):
            with self.assertRaises(ValueError):
                sync.chacha20_xor(bytes(key_size), bytes(nonce_size), b"")
