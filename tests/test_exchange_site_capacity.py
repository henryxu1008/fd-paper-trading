"""The target window measures local submissions; replay and any incomplete observations fail closed."""
from hashlib import sha256
from types import SimpleNamespace

import pytest

from fd_paper_trading.paper_exchange import acceptance, site_capacity
from test_exchange_governance import administrator, delegate, read
from test_paper_exchange import BASE, order, submit, venue

DEPLOYMENT = dict(source="local_synthetic", target="local", release="a" * 40,
                  workspace_id="02f6d449-46f2-485c-a758-644e321102b3")


@pytest.fixture
def sample(monkeypatch):
    clock = SimpleNamespace(elapsed=0, offset=0)
    monkeypatch.setattr(site_capacity, "time", SimpleNamespace(
        time=lambda: 1800000000 + clock.elapsed + clock.offset, monotonic=lambda: clock.elapsed))
    return site_capacity.Window(30, site_capacity.binding(DEPLOYMENT)), clock


def test_measurement_is_opt_in_and_requires_a_bound_deployment(monkeypatch):
    configure = site_capacity.Window.configured
    monkeypatch.delenv("FD_EXCHANGE_PEAK_SECONDS", raising=False)
    assert configure("local_synthetic", None) is None
    for duration in ("0", "29", "3601", "1.5", "x"):
        monkeypatch.setenv("FD_EXCHANGE_PEAK_SECONDS", duration)
        with pytest.raises(ValueError):
            configure("local_synthetic", DEPLOYMENT)
    monkeypatch.setenv("FD_EXCHANGE_PEAK_SECONDS", "30")
    with pytest.raises(ValueError):
        configure("local_synthetic", None)
    assert configure("local_synthetic", DEPLOYMENT).status()["state"] == "waiting"
    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", "typo")
    with pytest.raises(ValueError, match="plan digest"):
        configure("local_synthetic", DEPLOYMENT)


def test_server_overlap_bucket_rank_idle_time_and_long_tail(sample):
    window, clock = sample
    assert window.observation() is None
    with window.request() as first:
        with window.request() as second:
            assert window.status()["inflight"] == 2
            second.update(sent=True, replayed=False)
            clock.elapsed = 0.02
        first.update(sent=True, replayed=False)
        clock.elapsed = 0.125
    for _ in range(28):
        with window.request() as receipt:
            receipt.update(sent=True, replayed=False)
            clock.elapsed += 0.01
    assert window.status()["state"] == "measuring" and window.observation() is None
    clock.elapsed = 30
    proof = window.observation()
    item = dict(observation=proof, at=proof["at"], requests=30, concurrency=2, p95_ms=20,
                required_concurrency=2, errors=0, duration_ms=30000, required_rps=1, limit_ms=25,
                reference="fixture", disposition="passed", passed=True)
    assert window.status()["p95_ms"] == 20 and sum(proof["counts"]) == 30
    assert proof["arrivals_by_third"] == [30, 0, 0]
    result = acceptance._check("peak", item, item["at"], DEPLOYMENT)
    assert result["status"] == "passed" and result["measures"]["measured_rps"] == 1
    for changes in (dict(seconds=1), dict(duration_ms=1000), dict(deployment="elsewhere"),
                    dict(replays=1), dict(clock_gap=True), dict(errors=1), dict(counts=[30]),
                    dict(bounds_ms=[1]), dict(concurrency=True), dict(concurrency=3)):
        bad = dict(item, observation=dict(proof, **changes))
        assert acceptance._check("peak", bad, item["at"], DEPLOYMENT)["status"] != "passed"
    with window.request() as late:
        assert late is None
    assert window.observation() == proof


def test_arrivals_are_counted_at_admission_across_boundaries_and_the_final_drain(sample):
    window, clock = sample
    for instant in (0, 9.99, 10, 20, 29.99):
        clock.elapsed = instant
        with window.request() as receipt:
            clock.elapsed += .02
            receipt.update(sent=True, replayed=False)
    with window.request() as late:
        assert late is None
    proof = window.observation()
    assert proof["arrivals_by_third"] == [2, 1, 2] and proof["duration_ms"] > 30000
    assert site_capacity.measurement(dict(proof, arrivals_by_third=[2, 1, 1]), DEPLOYMENT, proof["at"]) is None


def test_window_waits_for_responses_and_counts_failures_before_finishing(sample):
    window, clock = sample
    with window.request() as receipt:
        receipt.update(sent=True, replayed=False)
        with pytest.raises(RuntimeError), window.request() as cancelled:
            cancelled.update(sent=True, replayed=False)
            raise RuntimeError
        clock.elapsed = 30
        assert window.status()["state"] == "draining" and window.observation() is None
        clock.elapsed, clock.offset = 31, 12
    result = window.observation()
    assert result["duration_ms"] == 31000 and result["errors"] == 1 and result["clock_gap"]


def test_window_keeps_the_plan_from_process_configuration(sample, monkeypatch):
    _, clock = sample
    monkeypatch.setenv("FD_EXCHANGE_PEAK_SECONDS", "30")
    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", "a" * 64)
    first = site_capacity.binding(DEPLOYMENT)
    window = site_capacity.Window.configured("local_synthetic", DEPLOYMENT)
    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", "b" * 64)
    with window.request() as receipt:
        receipt.update(sent=True, replayed=False)
    clock.elapsed = 30
    assert window.observation()["deployment"] == first != site_capacity.binding(DEPLOYMENT)


async def test_real_http_results_include_replay_rejection_and_no_admin_traffic(venue, sample):
    v = venue
    admin = await administrator(v)
    path = "/admin/capacity.json"
    await read(v, admin, path, 409)
    window, clock = sample
    v.app.state.order_window = window
    payload = order()
    await submit(v, payload)
    assert (await submit(v, payload))["replayed"]
    await submit(v, order(side="invalid"), status=422)
    await read(v, admin, path, 409)
    await read(v, v.auth, path, 403)
    auditor = await delegate(v, admin, "auditor")
    await read(v, v.auth, path, 401)
    info = await read(v, admin, "/admin/overview")
    assert not info["acceptance"]["complete"]
    state = info["order_window"]
    assert state["requests"] == 3 and state["replays"] == state["errors"] == 1
    clock.elapsed = 31
    response = await v.client.get(BASE + path, headers=auditor)
    assert response.status_code == 200 and response.json() == window.observation()
    assert not any(value in response.text for value in (payload["request_id"], DEPLOYMENT["workspace_id"]))
    event, = (await read(v, admin, "/admin/audit?action=capacity_export"))["items"]
    assert event["target"] == "capacity.json" and event["change"] == "SHA-256 " + sha256(response.content).hexdigest()
