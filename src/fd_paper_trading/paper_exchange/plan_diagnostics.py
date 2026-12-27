"""Private execution evidence, committed under the plan's existing wallet lock.

Keep the first observation of a continuing wait, not a new row per market tick.
No account value, trigger, cursor or re-execution is derived from this history.
"""

from .models import CopyPlan
from .tape import Frame

PER_LANE = 12


def funded(plan: CopyPlan) -> list[dict]:
    """A shadow changes only the version view, never the funded portfolio."""
    return [e for e in plan.diagnostics or () if e["lane"] == "paper"]


def note(plan: CopyPlan, at: int, status: str, reason: str, *, frame: Frame | None = None,
         bar_end: int | None = None, shadow: bool = False, **facts) -> None:
    lane = "shadow" if shadow else "paper"
    event = dict(at=at, lane=lane, status=status, reason=reason)
    spec = plan.spec or {}
    if spec.get("origin") == "strategy":
        program = spec["shadow"]["program"] if shadow else spec
        event.update(version=program.get("version", 1), release=program.get("release", str(plan.id)))
    if bar_end is not None:
        event["bar_end"] = bar_end
    if frame:
        event.update(sample=frame.at, depth_event_at=frame.quote.ts_event or None, source=frame.source)
    event.update((k, v) for k, v in facts.items() if v is not None)
    history = plan.diagnostics or []
    same = [e for e in history if e["lane"] == lane]
    if same and status in ("waiting", "hold", "blocked") and "sequence" not in event:
        keys = ("status", "reason", "release", "source", "bar_end", "side")
        if all(same[0].get(k) == event.get(k) for k in keys):
            return
    # Retain each lane independently. Frequent shadow observations cannot
    # displace real wallet links, even when timestamps are identical.
    if len(same) >= PER_LANE:
        history = [e for e in history if e is not same[-1]]
    plan.diagnostics = [event, *history]
