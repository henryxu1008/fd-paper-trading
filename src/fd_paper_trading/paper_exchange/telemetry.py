"""Instance-local OpenTelemetry spans and Prometheus metrics for the simulator."""

import asyncio
from collections import Counter as Counts, deque
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic, perf_counter

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import StatusCode, format_span_id, format_trace_id
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from starlette.responses import JSONResponse

from ..errors import APIError


ORDER_PHASES = ("order.admission", "order.auth", "order.wallet", "order.prepare", "order.risk", "order.match", "order.commit")
FOLLOWUP_PHASES = tuple(f"{operation}.{step}" for operation in ("cancel", "portfolio")
                        for step in ("admission", "auth", "execute"))
# Optional in-process observation owned by the offline load driver. Never
# derive the sink or metric labels from client headers, bodies or identifiers.
_phase_sink = ContextVar("order_phase_sink", default=None)


@contextmanager
def observe_order_phases(sink):
    token = _phase_sink.set(sink)
    try:
        yield
    finally:
        _phase_sink.reset(token)


class RecentSpans(SpanExporter):
    """Keep a small allowlist of fields. No request bodies, exception text or user labels."""

    def __init__(self):
        self.rows = deque(maxlen=192)
        self.truncated = False

    def export(self, spans):
        for span in spans:
            if len(self.rows) == self.rows.maxlen:
                self.truncated = True
            self.rows.appendleft({
                "trace": format_trace_id(span.context.trace_id),
                "id": format_span_id(span.context.span_id),
                "parent": format_span_id(span.parent.span_id) if span.parent else None,
                "operation": span.name,
                "at": span.start_time // 10**9,
                "duration_ms": round((span.end_time - span.start_time) / 10**6, 2),
                "result": span.attributes.get("result", "ok"),
            })
        return SpanExportResult.SUCCESS

    def quality(self):
        """Use one copy of the local span buffer for both statistics and evidence."""
        retained = list(self.rows)
        # TraceRequests assigns route templates only after matching a request.
        # Drop child operations, jobs, unmatched paths and the dashboard's own
        # polling. Do not mix external worker pulses with local HTTP durations.
        items = []
        for row in retained:
            _, matched, path = row["operation"].partition(" /")
            if matched and row["parent"] is None and path.partition("/")[0] != "admin":
                items.append(row)
        counts = Counts(row["result"] for row in items)
        times = [row["at"] for row in items]
        durations = sorted(row["duration_ms"] for row in items)
        size = len(items)
        return dict(retained=len(retained), capacity=self.rows.maxlen, truncated=self.truncated,
                    sampled=size, ok=counts["ok"], rejected=counts["rejected"],
                    cancelled=counts["cancelled"], errors=counts["error"],
                    p95_ms=durations[(95 * size - 1) // 100] if size else None,
                    oldest=min(times, default=None), newest=max(times, default=None), items=items)


class Telemetry:
    def __init__(self):
        from .observer import ServiceMetrics

        self.registry = CollectorRegistry()
        self.services = ServiceMetrics(self.registry)
        self.recent = RecentSpans()
        # Do not install a global provider, exporter or propagator. A workstation
        # may have two venues and other ASGI applications in the same process.
        self.provider = TracerProvider(resource=Resource({"service.name": "paper-exchange"}),
                                       sampler=ALWAYS_ON, shutdown_on_exit=False)
        self.provider.add_span_processor(SimpleSpanProcessor(self.recent))
        self.tracer = self.provider.get_tracer("paper-exchange")
        self.durations = Histogram("paper_operation_seconds", "Elapsed seconds by operation and outcome",
                                   ("operation", "result"), registry=self.registry)
        phases = Histogram("paper_order_phase_seconds", "Time spent in each order stage, including rejected attempts",
                           ("phase",), registry=self.registry)
        self._phases = {name: phases.labels(name) for name in ORDER_PHASES + FOLLOWUP_PHASES}
        self.conflicts = Counter("paper_queue_conflicts", "Aborted reconciliation transactions",
                                 ("stage",), registry=self.registry)
        self.skips = Counter("paper_job_skips", "Missed or overlapping cycles", ("job",), registry=self.registry)
        self.faults = Counter("paper_job_failures", "Worker and wallet failures", ("job",), registry=self.registry)
        self.healthy = Gauge("paper_job_last_success_seconds", "Last clean cycle in Unix seconds",
                             ("job",), registry=self.registry)
        self.log_age = Gauge("paper_queue_log_oldest_seconds", "Age of oldest retained queue log",
                             registry=self.registry)
        self.logs_pruned = Counter("paper_queue_logs_pruned", "Committed expired queue log deletions",
                                   registry=self.registry)
        self.alarm = Gauge("paper_alert_active", "One when an operational alert is active", ("reason",),
                           registry=self.registry)
        self.cache = Gauge("paper_cache_accesses", "Per-instance feed cache accesses since start",
                           ("scope", "outcome"), registry=self.registry)
        self.compute = Gauge("paper_compute_jobs", "Work admitted, including disconnected clients",
                             ("queue",), registry=self.registry)

    @contextmanager
    def phase(self, name):
        metric = self._phases[name]
        start = perf_counter()
        try:
            yield
        finally:
            elapsed = perf_counter() - start
            metric.observe(elapsed)
            if (sink := _phase_sink.get()) is not None:
                sink(name, elapsed)

    @contextmanager
    def operation(self, name, *, context=None):
        """The caller chooses a constant name or the registered route template."""
        start = monotonic()
        with self.tracer.start_as_current_span(
            name, context=context, record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                yield span
            except APIError as exc:
                span.set_attribute("result", "rejected" if exc.status_code < 500 else "error")
                raise
            except asyncio.CancelledError:
                span.set_attribute("result", "cancelled")
                raise
            except Exception:
                span.set_attribute("result", "error")
                raise
            finally:
                result = span.attributes.get("result", "ok")
                if result == "error":
                    span.set_status(StatusCode.ERROR)
                self.durations.labels(span.name, result).observe(monotonic() - start)

    def export(self, report):
        if "services" in report:
            self.services.record(report["services"])
        for scope, cache in report["cache"].items():
            for outcome in ("hits", "misses"):
                self.cache.labels(scope, outcome).set(cache[outcome])
        for name, value in report["compute"].items():
            self.compute.labels(name).set(value["busy"])
        feeds = ["feed_" + name for name in report.get("feeds", {})]
        for name in (*report["jobs"], "lease", "feed", *feeds):
            self.alarm.labels(name).set(int(name in report["alerts"]))
        return generate_latest(self.registry)


class TraceRequests:
    """ASGI middleware limited to the loopback exchange. Never use arbitrary request paths as labels."""

    def __init__(self, app, telemetry):
        self.app, self.telemetry = app, telemetry

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        window = getattr(scope["app"].state, "order_window", None)
        if window is not None and scope["path"] == "/api/v1/exchange/orders" and scope["method"] == "POST":
            with window.request() as receipt:
                if receipt is not None:
                    scope["order_sample"] = receipt
                return await self._http(scope, receive, send)
        return await self._http(scope, receive, send)

    async def _http(self, scope, receive, send):
        runtime = scope["app"].state.exchange_runtime
        if runtime.retired or (runtime.scheduler and not runtime.leader):
            # Reject new exchange operations until the scheduler reconnects.
            unavailable = JSONResponse({"error": {"code": "unavailable", "message": "Scheduler unavailable"}},
                                       status_code=503, headers={"Cache-Control": "no-store"})
            return await unavailable(scope, receive, send)

        if not scope["path"].startswith("/api/v1/exchange/"):
            return await self.app(scope, receive, send)
        with self.telemetry.operation("http.unmatched") as span:
            async def respond(message):
                if message["type"] == "http.response.start":
                    code = message["status"]
                    if code >= 400:
                        span.set_attribute("result", "error" if code >= 500 else "rejected")
                    trace = format_trace_id(span.get_span_context().trace_id)
                    message["headers"] = [*message.get("headers", []), (b"x-trace-id", trace.encode("ascii"))]
                await send(message)
                if message["type"] == "http.response.start" and "order_sample" in scope:
                    scope["order_sample"]["sent"] = 200 <= message["status"] < 300

            try:
                await self.app(scope, receive, respond)
            finally:
                route = scope.get("route")
                template = getattr(route, "path", "").removeprefix("/api/v1")
                if template.startswith("/exchange/"):
                    verb = scope["method"] if scope["method"] in route.methods else "OTHER"
                    span.update_name(verb + " " + template.removeprefix("/exchange"))
