"""Retain cancel-and-replace lineage for account-scoped idempotency."""
from alembic import op

from fd_paper_trading.persistence.order_lineage import INDEX, install

revision = "e7845639a21f"
down_revision = "d9e0f1a2b3c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    install(op)


def downgrade() -> None:
    op.drop_index(INDEX, table_name="orders")
    with op.batch_alter_table("orders") as table:
        table.drop_column("replaces_order_id")
