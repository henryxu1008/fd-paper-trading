"""Offline acceptance of the pinned synthetic load and recovery workload."""

from pathlib import Path
from statistics import median
import tomllib
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, create_model

from exchange_adjacent import quick_revisions
from exchange_resilience import BASELINE, VENUE, historical, release_pins, roundtrips
from fd_paper_trading.paper_exchange.migrate import HEAD

BUDGETS = Path(__file__).with_name("exchange-budgets.toml")
SAMPLES = 3
CASES = {"single": ("BTCUSDT",), "four": ("BTCUSDT", "ETHUSDT", "LTCUSDT", "SOLUSDT")}
FANOUT = 32
ROUNDS = 8
MAX_AGE = 3600


class GateError(Exception):
    """Only a fixed check name may enter the release report."""


def require(condition, check):
    if not condition:
        raise GateError(check)


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)


class Limit(Record):
    reference_ms: Annotated[float, Field(gt=0)]
    limit_ms: PositiveInt


class Budget(Record):
    reference: Annotated[str, Field(min_length=1)]
    version: Literal["6.0"]
    max_coalesced_fraction: Annotated[float, Field(gt=0, lt=1)]
    metrics: dict[str, Limit]


class Burst(Record):
    concurrency: PositiveInt
    requests: PositiveInt
    errors: NonNegativeInt
    replays: NonNegativeInt
    p50_ms: PositiveInt
    p95_ms: PositiveInt
    p99_ms: PositiveInt


class Peak(Burst):
    ledger_effects: PositiveInt


class Failover(Record):
    nodes: PositiveInt
    duration_ms: PositiveInt
    duplicates: NonNegativeInt
    previous_http: PositiveInt
    inflight_http: PositiveInt
    fresh_order_ms: PositiveInt
    first_write_ms: PositiveInt
    fresh_effects: PositiveInt
    replay: Burst
    disposition: Literal["taken_over"]
    process_restart_ms: PositiveInt


class Restore(Record):
    rto_ms: PositiveInt
    gap_seconds: PositiveInt
    missing_entries: NonNegativeInt
    missing_orders: NonNegativeInt
    unassigned_orders: NonNegativeInt
    held_accounts: NonNegativeInt
    activation_ms: PositiveInt
    retained_entries: PositiveInt
    pending_orders: NonNegativeInt
    disposition: Literal["held_for_review"]


class Rollback(Record):
    duration_ms: PositiveInt
    total_ms: PositiveInt
    previous: str
    disposition: Literal["rolled_back"]


class Adjacent(Record):
    previous: str
    previous_schema: str
    current_schema: str
    source_revisions: list[str]
    quick_revisions: list[NonNegativeInt]
    seed_ms: PositiveInt
    upgrade_ms: PositiveInt
    rollback_ms: PositiveInt
    reupgrade_ms: PositiveInt
    ledger_checks: PositiveInt
    entries: PositiveInt
    disposition: Literal["verified"]


# Keep the original flat report shape. The same manifest used for fetch
# and replay defines the mandatory historical fields, even before git fetch.
_Compatibility = create_model(
    "_Compatibility", __base__=Record, **{name: (Adjacent, ...) for name in historical()}
)


class Drill(_Compatibility):
    version: Literal["6.0"]
    scope: Literal["offline"]
    source: str
    release: str
    batch: str | None = None
    at: PositiveInt
    peak: Peak
    failover: Failover
    restore: Restore
    rollback: Rollback
    adjacent: Adjacent

    def verify(self, release, now):
        require(release not in release_pins(), "candidate_matches_previous_release")
        require(self.release == release and self.source == VENUE, "release_or_source_mismatch")
        require(0 <= now - self.at < MAX_AGE, "drill_time_invalid")
        peak, failover, restore = self.peak, self.failover, self.restore
        for stage, repeats in ((peak, 36), (failover.replay, 48)):
            require((stage.concurrency, stage.requests, stage.errors, stage.replays) == (48, 48, 0, repeats)
                    and stage.p50_ms <= stage.p95_ms <= stage.p99_ms, "peak_ledger")
        require(peak.ledger_effects == 12 and failover.fresh_effects == 1, "fresh_order")
        require((failover.nodes, failover.duplicates, failover.previous_http, failover.inflight_http) == (2, 0, 503, 503)
                and failover.first_write_ms >= max(failover.duration_ms, failover.fresh_order_ms), "writer_failover")
        # Four grants, twelve initial writes and one fresh write after takeover.
        require(restore.missing_entries == peak.ledger_effects + failover.fresh_effects + 4
                and restore.retained_entries == 3 + restore.missing_entries
                and (restore.missing_orders, restore.unassigned_orders, restore.held_accounts,
                     restore.pending_orders) == (1, 0, 1, 3)
                and restore.activation_ms <= restore.rto_ms, "restored_ledger")
        require(self.rollback.previous == BASELINE and self.rollback.duration_ms <= self.rollback.total_ms,
                "historical_rollback")
        for name, (pin, schema) in roundtrips().items():
            result = getattr(self, name)
            require((result.previous, result.previous_schema, result.current_schema) == (pin, schema, HEAD)
                    and result.source_revisions == [pin, release, pin, release]
                    and result.quick_revisions == quick_revisions(schema)
                    and (result.ledger_checks, result.entries) == (4, 5), name + "_ledger")


class Readings(Record):
    requests: PositiveInt
    snapshots: PositiveInt
    p95_ms: Annotated[float, Field(gt=0)]


class Sample(Record):
    symbols: PositiveInt
    concurrent: PositiveInt
    direct: Readings
    coalesced: Readings


def evaluate(drill, trials, release, now):
    """Measure all fixed cases. An omitted budget or incomplete trial cannot pass."""
    drill.verify(release, now)
    budget = Budget.model_validate(tomllib.loads(BUDGETS.read_text(encoding="utf-8")))
    require(len(trials) == SAMPLES and all(len(t) == len(CASES) for t in trials), "incomplete_samples")
    values = dict(order_p95=max(drill.peak.p95_ms, drill.failover.replay.p95_ms),
                  lease_failover=drill.failover.first_write_ms,
                  process_restart=drill.failover.process_restart_ms, restore=drill.restore.rto_ms,
                  historical_round_trip=drill.rollback.total_ms)
    failures, fractions = [], {}
    for i, (name, symbols) in enumerate(CASES.items()):
        samples = [Sample.model_validate(trial[i]) for trial in trials]
        for sample in samples:
            require(sample.symbols == len(symbols) and sample.concurrent == FANOUT
                    and sample.direct.requests == sample.coalesced.requests == FANOUT * ROUNDS
                    and sample.direct.snapshots == FANOUT * ROUNDS
                    and sample.coalesced.snapshots == len(symbols) * ROUNDS, "snapshot_counts")
        values[name + "_direct_p95"] = median(s.direct.p95_ms for s in samples)
        values[name + "_coalesced_p95"] = median(s.coalesced.p95_ms for s in samples)
        fraction = median(s.coalesced.p95_ms / s.direct.p95_ms for s in samples)
        fractions[name] = round(fraction, 5)
        if fraction > budget.max_coalesced_fraction:
            failures.append(name + "_coalesced_fraction")

    require(budget.metrics.keys() == values.keys(), "budget_keys")
    metrics = {}
    for name, value in values.items():
        limit = budget.metrics[name]
        metrics[name] = dict(**limit.model_dump(), measured_ms=value)
        if value > limit.limit_ms:
            failures.append(name)
    return dict(drill=drill.model_dump(), trials=trials, reference=budget.reference,
                coalesced_fraction=fractions, max_coalesced_fraction=budget.max_coalesced_fraction,
                metrics=metrics, failures=failures)
