"""Install a WAL-backed job queue plus bounded service health records."""
import sqlalchemy as sa
from alembic import op

from fd_paper_trading.paper_exchange.work_store import queries

revision = "venue_54"
down_revision = "venue_51"


async def install(connection):
    queue = await queries(connection)
    await queue.install()


async def remove(connection):
    queue = await queries(connection)
    await queue.uninstall()


def upgrade():
    op.run_async(install)
    op.create_table(
        "pulse",
        sa.Column("service", sa.String(12), primary_key=True),
        sa.Column("lease", sa.Uuid(), nullable=False),
        sa.Column("seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("healthy", sa.Boolean(), nullable=False),
        sa.Column("external", sa.Boolean(), nullable=False),
        sa.Column("processed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("failed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("trace", sa.String(32)),
        sa.Column("span", sa.String(16)),
        sa.Column("parent", sa.String(16)),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("trace_ok", sa.Boolean()),
        sa.CheckConstraint("service IN ('api','worker')"),
        schema="exchange_work",
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM exchange_work.fd_pgqueuer)")):
        raise RuntimeError("Drain the accounting queue before rollback")
    op.drop_table("pulse", schema="exchange_work")
    op.run_async(remove)
