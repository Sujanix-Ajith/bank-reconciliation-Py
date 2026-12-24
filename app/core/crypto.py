"""Encryption of account numbers and stored files (AES via Fernet)."""

import hashlib
import hmac
from functools import lru_cache

from cryptography.fernet import Fernet

from app.core.settings import get_settings


@lru_cache
def _fernet() -> Fernet:
    return Fernet(get_settings().encryption_key.encode())


def encrypt_bytes(data: bytes) -> bytes:
    """Encrypt bytes with the application key."""
    return _fernet().encrypt(data)


def decrypt_bytes(data: bytes) -> bytes:
    """Decrypt bytes written by encrypt_bytes."""
    return _fernet().decrypt(data)


def blind_index(value: str) -> str:
    """Return a keyed hash so that encrypted values can still be checked for uniqueness."""
    key = get_settings().encryption_key.encode()
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()
