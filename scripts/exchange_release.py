"""Offline acceptance of the pinned synthetic load and recovery workload."""

from pathlib import Path
from statistics import median
import tomllib
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

from exchange_resilience import ADJACENT, ADJACENT_SCHEMA, BASELINE, HISTORICAL, HISTORICAL_SCHEMA, REVIEW_BASE, VENUE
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


class Peak(Record):
    concurrency: PositiveInt
    requests: PositiveInt
    errors: NonNegativeInt
    ledger_effects: PositiveInt
    p50_ms: PositiveInt
    p95_ms: PositiveInt
    p99_ms: PositiveInt


class Failover(Record):
    nodes: PositiveInt
    duration_ms: PositiveInt
    duplicates: NonNegativeInt
    previous_http: PositiveInt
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
    seed_ms: PositiveInt
    upgrade_ms: PositiveInt
    rollback_ms: PositiveInt
    reupgrade_ms: PositiveInt
    ledger_checks: PositiveInt
    entries: PositiveInt
    disposition: Literal["verified"]


class Drill(Record):
    version: Literal["6.0"]
    scope: Literal["offline"]
    source: str
    release: str
    at: PositiveInt
    peak: Peak
    failover: Failover
    restore: Restore
    rollback: Rollback
    adjacent: Adjacent
    review_base: Adjacent
    historical: Adjacent

    def verify(self, release, now):
        require(release not in (BASELINE, ADJACENT, REVIEW_BASE, HISTORICAL), "candidate_matches_previous_release")
        require(self.release == release and self.source == VENUE, "release_or_source_mismatch")
        require(0 <= now - self.at < MAX_AGE, "drill_time_invalid")
        peak, failover, restore = self.peak, self.failover, self.restore
        require((peak.concurrency, peak.requests, peak.errors, peak.ledger_effects) == (48, 96, 0, 12)
                and peak.p50_ms <= peak.p95_ms <= peak.p99_ms, "peak_ledger")
        require((failover.nodes, failover.duplicates, failover.previous_http) == (2, 0, 503), "writer_failover")
        # The drill deliberately leaves four wallet grants, twelve ledger
        # effects and one unresolved external order after the checkpoint.
        require(restore.missing_entries == peak.ledger_effects + 4
                and restore.retained_entries == 3 + restore.missing_entries
                and (restore.missing_orders, restore.unassigned_orders, restore.held_accounts,
                     restore.pending_orders) == (1, 0, 1, 3)
                and restore.activation_ms <= restore.rto_ms, "restored_ledger")
        require(self.rollback.previous == BASELINE and self.rollback.duration_ms <= self.rollback.total_ms,
                "historical_rollback")
        for name, result, pin, schema in (
            ("adjacent", self.adjacent, ADJACENT, ADJACENT_SCHEMA),
            ("review_base", self.review_base, REVIEW_BASE, ADJACENT_SCHEMA),
            ("historical", self.historical, HISTORICAL, HISTORICAL_SCHEMA),
        ):
            require((result.previous, result.previous_schema, result.current_schema) == (pin, schema, HEAD)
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
    values = dict(order_p95=drill.peak.p95_ms, lease_failover=drill.failover.duration_ms,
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
