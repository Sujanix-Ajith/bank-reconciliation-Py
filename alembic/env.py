"""Alembic environment. The database address comes from the application settings."""

from alembic import context
from app.core import models  # noqa: F401
from app.core.database import Base, get_engine

target_metadata = Base.metadata


def run() -> None:
    """Run the migrations on the configured database."""
    engine = get_engine()
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=connection.dialect.name == "sqlite",
        )
        with context.begin_transaction():
            context.run_migrations()


run()
