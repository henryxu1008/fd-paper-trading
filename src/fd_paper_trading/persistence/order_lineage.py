"""Shared additive order migration for the general and local database lifecycles."""
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

INDEX = "ix_orders_replaces_order_id"


def install(operations):
    # Fresh local stores already have both objects from Base.metadata. The
    # general DB can also be upgraded offline with Alembic's --sql option.
    context = operations.get_context()
    inspector = None if context.as_sql else sa.inspect(operations.get_bind())
    if inspector is None or not any(c["name"] == "replaces_order_id" for c in inspector.get_columns("orders")):
        # Historical amendments did not retain a link. Never guess from terms.
        operations.add_column("orders", sa.Column("replaces_order_id", sa.Uuid(), nullable=True))
    indexes = inspector.get_indexes("orders") if inspector is not None else []
    existing = next((i for i in indexes if i["name"] == INDEX), None)
    if existing is None:
        operations.create_index(INDEX, "orders", ["replaces_order_id"], unique=True)
    elif not existing["unique"] or existing["column_names"] != ["replaces_order_id"]:
        raise RuntimeError("Unexpected order replacement index")


def install_unversioned(connection):
    """Classic local-paper stores predate both version tables."""
    install(Operations(MigrationContext.configure(connection)))
