"""Record manual identity review separately from any payment capability."""
from alembic import op

revision = "venue_identity_review"
down_revision = "venue_102_channels"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_identity_reviews (
            user_id UUID PRIMARY KEY REFERENCES users(id),
            status VARCHAR(20) NOT NULL,
            revision BIGINT NOT NULL,
            submitted_at BIGINT NOT NULL,
            review_id BIGINT REFERENCES exchange_audit(id),
            sealed_material BYTEA,
            material_expires_at BIGINT,
            CONSTRAINT ck_identity_review_status
                CHECK (status IN ('pending','approved','rejected','needs_documents') AND revision > 0),
            CONSTRAINT ck_identity_review_decision CHECK ((status = 'pending') = (review_id IS NULL)),
            CONSTRAINT ck_identity_material_pair CHECK (
                (sealed_material IS NULL) = (material_expires_at IS NULL)
                AND (sealed_material IS NULL OR status = 'pending')
            )
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_identity_review_queue
        ON exchange_identity_reviews (status, submitted_at, user_id)
    """)


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM exchange_identity_reviews)").scalar_one():
        raise RuntimeError("Manual identity reviews require a compatible release")
    # Retain the empty additive table for subsequent upgrades.
