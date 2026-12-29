"""Manual, deployment-scoped acceptance. No field in this report grants a permission."""
import asyncio
import json
import os
import re
from pathlib import Path
from uuid import UUID
from time import time

from . import recovery_proof, site_capacity, site_review, site_rollout
from .site_review import TTL, VERSION

MAX_BYTES = 128 * 1024


def valid_identity(target: str, release: str) -> bool:
    return (isinstance(target, str) and isinstance(release, str)
            and bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", target))
            and bool(re.fullmatch(r"[0-9a-f]{40}", release)))


def identity():
    target = os.getenv("FD_EXCHANGE_TARGET")
    release = os.getenv("FD_EXCHANGE_RELEASE")
    try:
        workspace = UUID(os.getenv("FD_EXCHANGE_WORKSPACE_ID", ""))
    except ValueError:
        return None
    if valid_identity(target, release) and workspace.int:
        return dict(target=target, release=release, workspace_id=str(workspace))
    return None


# Only these counters and disposition codes may leave the evidence reader.
CHECKS = {
    "soak": ("observed", ()),
    "peak": ("passed", ("concurrency", "required_concurrency", "requests", "errors", "duration_ms",
                        "required_rps", "p95_ms", "limit_ms")),
    "failover": ("taken_over", ("nodes", "duplicates", "duration_ms", "limit_ms",
                                 "inflight_rejected", "fresh_effects", "unexpected_writes")),
    "restore": ("reconciled", ("rto_ms", "rto_limit_ms", "gap_seconds", "gap_limit_seconds",
                                "missing_entries", "recovered_entries", "unresolved")),
    "rollback": ("rolled_back", ("duration_ms", "limit_ms", "errors")),
    "orders": ("verified", ("unverified",)),
    "funds": ("reconciled", ("differences",)),
    "shutdown": ("stopped", ("duration_ms", "limit_ms", "unexpected_writes")),
    "device": ("verified", ("reconnects", "repeat_taps", "duplicates", "unverified", "notification_tests",
                            "delivered", "suppressed", "missed", "background_cycles", "talkback_runs",
                            "weak_network_runs", "checked_orders", "failures")),
}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous evidence")
    return result


def read(path=None):
    path = Path(os.getenv("FD_VENUE_EVIDENCE_FILE", "") if path is None else path)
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
        return (all(m[field] for field in ("reconnects", "repeat_taps", "background_cycles",
                                             "talkback_runs", "weak_network_runs", "checked_orders",
                                             "delivered", "suppressed"))
                and m["notification_tests"] == m["delivered"] + m["suppressed"]
                and not any(m[field] for field in ("duplicates", "unverified", "missed", "failures")))
    if key == "failover":
        return (m["nodes"] >= 2 and m["duplicates"] == m["unexpected_writes"] == 0
                and m["inflight_rejected"] >= 1 and m["fresh_effects"] == 1)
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
    if key == "device":
        if (item.get("platform") != platform or any(
                not isinstance(item.get(field), str) or not item[field].strip()
                for field in ("model", "android", "webview"))):
            return dict(id=key, status="invalid")
    if key in site_review.MANUAL:
        run = site_review.manual_run(item, now)
        if not run:
            return dict(id=key, status="invalid")
        started_at, at = run.started_at, run.finished_at
    else:
        if key == "soak":
            result = site_review.soak(item, site)
        elif key == "peak":
            result = site_capacity.check_peak(item, site)
        else:
            result = recovery_proof.check_proof(item, site, key)
        if not result:
            return dict(id=key, status="invalid")
        verified, observed, at = result
        if now - at >= TTL:
            return dict(id=key, status="expired")
        started_at = (item["observation"]["started_at"] if key == "soak"
                      else observed.pop("started_at"))
        valid = valid and verified
        if key == "restore" and "missing_entries" not in observed:
            # The probe cannot infer a missing-record count from a net row delta.
            measures.pop("missing_entries")
            measures.pop("recovered_entries")
        # Keep the observed numbers even on a discrepancy with the operator's form.
        measures.update(observed)
    passed = item.get("passed") is True and disposition == expected and valid
    return dict(id=key, status="passed" if passed else "failed", measured_at=at, recorded_at=item["at"],
                disposition=disposition, measures=measures, started_at=started_at)


def matches_site(evidence, source):
    expected = identity()
    return (isinstance(evidence, dict) and evidence.get("version") == VERSION
            and evidence.get("scope") == "target" and evidence.get("source") == source
            and expected and all(evidence.get(k) == v for k, v in expected.items())
            and source in ("public", "local_synthetic") and isinstance(evidence.get("checks"), dict))


def blank(site):
    return (not site["incidents"] and site["review"]["disposition"] == "hold"
            and set(site["checks"]) == set(CHECKS)
            and all(row["passed"] is False and not row["at"] and not row["reference"]
                    and not row.get("started_at") and not row.get("finished_at") and row.get("observation") is None
                    for row in [*site["checks"].values(), site["emulator"]]))


def matrix(data, source, now=None):
    evidence = data.get("acceptance")
    scope = "matched" if matches_site(evidence, source) else "missing" if evidence is None else "mismatch"
    site = evidence if scope == "matched" else {}
    records = site.get("checks", {})
    now = int(time()) if now is None else now
    checks = [_check(key, records.get(key), now, site) for key in CHECKS]
    emulator = _check("device", site.get("emulator"), now, site, platform="emulator")
    review = site_review.review(site, checks, now)
    rollout = site_rollout.progress(data.get("rollout", []), site, review, now)
    return dict(version=VERSION, scope=scope, checks=checks, emulator=emulator, rollout=rollout, **review)


async def current(source, now):
    """Offload bounded private file I/O for both the runtime and connection pages."""
    return await asyncio.to_thread(lambda: matrix(read(), source, now))
