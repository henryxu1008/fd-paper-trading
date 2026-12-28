"""Schema vocabulary shared with release checks without importing database drivers."""

BASE = "venue_51"
HEAD = "venue_751_feed"
ROLLBACK_TARGETS = (BASE, "venue_58_history", "venue_64_notifications", "venue_651_operations", "venue_70_spaces")
REVISIONS = (BASE, "venue_54", "venue_55", "venue_55_risk_quant", "venue_552_archive",
             "venue_553_replacements", "venue_57_diagnostics", "venue_58_history", "venue_64_notifications",
             "venue_651_operations", "venue_70_spaces", HEAD)
