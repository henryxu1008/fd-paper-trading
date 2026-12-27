"""Group defaults shared by strategy metadata and persistence."""

# Fallback limits when a user has no group or a key is missing from config.
DEFAULT_GROUP_CONFIG = {
    "max_active_strategies": 3,
    "max_backtest_days": 730,
    "max_orders_per_day": 20,
    "allow_custom_code": False,
    "allowed_symbols": None,
    # Weight-track runs trade a universe. 20 names keeps one full rotation inside
    # the default daily order cap, so the cap constrains per-day churn rather than
    # making a legal rebalance impossible on its own.
    "max_universe_size": 20,
    # Per-symbol notional cap on a long position, at the current ask. None =
    # unlimited (no behavior change unless a group sets it). SELLs are not capped.
    "max_position_value": None,
    # Cap on the number of non-terminal (resting) orders an account may hold.
    # None = unlimited. Immediate-fill market orders don't accumulate, so this
    # bounds the resting book (the runaway case), not every order.
    "max_open_orders": None,
    # Distinct symbols one user may stream over /ws, counted across *all* of that
    # user's connections. Each subscribed symbol costs one provider read per tick
    # (the production providers read the store), so this is a load multiplier, not
    # a UI preference: measured 2026-11-14, one client holding 1000 symbols issued
    # 1000 quotes per tick and overran the 1s interval, slowing every other user's
    # stream. 50 is "more than a human clicks"; 0 disables the cap (same convention
    # as order_rate_per_second).
    "max_subscriptions": 50,
}
