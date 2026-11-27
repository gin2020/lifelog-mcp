"""add memory embeddings

Revision ID: 4c2d8e1f7a6b
Revises: 1a9c0e7d4f2b
Create Date: 2026-11-27 00:00:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector


revision: str = "4c2d8e1f7a6b"
down_revision: str | Sequence[str] | None = "1a9c0e7d4f2b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create model-versioned vectors, but only when pgvector is available."""
    bind = op.get_bind()
    available = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')")
    ).scalar_one()
    if not available:
        raise RuntimeError(
            "pgvector is unavailable in this PostgreSQL installation. Install the "
            "server pgvector package, make the vector extension available, then rerun Alembic."
        )
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "memory_embeddings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("memory_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("dimensions > 0", name="ck_memory_embeddings_dimensions_positive"),
        sa.ForeignKeyConstraint(["memory_id"], ["memories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("memory_id", "model", name="uq_memory_embeddings_memory_model"),
    )
    op.create_index("ix_memory_embeddings_memory_id", "memory_embeddings", ["memory_id"], unique=False)
    op.create_index("ix_memory_embeddings_user_id", "memory_embeddings", ["user_id"], unique=False)
    op.create_index(
        "ix_memory_embeddings_user_memory",
        "memory_embeddings",
        ["user_id", "memory_id"],
        unique=False,
    )


def downgrade() -> None:
    """Remove embeddings only; keep the reusable pgvector extension installed."""
    op.drop_index("ix_memory_embeddings_user_memory", table_name="memory_embeddings")
    op.drop_index("ix_memory_embeddings_user_id", table_name="memory_embeddings")
    op.drop_index("ix_memory_embeddings_memory_id", table_name="memory_embeddings")
    op.drop_table("memory_embeddings")
