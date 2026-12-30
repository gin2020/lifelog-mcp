"""Add taxi income and expense categories to the PostgreSQL enum."""

from alembic import op

revision = "ff103ad72bc8"
down_revision = "6a4f86cb91d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for label in ("TAXI_INCOME", "TAXI_COMMISSION", "TAXI_TAX", "TAXI_FUEL"):
        op.execute(f"ALTER TYPE financecategory ADD VALUE IF NOT EXISTS '{label}'")


def downgrade() -> None:
    # Preserve existing items. PostgreSQL cannot drop individual enum labels.
    pass
