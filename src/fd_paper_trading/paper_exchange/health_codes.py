"""Fixed, non-identifying health codes shared by monitoring and field evidence."""

LAG = 60
REASONS = ("database", "scheduler", "worker", "queue", "reconciliation", "recovery")
ALERTS = (*REASONS, "check_failed", "counter_reset", "clock", "identity_missing", "identity_mismatch")
