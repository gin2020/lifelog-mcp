"""Allow Telegram auth flows to enter password_required (17 characters)."""

from alembic import op
import sqlalchemy as sa

revision = "6a4f86cb91d2"
down_revision = "5b91e4c87a20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("telegram_auth_flows", "status", existing_type=sa.String(16), type_=sa.String(32))


def downgrade() -> None:
    # PostgreSQL rejects narrowing while a longer status is still in use.
    op.alter_column("telegram_auth_flows", "status", existing_type=sa.String(32), type_=sa.String(16))
