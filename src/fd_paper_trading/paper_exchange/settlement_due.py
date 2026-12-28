"""Conservative synthetic-only no-op test shared by replay and the scheduler."""

from .events import synthetic_event

CHECKPOINT_SECONDS = 60
_PASSIVE_FIELDS = frozenset({
    "time_in_force", "original_quantity", "post_only", "queued_at_sequence", "queue", "queue_ahead",
})


def needs_tick(trade, now):
    """Only eliminate a provable no-op. No prices, plan or cursor survive this read."""
    if (trade.product != "spot" or trade.status != "PENDING" or trade.limit_price is None
            or trade.side not in ("BUY", "SELL") or not 0 <= now - trade.checked_at < CHECKPOINT_SECONDS):
        return True
    plan = trade.plan
    if (not isinstance(plan, dict) or not _PASSIVE_FIELDS.issuperset(plan)
            or plan.get("time_in_force") not in (None, "GTC")):
        return True
    # The same synthetic search used under the wallet lock covers *every*
    # open tick since checked_at, even a brief crossing between two sweeps.
    try:
        return synthetic_event(trade, now) is not None
    except Exception:
        # Let the existing per-wallet failure boundary handle damaged orders.
        return True
