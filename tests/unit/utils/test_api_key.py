"""Unit tests for partner API key generation and hashing utilities."""

import hashlib

from app.utils.api_key import generate_api_key, hash_api_key, verify_api_key


class TestGenerateApiKey:
    def test_returns_full_key_prefix_and_hash(self):
        full_key, key_prefix, key_hash = generate_api_key("ipper")

        assert full_key.startswith("ipper_")
        # key_prefix is "<prefix>_<public8>"
        assert key_prefix.startswith("ipper_")
        assert full_key.startswith(key_prefix + "_")
        # hash is the sha256 of the full key
        assert key_hash == hashlib.sha256(full_key.encode()).hexdigest()
        assert len(key_hash) == 64

    def test_keys_are_unique(self):
        keys = {generate_api_key("ipper")[0] for _ in range(50)}
        assert len(keys) == 50

    def test_prefix_is_configurable(self):
        full_key, key_prefix, _ = generate_api_key("ipper_dev")
        assert full_key.startswith("ipper_dev_")
        assert key_prefix.startswith("ipper_dev_")


class TestHashAndVerify:
    def test_hash_is_deterministic(self):
        assert hash_api_key("abc") == hash_api_key("abc")

    def test_verify_accepts_matching_key(self):
        full_key, _, key_hash = generate_api_key("ipper")
        assert verify_api_key(full_key, key_hash) is True

    def test_verify_rejects_wrong_key(self):
        _, _, key_hash = generate_api_key("ipper")
        other_key, _, _ = generate_api_key("ipper")
        assert verify_api_key(other_key, key_hash) is False
