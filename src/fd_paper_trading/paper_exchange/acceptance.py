"""Manual, deployment-scoped acceptance. No field in this report grants a permission."""
import json
import os
import re
from pathlib import Path
from time import time

from . import site_review
from .site_review import TTL, VERSION

MAX_BYTES = 128 * 1024


def valid_identity(target: str, release: str) -> bool:
    return (isinstance(target, str) and isinstance(release, str)
            and bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", target))
            and bool(re.fullmatch(r"[0-9a-f]{40}", release)))


# Only these counters and disposition codes may leave the evidence reader.
CHECKS = {
    "soak": ("observed", ()),
    "peak": ("passed", ("concurrency", "required_concurrency", "requests", "errors", "duration_ms",
                        "required_rps", "p95_ms", "limit_ms")),
    "failover": ("taken_over", ("nodes", "duplicates", "duration_ms", "limit_ms")),
    "restore": ("reconciled", ("rto_ms", "rto_limit_ms", "gap_seconds", "gap_limit_seconds",
                                "missing_entries", "recovered_entries", "unresolved")),
    "rollback": ("rolled_back", ("duration_ms", "limit_ms", "errors")),
    "orders": ("verified", ("unverified",)),
    "funds": ("reconciled", ("differences",)),
    "shutdown": ("stopped", ("duration_ms", "limit_ms", "unexpected_writes")),
    "device": ("verified", ("reconnects", "repeat_taps", "duplicates", "unverified", "notification_tests")),
}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous evidence")
    return result


def read():
    path = Path(os.getenv("FD_VENUE_EVIDENCE_FILE", ""))
    try:
        if not path.is_absolute() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return {}
        with path.open("rb") as stream:
            content = stream.read(MAX_BYTES + 1)
        if len(content) <= MAX_BYTES:
            data = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique)
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _dated(item, now):
    return (isinstance(item, dict) and type(item.get("at")) is int
            and isinstance(item.get("reference"), str) and bool(item["reference"].strip())
            and 0 <= now - item["at"] < TTL)


def legacy(data, now):
    return {k: True for k in ("backup", "device") if _dated(data.get(k), now) and data[k].get("passed") is True}


def _within_budget(key, m):
    if "limit_ms" in m and not 0 < m.get("p95_ms", m.get("duration_ms")) <= m["limit_ms"]:
        return False
    if key == "peak":
        if not m["duration_ms"]:
            return False
        m["measured_rps"] = (m["requests"] - min(m["errors"], m["requests"])) * 1000 // m["duration_ms"]
        return (2 <= m["required_concurrency"] <= m["concurrency"] <= m["requests"] and m["errors"] == 0
                and m["duration_ms"] >= m["p95_ms"] and 0 < m["required_rps"] <= m["measured_rps"])
    if key == "device":
        return (m["reconnects"] > 0 and m["repeat_taps"] > 0 and m["notification_tests"] > 0
                and m["duplicates"] == m["unverified"] == 0)
    if key == "failover":
        return m["nodes"] >= 2 and m["duplicates"] == 0
    if key == "restore":
        return (0 < m["rto_ms"] <= m["rto_limit_ms"]
                and m["missing_entries"] == m["recovered_entries"]
                and m["gap_seconds"] <= m["gap_limit_seconds"] and m["unresolved"] == 0)
    return all(m.get(k, 0) == 0 for k in ("errors", "unverified", "differences", "unexpected_writes"))


def _check(key, item, now, site, *, platform="physical"):
    if item is None:
        return dict(id=key, status="missing")
    if not _dated(item, now):
        stale = isinstance(item, dict) and type(item.get("at")) is int and now - item["at"] >= TTL
        return dict(id=key, status="expired" if stale else "invalid")
    expected, fields = CHECKS[key]
    if any(type(item.get(k)) is not int or not 0 <= item[k] <= 10**12 for k in fields):
        return dict(id=key, status="invalid")
    measures = {k: item[k] for k in fields}
    disposition = expected if item.get("disposition") == expected else "pending"
    valid = _within_budget(key, measures)
    if key == "device" and item.get("platform") != platform:
        return dict(id=key, status="invalid")
    if key == "soak":
        result = site_review.soak(item, site)
        if not result:
            return dict(id=key, status="invalid")
        valid, measures, at = result
        if now - at >= TTL:
            return dict(id=key, status="expired")
    passed = item.get("passed") is True and disposition == expected and valid
    return dict(id=key, status="passed" if passed else "failed", measured_at=item["at"],
                disposition=disposition, measures=measures)


def matrix(data, source, now=None):
    target = os.getenv("FD_EXCHANGE_TARGET", "")
    release = os.getenv("FD_EXCHANGE_RELEASE", "")
    evidence = data.get("acceptance")
    scope = "missing"
    if evidence is not None:
        scope = "mismatch"
        if (isinstance(evidence, dict) and evidence.get("version") == VERSION
                and evidence.get("scope") == "target" and evidence.get("source") == source
                and valid_identity(target, release) and target == evidence.get("target")
                and release == evidence.get("release") and source in ("public", "local_synthetic")
                and isinstance(evidence.get("checks"), dict)):
            scope = "matched"
    site = evidence if scope == "matched" else {}
    records = site.get("checks", {})
    now = int(time()) if now is None else now
    checks = [_check(key, records.get(key), now, site) for key in CHECKS]
    emulator = _check("device", site.get("emulator"), now, site, platform="emulator")
    review = site_review.review(site, checks, now)
    return dict(version=VERSION, scope=scope, checks=checks, emulator=emulator, **review)
