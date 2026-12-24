"""Database engine, session and the column types used by the models."""

from collections.abc import Iterator
from decimal import Decimal
from functools import lru_cache
from typing import Any

from sqlalchemy import BigInteger, Numeric, String, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

from app.core.crypto import decrypt_bytes, encrypt_bytes
from app.core.settings import get_settings

CENT = Decimal("0.01")


class Base(DeclarativeBase):
    """Base class of all models."""

    __table_args__: Any = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}


class Money(TypeDecorator):
    """DECIMAL(14,2) on MySQL. SQLite has no decimal type, so paise are stored as integers."""

    impl = Numeric(14, 2)
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        """Choose the column type for the database in use."""
        if dialect.name == "sqlite":
            return dialect.type_descriptor(BigInteger())
        return dialect.type_descriptor(Numeric(14, 2))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        """Convert a value before it is stored."""
        if value is None:
            return None
        if isinstance(value, float):
            raise TypeError("Amounts must be Decimal, not float")
        amount = Decimal(value).quantize(CENT)
        return int(amount * 100) if dialect.name == "sqlite" else amount

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        """Convert a stored value when it is read."""
        if value is None:
            return None
        if dialect.name == "sqlite":
            return (Decimal(value) / 100).quantize(CENT)
        return Decimal(value).quantize(CENT)


class EncryptedText(TypeDecorator):
    """Text encrypted at rest."""

    impl = String(512)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        """Convert a value before it is stored."""
        return encrypt_bytes(value.encode()).decode() if value else value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        """Convert a stored value when it is read."""
        return decrypt_bytes(value.encode()).decode() if value else value


@lru_cache
def get_engine() -> Engine:
    """Create the engine on first use."""
    url = get_settings().database_url
    if url.startswith("sqlite"):
        engine = create_engine(
            url, connect_args={"check_same_thread": False, "timeout": 15}, hide_parameters=True
        )

        @event.listens_for(engine, "connect")
        def _pragmas(connection: Any, _record: Any) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

        return engine
    return create_engine(
        url, pool_pre_ping=True, pool_recycle=1800, pool_size=10, hide_parameters=True
    )


def new_session() -> Session:
    """Open a database session."""
    return sessionmaker(get_engine(), expire_on_commit=False)()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, rolled back unless committed."""
    session = new_session()
    try:
        yield session
    finally:
        session.close()
