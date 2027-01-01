"""Schema vocabulary shared with release checks without importing database drivers."""

BASE = "venue_51"
HEAD = "venue_real_usdt_funding"
ROLLBACK_TARGETS = (BASE, "venue_58_history", "venue_64_notifications", "venue_651_operations",
                    "venue_70_spaces", "venue_751_feed", "venue_83_appeals", "venue_833_integrity",
                    "venue_84_mobile", "venue_87_customer", "venue_89_feedback", "venue_90_privacy", "venue_92_manual",
                    "venue_93_public", "venue_94_quotes", "venue_102_channels", "venue_identity_review")
REVISIONS = (BASE, "venue_54", "venue_55", "venue_55_risk_quant", "venue_552_archive",
             "venue_553_replacements", "venue_57_diagnostics", "venue_58_history", "venue_64_notifications",
             "venue_651_operations", "venue_70_spaces", "venue_751_feed", "venue_83_appeals",
             "venue_833_integrity", "venue_84_mobile", "venue_87_customer", "venue_89_feedback", "venue_90_privacy",
             "venue_92_manual", "venue_93_public", "venue_94_quotes", "venue_102_channels", "venue_identity_review",
             "venue_nile_funding", "venue_nile_withdrawals", "venue_timed_option_terms", HEAD)
