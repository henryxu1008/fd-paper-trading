"""The local exchange also serves the shared orders API."""
from alembic import op

from fd_paper_trading.persistence.order_lineage import install

revision = "venue_553_replacements"
down_revision = "venue_552_archive"


def upgrade():
    install(op)


def downgrade():
    # Older local binaries ignore the optional link. Retain it so a rollback
    # and subsequent upgrade cannot forget previously accepted replacements.
    pass
