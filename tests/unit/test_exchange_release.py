"""No Docker or market connection. The complete workload runs in the CI recovery job."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SHA = "d" * 40
NOW = 1_797_840_082


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import exchange_resilience
    # Unit runs may be shallow. The real CLI validates the archived app after fetching pins.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("FD_EXCHANGE_BATCH", raising=False)
    monkeypatch.setattr(exchange_resilience, "_previous_schema", lambda _: exchange_resilience.ADJACENT_SCHEMA)
    spec = importlib.util.spec_from_file_location("load_probe", SCRIPTS / "check-exchange-load.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "checkout_revision", lambda: SHA)
    monkeypatch.setattr(mod, "time", lambda: NOW)
    return mod


@pytest.fixture
def drill(gate):
    from exchange_release import BASELINE, HEAD, quick_revisions, roundtrips

    return dict(
        version="6.0", scope="offline", source="local_synthetic", at=NOW - 10, release=SHA,
        rollback=dict(previous=BASELINE, duration_ms=2000, total_ms=2300, disposition="rolled_back"),
        **{name: dict(previous=pin, previous_schema=schema, current_schema=HEAD, seed_ms=5000,
                      source_revisions=[pin, SHA, pin, SHA],
                      quick_revisions=quick_revisions(schema),
                      upgrade_ms=3700, rollback_ms=3700, reupgrade_ms=3700, ledger_checks=4,
                      entries=5, disposition="verified") for name, (pin, schema) in roundtrips().items()},
        peak=dict(requests=48, replays=36, concurrency=48, errors=0, ledger_effects=12, p50_ms=530, p95_ms=700, p99_ms=920),
        failover=dict(nodes=2, duration_ms=128, duplicates=0, previous_http=503, process_restart_ms=2500,
                      inflight_http=503, fresh_order_ms=23, first_write_ms=182, fresh_effects=1,
                      replay=dict(concurrency=48, requests=48, errors=0, replays=48,
                                  p50_ms=320, p95_ms=450, p99_ms=500), disposition="taken_over"),
        restore=dict(rto_ms=1800, gap_seconds=9, activation_ms=880, missing_entries=17, retained_entries=20,
                     missing_orders=1, unassigned_orders=0, held_accounts=1, pending_orders=3,
                     disposition="held_for_review"),
    )


@pytest.fixture
def trials():
    return [[dict(symbols=n, concurrent=32, direct=dict(requests=256, snapshots=256, p95_ms=64),
                  coalesced=dict(requests=256, snapshots=8 * n, p95_ms=n * 3))
             for n in (1, 4)] for _ in range(3)]


def test_median_absorbs_one_pause_and_fails_consistent_slowdown(gate, drill, trials):
    trials[0][0]["coalesced"]["p95_ms"] = 350
    evidence = gate.Drill.model_validate(drill)
    result = gate.evaluate(evidence, trials, SHA, NOW)
    assert result["metrics"]["single_coalesced_p95"]["measured_ms"] == 3
    assert len(result["metrics"]) == 9 and not result["failures"]
    trials[1][0]["coalesced"]["p95_ms"] = 100
    assert set(gate.evaluate(evidence, trials, SHA, NOW)["failures"]) == {
        "single_coalesced_fraction", "single_coalesced_p95",
    }


@pytest.mark.parametrize(("field", "value"), [
    ("scope", "target"), ("version", "5.5"), ("release", "f" * 40), ("source", "public"),
    ("at", NOW + 1), ("at", NOW - 3600),
    ("historical.entries", 4), ("historical.previous", SHA), ("historical.previous_schema", "unknown"),
    ("review_base.entries", 4), ("review_base.previous", SHA), ("review_base.ledger_checks", 3),
    ("pre_workspace.entries", 4), ("pre_workspace.previous", SHA), ("pre_workspace.previous_schema", "venue_70_spaces"),
    ("pre_matching.entries", 4), ("pre_matching.previous", SHA), ("pre_matching.previous_schema", "venue_70_spaces"),
    ("pre_replicas.entries", 4), ("pre_replicas.previous", SHA), ("pre_replicas.previous_schema", "venue_70_spaces"),
    ("pre_feed.entries", 4), ("pre_feed.previous", SHA), ("pre_feed.previous_schema", "venue_751_feed"),
    ("adjacent.quick_revisions", [0, 1, 0, 1]), ("adjacent.quick_revisions", [1, 2, 2, 2]),
    ("adjacent.source_revisions", [SHA] * 4), ("pre_mobile.quick_revisions", [1, 2, 3, 3]),
    ("pre_feedback.previous", SHA), ("pre_feedback.previous_schema", "venue_89_feedback"),
    ("pre_trial.previous", SHA), ("pre_trial.previous_schema", "venue_87_customer"),
    ("pre_qualification.previous", SHA), ("pre_qualification.quick_revisions", [0, 1, 0, 1]),
    ("pre_mobile.previous", SHA), ("pre_mobile.previous_schema", "venue_84_mobile"),
    ("adjacent.entries", 4), ("adjacent.ledger_checks", 2), ("adjacent.previous_schema", "unknown"),
    ("adjacent.previous", SHA), ("adjacent.current_schema", "unknown"), ("rollback.previous", None),
    ("rollback.disposition", "schema_only"), ("peak.errors", False), ("peak.p95_ms", "700"),
    ("peak.p95_ms", float("nan")), ("peak.p50_ms", 720), ("peak.requests", 96), ("peak.ledger_effects", 13),
    ("failover.inflight_http", 200), ("failover.fresh_effects", 2), ("failover.first_write_ms", 90),
    ("peak.replays", 48), ("peak.concurrency", 1),
    ("failover.duplicates", 1), ("failover.previous_http", 200), ("restore.missing_entries", 0),
    ("restore.unassigned_orders", 1), ("restore.held_accounts", 0), ("restore.retained_entries", 18),
])
def test_refuse_mismatched_ledger_scope_clock_or_release(gate, drill, field, value, tmp_path, monkeypatch):
    target, _, key = field.rpartition(".")
    (drill[target] if target else drill)[key] = value
    path = tmp_path / "drill.json"
    path.write_text(json.dumps(drill), encoding="utf-8")
    monkeypatch.setattr(gate, "measure", lambda _: pytest.fail("rejected evidence must not start a load test"))
    result = gate.release_report(path)
    assert result["passed"] is False and result["failures"] and "drill" not in result


def test_missing_duplicated_or_private_evidence_fails_without_copying_content(gate, drill, tmp_path):
    path = tmp_path / "drill.json"
    assert gate.release_report(path)["failures"] == ["drill_unavailable"]
    path.write_text('{"at": 0, ' + json.dumps(drill)[1:], encoding="utf-8")
    assert gate.release_report(path)["failures"] == ["duplicate_evidence_fields"]
    del drill["adjacent"]
    drill["debug"] = "never publish this"
    path.write_text(json.dumps(drill), encoding="utf-8")
    result = gate.release_report(path)
    assert not result["passed"] and drill["debug"] not in json.dumps(result)


def test_partial_workload_and_missing_budget_cannot_pass(gate, drill, trials, tmp_path, monkeypatch):
    import exchange_release

    evidence = gate.Drill.model_validate(drill)
    with pytest.raises(gate.GateError, match="incomplete_samples"):
        gate.evaluate(evidence, trials[:1], SHA, NOW)
    trials[1][1]["coalesced"]["snapshots"] = 8
    with pytest.raises(gate.GateError, match="snapshot_counts"):
        gate.evaluate(evidence, trials, SHA, NOW)
    trials[1][1]["coalesced"]["snapshots"] = 32
    budget = tmp_path / "budget.toml"
    budget.write_text(exchange_release.BUDGETS.read_text(encoding="utf-8").replace("order_p95", "unused"),
                      encoding="utf-8")
    monkeypatch.setattr(exchange_release, "BUDGETS", budget)
    with pytest.raises(gate.GateError, match="budget_keys"):
        gate.evaluate(evidence, trials, SHA, NOW)


def test_cli_checks_checkout_and_writes_new_report_even_when_over_budget(gate, drill, trials, tmp_path, monkeypatch):
    async def local_samples(n):
        assert n == 3
        return trials

    monkeypatch.setattr(gate, "measure", local_samples)
    source, target = tmp_path / "drill.json", tmp_path / "release.json"
    monkeypatch.setattr(sys, "argv", ["probe", "--drill", str(source), "--report", str(target)])
    drill["peak"].update(p95_ms=6000, p99_ms=6600)
    source.write_text(json.dumps(drill), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        gate.main()
    assert exc.value.code == 1
    result = json.loads(target.read_text(encoding="utf-8"))
    assert not result["passed"] and result["failures"] == ["order_p95"]
    assert result["scope"] == "offline" and result["release"] == SHA
    with pytest.raises(FileExistsError):
        gate.main()

    revisions = iter([SHA, "b" * 40])
    monkeypatch.setattr(gate, "checkout_revision", lambda: next(revisions))
    assert gate.release_report(source)["failures"] == ["checkout_changed"]


async def test_price_match_alone_cannot_hide_a_corrupted_book(gate, monkeypatch):
    async def probe(state, symbols, cached):
        return {}, [dict(asks=[{"price": "10"}], bids=[{"price": "9" if cached else "8"}])]

    monkeypatch.setattr(gate, "probe", probe)
    with pytest.raises(gate.GateError, match="snapshot_mismatch"):
        await gate.measure(1)


async def test_inconsistent_hit_count_is_rejected(gate, monkeypatch):
    class Miscount(gate.ExchangeFeed):
        def stats(self):
            result = super().stats()
            result["market"]["hits"] -= 1
            return result

    monkeypatch.setattr(gate, "ExchangeFeed", Miscount)
    monkeypatch.setattr(gate, "ROUNDS", 1)
    monkeypatch.setattr(gate, "FANOUT", 2)
    with pytest.raises(gate.GateError, match="cache_hits"):
        await gate.measure(1)


def test_old_release_processes_never_inherit_trial_mail(gate, monkeypatch):
    from exchange_resilience import drill_env

    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    monkeypatch.setenv("FD_TRIAL_PUBLIC_SIGNUP", "1")
    monkeypatch.setenv("FD_TRIAL_SMTP_HOST", "offline.invalid")
    monkeypatch.setenv("SMTP_PASSWORD", "disabled")
    env = drill_env()
    assert env["FD_TRIAL_ENABLED"] == "0"
    assert env.get("FD_TRIAL_PUBLIC_SIGNUP", "0") == "0"
    assert not any("SMTP" in name for name in env)


def test_same_schema_cannot_substitute_another_binary(gate, drill):
    from exchange_resilience import release_pins
    from fd_paper_trading.paper_exchange.venue_revisions import HEAD

    assert tuple(pin[:7] for pin in release_pins()) == (
        "940205e", "e1de390", "4805ffd", "467b0f3", "2262ff0", "1a8dada", "effd0cd", "8154060", "c16d0d9",
        "275778f", "787a090", "40d478b", "3e1e401", "10a474d",
    )
    assert drill["adjacent"]["previous_schema"] == "venue_94_quotes"
    assert drill["pre_feedback"]["previous_schema"] == "venue_87_customer"
    assert drill["pre_trial"]["previous_schema"] == drill["pre_qualification"]["previous_schema"] == "venue_84_mobile"
    assert drill["adjacent"]["current_schema"] == HEAD
    assert drill["adjacent"]["quick_revisions"] == drill["pre_qualification"]["quick_revisions"] == [1, 2, 3, 3]
    assert drill["pre_mobile"]["previous_schema"] == "venue_833_integrity"
    assert drill["pre_integrity"]["previous_schema"] == "venue_83_appeals"
    assert drill["pre_appeals"]["previous_schema"] == "venue_751_feed"
    assert drill["pre_feed"]["previous_schema"] == drill["review_base"]["previous_schema"] == "venue_70_spaces"
    drill["pre_feed"] = drill["review_base"]
    with pytest.raises(gate.GateError, match="pre_feed_ledger"):
        gate.Drill.model_validate(drill).verify(SHA, NOW)


@pytest.mark.parametrize("pin", [
    "BASELINE", "ADJACENT", "PRE_FEEDBACK", "PRE_TRIAL", "PRE_QUALIFICATION", "PRE_MOBILE", "PRE_INTEGRITY", "PRE_APPEALS", "PRE_WORKSPACE",
    "PRE_MATCHING", "PRE_REPLICAS", "PRE_FEED", "REVIEW_BASE", "HISTORICAL",
])
def test_release_must_differ_from_all_old_releases(gate, drill, pin):
    import exchange_resilience

    drill["release"] = getattr(exchange_resilience, pin)
    with pytest.raises(gate.GateError, match="candidate_matches_previous_release"):
        gate.Drill.model_validate(drill).verify(drill["release"], NOW)


@pytest.fixture
def candidate(gate, tmp_path, monkeypatch):
    from fd_paper_trading.paper_exchange import migrate
    import exchange_resilience

    root = tmp_path / "source"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args], cwd=root, text=True).strip()

    git("init", "-q")
    app = root / "src/fd_paper_trading/paper_exchange/migrate.py"
    app.parent.mkdir(parents=True)
    app.write_bytes(b"original = 1\n")
    (root / "scripts").mkdir()
    (root / "scripts/exchange-budgets.toml").write_bytes(b"budget = 1\n")
    (root / "uv.lock").write_bytes(b"version = 1\n")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=offline@example.invalid", "commit", "-qm", "Candidate")
    monkeypatch.setattr(exchange_resilience, "ROOT", root)
    monkeypatch.setattr(migrate, "__file__", str(app))
    monkeypatch.setattr(gate, "checkout_revision", exchange_resilience.checkout_revision)
    return root, app, git


def test_candidate_cleanliness_is_scoped_and_portable(gate, candidate, monkeypatch):
    import exchange_resilience

    root, app, git = candidate
    (root / "fd-quant").mkdir()
    (root / "fd-quant/external.py").write_bytes(b"unrelated\n")
    (root / "notes.md").write_bytes(b"unrelated\n")
    app.write_bytes(b"original = 1\r\n")
    assert gate.checkout_revision() == git("rev-parse", "HEAD")
    monkeypatch.setattr(exchange_resilience, "ADJACENT", gate.checkout_revision())
    with pytest.raises(gate.CheckoutError, match="candidate_matches_previous_release"):
        gate.checkout_revision()


@pytest.fixture
def recovery(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("recovery_probe", SCRIPTS / "verify-paper-recovery.py")
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    return recovery


def test_drill_preserves_empty_git_environment_entries(recovery):
    # Rebuilding os.environ can silently delete empty values from the OS
    # even when Python's mapping still shows them on Windows.
    with patch("os.putenv") as put, patch("os.unsetenv") as unset:
        assert recovery._fixture_account(uuid4()).can_write
    put.assert_not_called()
    unset.assert_not_called()


def test_formal_drill_checks_sources_before_starting_docker(candidate, monkeypatch, recovery):
    _, app, _ = candidate
    app.write_bytes(b"changed = True\n")
    monkeypatch.setattr(recovery, "pin_local_docker", lambda: pytest.fail("dirty checkout started a drill"))
    with pytest.raises(RuntimeError, match="uncommitted_release_inputs"):
        recovery.drill(app.parent, previous_release=True, adjacent_release=True)


@pytest.mark.parametrize("path", [
    "scripts/exchange-budgets.toml", "scripts/exchange_batch.py", "scripts/exchange_qualification.py",
    "scripts/capacity_ladder.py", "uv.lock", "src/fd_paper_trading/new_module.py",
])
def test_release_refuses_uncommitted_changes_before_and_after_load(
    gate, drill, trials, candidate, path, monkeypatch,
):
    root, _, git = candidate
    drill["release"] = gate.checkout_revision()
    for result in drill.values():
        if isinstance(result, dict) and "source_revisions" in result:
            result["source_revisions"][1::2] = [drill["release"]] * 2
    source = root / "test.json"
    source.write_text(json.dumps(drill), encoding="utf-8")

    async def edit_during_measurement(_):
        (root / path).write_bytes(b"changed = 2\n")
        return trials

    monkeypatch.setattr(gate, "measure", edit_during_measurement)
    result = gate.release_report(source)
    assert result["failures"] == ["uncommitted_release_inputs"] and not result["passed"]
    git("add", path)
    monkeypatch.setattr(gate, "measure", lambda _: pytest.fail("dirty checkout ran load test"))
    assert gate.release_report(source)["failures"] == ["uncommitted_release_inputs"]


@pytest.mark.parametrize(("field", "value"), [
    ("concurrency", 1), ("replays", 47), ("errors", 1), ("requests", 49),
])
def test_replacement_must_instrument_its_own_replay_window(gate, drill, field, value):
    drill["failover"]["replay"][field] = value
    with pytest.raises(gate.GateError, match="peak_ledger"):
        gate.Drill.model_validate(drill).verify(SHA, NOW)


def test_budget_includes_fresh_order_and_separate_replay_latency(gate, drill, trials):
    drill["failover"].update(first_write_ms=6100)
    drill["failover"]["replay"].update(p95_ms=6001, p99_ms=6160)
    result = gate.evaluate(gate.Drill.model_validate(drill), trials, SHA, NOW)
    assert set(result["failures"]) == {"order_p95", "lease_failover"}


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_predecessor_from_event_runs_even_on_same_schema(gate, drill, tmp_path, monkeypatch, event):
    from exchange_release import HEAD
    import exchange_resilience as probes

    path = tmp_path / "event.json"
    prev = "f" * 40
    path.write_text(json.dumps({"before": prev} if event == "push" else {"pull_request": {"base": {"sha": prev}}}))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
    # A shallow checkout must determine all fetch pins before attempting
    # to read a predecessor source tree it does not have yet.
    monkeypatch.setattr(probes, "_previous_schema", lambda _: pytest.fail("read before fetch"))
    assert probes.release_pins()[1:6] == (prev, probes.PRE_FEEDBACK, probes.PRE_TRIAL, probes.PRE_QUALIFICATION, probes.PRE_MOBILE)
    monkeypatch.setattr(probes, "_previous_schema", lambda _: HEAD)
    assert probes.roundtrips()["adjacent"] == (prev, HEAD)
    with pytest.raises(gate.GateError, match="adjacent_ledger"):
        gate.Drill.model_validate(drill).verify(SHA, NOW)
    drill["adjacent"].update(previous=prev, previous_schema=HEAD)
    with pytest.raises(gate.GateError, match="adjacent_ledger"):
        gate.Drill.model_validate(drill).verify(SHA, NOW)
    drill["adjacent"]["source_revisions"] = [prev, SHA, prev, SHA]
    gate.Drill.model_validate(drill).verify(SHA, NOW)
    path.write_text(json.dumps({"before": "main", "pull_request": {"base": {"sha": "main"}}}))
    with pytest.raises(probes.CheckoutError):
        probes.release_pins()


def test_archived_application_reports_actual_commit_and_rejects_mixed_trees(gate, candidate, tmp_path):
    import exchange_resilience as release

    _, _, git = candidate
    head = git("rev-parse", "HEAD")
    source = tmp_path / "extracted"
    with pytest.raises(gate.CheckoutError, match="checkout_changed"):
        release.unpack_candidate(source, SHA)
    release.unpack_candidate(source, head)
    assert release.archived_revision(source) == head
    with pytest.raises(gate.CheckoutError, match="not_empty"):
        release.unpack_candidate(source, head)
    (source / "src/fd_paper_trading/extra.py").write_bytes(b"new=True")
    with pytest.raises(gate.CheckoutError, match="changed_release_source"):
        release.archived_revision(source)
    (source / "src/fd_paper_trading/extra.py").unlink()
    (source / "src/fd_paper_trading/paper_exchange/migrate.py").write_bytes(b"modified=True")
    with pytest.raises(gate.CheckoutError, match="changed_release_source"):
        release.archived_revision(source)


def test_every_pinned_release_is_required_and_adjacent_must_be_distinct(gate, drill, monkeypatch):
    import exchange_resilience as release
    from pydantic import ValidationError

    for key in release.roundtrips():
        with pytest.raises(ValidationError):
            gate.Drill.model_validate({k: v for k, v in drill.items() if k != key})
    monkeypatch.setattr(release, "ADJACENT", release.PRE_MOBILE)
    with pytest.raises(release.CheckoutError, match="duplicate_previous_release"):
        release.release_pins()


def test_batch_must_match_before_the_first_load_sample(gate, drill, tmp_path, monkeypatch, trials):
    source = tmp_path / "drill.json"
    batch = "local-" + "a" * 32
    monkeypatch.setenv("FD_EXCHANGE_BATCH", batch)
    monkeypatch.setattr(gate, "measure", lambda _: pytest.fail("attempt mixed before measuring"))
    for old in (None, "ci-123-1", "local-" + "b" * 32):
        source.write_text(json.dumps(dict(drill, batch=old)), encoding="utf-8")
        assert gate.release_report(source)["failures"] == ["drill_batch_mismatch"]

    async def samples(n):
        return trials

    source.write_text(json.dumps(dict(drill, batch=batch)), encoding="utf-8")
    monkeypatch.setattr(gate, "measure", samples)
    assert gate.release_report(source)["drill"]["batch"] == batch
