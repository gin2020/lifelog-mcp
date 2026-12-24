"""Add read-only mail accounts and sender monitors."""

from alembic import op
import sqlalchemy as sa

revision = "5b91e4c87a20"
down_revision = "4c2d8e1f7a6b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mail_accounts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("secret", sa.String()),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_sync", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String(64)),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("next_poll", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "provider", "email"),
    )
    op.create_table(
        "mail_contacts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("account_id", sa.BigInteger(), sa.ForeignKey("mail_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sender", sa.String(254), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("uidvalidity", sa.BigInteger()),
        sa.Column("last_uid", sa.BigInteger()),
        sa.UniqueConstraint("account_id", "sender"),
    )


def downgrade() -> None:
    # Never discard account configuration on rollback.
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM mail_accounts)")).scalar_one():
        raise RuntimeError("Mail accounts exist. Roll back the code and retain the additive schema.")
    op.drop_table("mail_contacts")
    op.drop_table("mail_accounts")
