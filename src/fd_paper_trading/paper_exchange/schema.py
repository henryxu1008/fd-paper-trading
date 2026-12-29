"""Idempotent V1–V5.1 compatibility bootstrap before the venue-only version chain."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .deployment import trial_enabled


async def upgrade(connection: AsyncConnection, source: str) -> None:
    # The V1 tables have no source column. They always used the synthetic tape.
    for sql in (
        "ALTER TABLE exchange_venue ADD COLUMN IF NOT EXISTS trial_mode BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE exchange_audit ADD COLUMN IF NOT EXISTS intent JSONB",
        "ALTER TABLE exchange_venue_controls ADD COLUMN IF NOT EXISTS keys_version VARCHAR(64)",
        "ALTER TABLE exchange_venue_controls ADD COLUMN IF NOT EXISTS keys_checked_at BIGINT",
        "ALTER TABLE exchange_venue_orders ADD COLUMN IF NOT EXISTS routing JSONB",
        "ALTER TABLE exchange_venue_orders ADD COLUMN IF NOT EXISTS review_revision BIGINT",
        "ALTER TABLE exchange_venue_events ADD COLUMN IF NOT EXISTS opening_fill JSONB",
        """INSERT INTO exchange_operations (id, enrollment_open, claims_open, revision)
           VALUES (1, TRUE, TRUE, 1) ON CONFLICT DO NOTHING""",
        """CREATE INDEX IF NOT EXISTS ix_exchange_entries_time ON exchange_entries (occurred_at)""",
        """CREATE INDEX IF NOT EXISTS ix_exchange_entries_owner_time ON exchange_entries (user_id, occurred_at)""",
        "ALTER TABLE exchange_wallets ADD COLUMN IF NOT EXISTS liquidity JSONB",
        "ALTER TABLE exchange_wallets ADD COLUMN IF NOT EXISTS funding NUMERIC(30,8) NOT NULL DEFAULT 0",
        "ALTER TABLE exchange_wallets ADD COLUMN IF NOT EXISTS net_flow NUMERIC(30,8) NOT NULL DEFAULT 0",
        "ALTER TABLE exchange_wallets ADD COLUMN IF NOT EXISTS reset_at BIGINT NOT NULL DEFAULT 0",
        "ALTER TABLE exchange_trades ADD COLUMN IF NOT EXISTS plan JSONB",
        "ALTER TABLE exchange_entries ADD COLUMN IF NOT EXISTS detail JSONB",
        "ALTER TABLE exchange_copy_plans ADD COLUMN IF NOT EXISTS spec JSONB",
        "ALTER TABLE exchange_publications ADD COLUMN IF NOT EXISTS share_performance BOOLEAN NOT NULL DEFAULT FALSE",
        """CREATE INDEX IF NOT EXISTS ix_exchange_public_fills ON exchange_entries
           (occurred_at, (detail->>'publication_id')) WHERE kind IN ('COPY_BUY', 'COPY_SELL')
           AND detail->>'origin' = 'strategy'""",
    ):
        await connection.execute(text(sql))
    await connection.execute(text("""
        INSERT INTO exchange_venue (id, source, trial_mode)
        SELECT 1, CASE WHEN EXISTS (SELECT 1 FROM exchange_wallets)
            THEN 'local_synthetic' ELSE :source END, :trial
        ON CONFLICT DO NOTHING
    """), {"source": source, "trial": trial_enabled()})
    if await connection.scalar(text("SELECT source FROM exchange_venue WHERE id=1")) != source:
        raise ValueError("This venue already uses another quote source. Use a separate paper database.")
    # V1 read these amounts from the trade. Partial executions and top-ups can
    # now mutate that row, so freeze V1 facts before allowing the first write.
    await connection.execute(text("""
        UPDATE exchange_entries AS e
        SET detail = jsonb_build_object(
            'quantity', t.quantity::text,
            'collateral', CASE WHEN t.product <> 'spot' THEN t.collateral::text END
        )
        FROM exchange_trades AS t
        WHERE e.trade_id = t.id AND e.user_id = t.user_id AND e.detail IS NULL
          AND e.kind IN ('HOLD', 'OPEN') AND t.status IN ('PENDING', 'ACTIVE')
    """))
