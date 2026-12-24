"""Environment settings. Secrets come only from the environment or the .env file."""

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Values read once at start-up."""

    env: str
    database_url: str
    encryption_key: str
    file_store: Path
    cookie_secure: bool

    @property
    def is_production(self) -> bool:
        """Return True when the application runs in production mode."""
        return self.env == "production"

    @property
    def is_demo(self) -> bool:
        """Return True for the public demo, which holds dummy data and shows its logins."""
        return self.env == "demo"


@lru_cache
def get_settings() -> Settings:
    """Read and validate the environment settings."""
    load_dotenv(BASE_DIR / ".env")
    env = os.getenv("APP_ENV", "production")
    key = os.getenv("ENCRYPTION_KEY", "")
    if not key:
        raise RuntimeError("ENCRYPTION_KEY is not set. Run: python -m app.cli init")
    url = os.getenv("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Run: python -m app.cli init")
    if url.startswith("mysql://"):
        url = url.replace("mysql://", "mysql+pymysql://", 1)
    return Settings(
        env=env,
        database_url=url,
        encryption_key=key,
        file_store=Path(os.getenv("FILE_STORE", str(BASE_DIR / "data" / "files"))),
        cookie_secure=os.getenv("COOKIE_SECURE", "true").lower() != "false",
    )
