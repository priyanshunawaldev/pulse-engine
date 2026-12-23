"""Add reversal uniqueness FK and webhook outbox lease constraints

Revision ID: 0003_reversal_outbox_invariants
Revises: 0002_composite_indexes
Create Date: 2026-12-23 21:35:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_reversal_outbox_invariants"
down_revision: str | None = "0002_composite_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. transactions.reversed_transaction_id: enforces at-most-one reversal per transaction in DB
    op.add_column(
        "transactions",
        sa.Column("reversed_transaction_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_transactions_reversed_transaction_id",
        "transactions",
        "transactions",
        ["reversed_transaction_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_transactions_reversed_transaction_id",
        "transactions",
        ["reversed_transaction_id"],
    )
    op.create_index(
        "ix_transactions_reversed_transaction_id",
        "transactions",
        ["reversed_transaction_id"],
    )

    # 2. webhook_deliveries: status is already VARCHAR(20), so PROCESSING needs no ALTER TYPE.
    # Add lease column, idempotent outbox unique constraint, and Postgres partial index.
    op.add_column(
        "webhook_deliveries",
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_webhook_delivery_sub_tx_event",
        "webhook_deliveries",
        ["subscription_id", "transaction_id", "event_type"],
    )
    op.create_index(
        "ix_webhook_deliveries_outbox_pending",
        "webhook_deliveries",
        ["status", "next_retry_at", "locked_until"],
        postgresql_where=sa.text("status IN ('PENDING', 'FAILED', 'PROCESSING')"),
    )


def downgrade() -> None:
    op.drop_index("ix_webhook_deliveries_outbox_pending", table_name="webhook_deliveries")
    op.drop_constraint("uq_webhook_delivery_sub_tx_event", "webhook_deliveries", type_="unique")
    op.drop_column("webhook_deliveries", "locked_until")

    op.drop_index("ix_transactions_reversed_transaction_id", table_name="transactions")
    op.drop_constraint("uq_transactions_reversed_transaction_id", "transactions", type_="unique")
    op.drop_constraint("fk_transactions_reversed_transaction_id", "transactions", type_="foreignkey")
    op.drop_column("transactions", "reversed_transaction_id")
