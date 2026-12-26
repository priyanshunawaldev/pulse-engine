"""Widen api_keys.key_hash from 64 to 128 chars for versioned HMAC hashes

Revision ID: 0005_api_key_hash_length
Revises: 0004_owner_scoping
Create Date: 2026-12-26 21:25:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_api_key_hash_length"
down_revision: str | None = "0004_owner_scoping"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "api_keys",
        "key_hash",
        existing_type=sa.String(length=64),
        type_=sa.String(length=128),
        existing_nullable=False,
    )


def downgrade() -> None:
    # Keep key_hash widened to 128 chars on downgrade because versioned HMAC-SHA256
    # hashes are 76 characters (`hmac_sha256$<64-hex>`) and narrowing would fail or
    # truncate active credentials.
    pass
