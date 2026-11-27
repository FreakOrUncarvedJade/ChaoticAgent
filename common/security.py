import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken

from common.errors import ConfigurationError

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value.encode("ascii"))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def encrypt_secret(key: str, plaintext: str) -> str:
    if not key:
        raise ConfigurationError(
            "未配置 SSA_SETTINGS_KEY，无法保存密钥", details={"env": "SSA_SETTINGS_KEY"}
        )
    try:
        return Fernet(key.encode("ascii")).encrypt(plaintext.encode("utf-8")).decode("ascii")
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(
            "SSA_SETTINGS_KEY 不是合法的 Fernet 密钥", details={"env": "SSA_SETTINGS_KEY"}
        ) from exc


def decrypt_secret(key: str, token: str) -> str:
    if not key:
        raise ConfigurationError(
            "未配置 SSA_SETTINGS_KEY，无法读取密钥", details={"env": "SSA_SETTINGS_KEY"}
        )
    try:
        return Fernet(key.encode("ascii")).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ConfigurationError(
            "SSA_SETTINGS_KEY 无法解密已保存的密钥", details={"env": "SSA_SETTINGS_KEY"}
        ) from exc


def mask_secret(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}****{value[-4:]}"
