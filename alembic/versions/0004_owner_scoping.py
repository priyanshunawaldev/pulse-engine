"""Add nullable indexed owner_id for Clerk tenant scoping

Revision ID: 0004_owner_scoping
Revises: 0003_reversal_outbox_invariants
Create Date: 2026-12-24 01:45:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_owner_scoping"
down_revision: str | None = "0003_reversal_outbox_invariants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("owner_id", sa.String(length=128), nullable=True))
    op.create_index("ix_accounts_owner_id", "accounts", ["owner_id"])

    op.add_column("webhook_subscriptions", sa.Column("owner_id", sa.String(length=128), nullable=True))
    op.create_index("ix_webhook_subscriptions_owner_id", "webhook_subscriptions", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_webhook_subscriptions_owner_id", table_name="webhook_subscriptions")
    op.drop_column("webhook_subscriptions", "owner_id")

    op.drop_index("ix_accounts_owner_id", table_name="accounts")
    op.drop_column("accounts", "owner_id")
