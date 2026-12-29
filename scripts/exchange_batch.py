"""Batch binding shared by offline probes. Never export deployment configuration."""
import json
import os
import re


def batch_id() -> str | None:
    """Retries must collect all inputs again, including for the same commit."""
    if os.getenv("GITHUB_ACTIONS") == "true":
        run, attempt = os.getenv("GITHUB_RUN_ID", ""), os.getenv("GITHUB_RUN_ATTEMPT", "")
        if re.fullmatch("[1-9][0-9]{0,19}", run) and re.fullmatch("[1-9][0-9]{0,9}", attempt):
            return f"ci-{run}-{attempt}"
        return None
    value = os.getenv("FD_EXCHANGE_BATCH", "")
    return value if re.fullmatch("local-[a-f0-9]{32}", value) else None


def same(a, b):
    # Do not let True stand for 1 or False stand for a zero counter.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)
