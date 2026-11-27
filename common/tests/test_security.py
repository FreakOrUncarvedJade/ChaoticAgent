import pytest
from cryptography.fernet import Fernet

from common.errors import ConfigurationError
from common.security import (
    decrypt_secret,
    encrypt_secret,
    hash_password,
    hash_session_token,
    mask_secret,
    new_session_token,
    verify_password,
)


def test_password_roundtrip_and_rejection():
    encoded = hash_password("secret-pass")
    assert encoded.startswith("scrypt$")
    assert verify_password("secret-pass", encoded) is True
    assert verify_password("wrong-pass", encoded) is False
    assert verify_password("secret-pass", "garbage") is False


def test_session_token_is_random_and_hash_is_stable():
    first, second = new_session_token(), new_session_token()
    assert first != second
    assert hash_session_token(first) == hash_session_token(first)
    assert len(hash_session_token(first)) == 64


def test_encrypt_roundtrip_and_missing_key_fails_loud():
    key = Fernet.generate_key().decode()
    token = encrypt_secret(key, "sk-test-1234567890")
    assert "sk-test" not in token
    assert decrypt_secret(key, token) == "sk-test-1234567890"
    with pytest.raises(ConfigurationError):
        encrypt_secret("", "sk-test")
    with pytest.raises(ConfigurationError):
        decrypt_secret("", token)


def test_mask_secret_keeps_only_edges():
    assert mask_secret(None) == ""
    assert mask_secret("") == ""
    assert mask_secret("short") == "****"
    assert mask_secret("sk-1234567890abcdef") == "sk-1****cdef"
