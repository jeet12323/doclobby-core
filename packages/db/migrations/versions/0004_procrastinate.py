"""Procrastinate's job tables, so the worker runs outbox work on Procrastinate.

Commands still write outbox rows in their own transaction (rule 3). The worker's relay moves
each due row into a Procrastinate job in one transaction, and Procrastinate runs it: retries,
locks per conversation, and periodic jobs.

The schema SQL comes from the installed Procrastinate (3.11) so it matches the library. When
Procrastinate is upgraded, add a migration that runs the library's own migration files for
the versions in between; never edit this one.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-12
"""

from alembic import op
from procrastinate import SyncPsycopgConnector, schema

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = schema.SchemaManager(SyncPsycopgConnector()).get_schema()
    # The raw psycopg connection (same connection, same transaction) runs the PL/pgSQL as is:
    # SQLAlchemy's text() would read ":name" in function bodies as bind parameters.
    op.get_bind().connection.driver_connection.execute(sql)  # type: ignore[union-attr]


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
