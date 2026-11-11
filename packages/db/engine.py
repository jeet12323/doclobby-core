"""Database engine factory."""

import os
from typing import Any

from sqlalchemy import Engine, create_engine


def normalize_url(url: str) -> str:
    """Accept plain postgres URLs and select the psycopg 3 driver."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def make_engine(url: str | None = None, **kwargs: Any) -> Engine:
    raw = url or os.environ.get("DATABASE_URL")
    if not raw:
        raise RuntimeError("DATABASE_URL is not set")
    options: dict[str, Any] = {"pool_pre_ping": True, "pool_size": 10, "max_overflow": 60}
    options.update(kwargs)
    return create_engine(normalize_url(raw), **options)
