"""Identify a bootstrapped V5.1 store without taking ownership of business tables."""
revision = "venue_51"
down_revision = None


def upgrade():
    pass


def downgrade():
    raise RuntimeError("The compatibility baseline cannot be removed")
