"""Alembic environment. Migrations are hand-written SQL; there is no autogenerate."""

import os

from alembic import context
from sqlalchemy import create_engine, pool

from packages.db.engine import normalize_url

url = os.environ.get("DATABASE_URL")
if not url:
    raise RuntimeError("DATABASE_URL is not set")


def run_migrations_online() -> None:
    engine = create_engine(normalize_url(url), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(url=normalize_url(url), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_migrations_online()
