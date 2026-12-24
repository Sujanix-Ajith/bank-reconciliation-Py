"""Encrypted file store for uploaded statements and background exports."""

import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.crypto import decrypt_bytes, encrypt_bytes
from app.core.settings import get_settings
from app.services import config


def store_path(db: Session) -> Path:
    """Return the folder of the file store."""
    return Path(config.get_value(db, "file_store_path") or get_settings().file_store)


def save(db: Session, content: bytes, folder: str) -> str:
    """Encrypt and write a file; return its full path."""
    target = store_path(db) / folder
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{uuid.uuid4().hex}.enc"
    path.write_bytes(encrypt_bytes(content))
    return str(path)


def load(path: str) -> bytes:
    """Read and decrypt a stored file."""
    return decrypt_bytes(Path(path).read_bytes())


def discard(path: str) -> None:
    """Remove a file whose database transaction failed."""
    Path(path).unlink(missing_ok=True)
