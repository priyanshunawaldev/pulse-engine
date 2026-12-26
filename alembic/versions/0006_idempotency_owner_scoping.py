"""Scope idempotency keys by owner_id with partial unique indexes

Revision ID: 0006_idempotency_owner_scoping
Revises: 0005_api_key_hash_length
Create Date: 2026-12-27 00:08:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_idempotency_owner_scoping"
down_revision: str | None = "0005_api_key_hash_length"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Add nullable owner_id columns
    op.add_column("idempotency_records", sa.Column("owner_id", sa.String(length=128), nullable=True))
    op.create_index("ix_idempotency_records_owner_id", "idempotency_records", ["owner_id"])

    op.add_column("transactions", sa.Column("owner_id", sa.String(length=128), nullable=True))
    op.create_index("ix_transactions_owner_id", "transactions", ["owner_id"])

    # 2. Replace global unique constraints with tenant-scoped partial unique indexes
    op.drop_constraint("idempotency_records_idempotency_key_key", "idempotency_records", type_="unique")
    op.create_index(
        "uq_idempotency_key_unscoped",
        "idempotency_records",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NULL"),
        sqlite_where=sa.text("owner_id IS NULL"),
    )
    op.create_index(
        "uq_idempotency_owner_key",
        "idempotency_records",
        ["owner_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NOT NULL"),
        sqlite_where=sa.text("owner_id IS NOT NULL"),
    )

    op.drop_constraint("transactions_idempotency_key_key", "transactions", type_="unique")
    op.create_index(
        "uq_transactions_idempotency_key_unscoped",
        "transactions",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NULL"),
        sqlite_where=sa.text("owner_id IS NULL"),
    )
    op.create_index(
        "uq_transactions_owner_idempotency_key",
        "transactions",
        ["owner_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NOT NULL"),
        sqlite_where=sa.text("owner_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_transactions_owner_idempotency_key", table_name="transactions")
    op.drop_index("uq_transactions_idempotency_key_unscoped", table_name="transactions")
    op.create_unique_constraint("transactions_idempotency_key_key", "transactions", ["idempotency_key"])
    op.drop_index("ix_transactions_owner_id", table_name="transactions")
    op.drop_column("transactions", "owner_id")

    op.drop_index("uq_idempotency_owner_key", table_name="idempotency_records")
    op.drop_index("uq_idempotency_key_unscoped", table_name="idempotency_records")
    op.create_unique_constraint("idempotency_records_idempotency_key_key", "idempotency_records", ["idempotency_key"])
    op.drop_index("ix_idempotency_records_owner_id", table_name="idempotency_records")
    op.drop_column("idempotency_records", "owner_id")
