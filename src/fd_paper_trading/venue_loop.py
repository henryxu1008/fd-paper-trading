"""Use Uvicorn's optional uvloop on supported systems, stdlib proactor on Windows."""
import asyncio
import gc
import os
import sys

try:
    from uvloop import run
except ImportError:
    run = asyncio.run

HTTP_IDLE_SECONDS = 45


def run_server(coro):
    """Tune only dedicated venue processes, never an embedded application.

    Many concurrent ASGI/SQLAlchemy requests create short-lived cycles.
    Keep collection enabled, but avoid promoting a wave of still-live
    requests into the long-lived graph of sockets and compiled statements.
    """
    previous = gc.get_threshold()
    tune = (sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
            and previous == (700, 10, 10) and gc.isenabled())
    if tune:
        gc.collect()
        gc.set_threshold(16384, *previous[1:])
    try:
        return run(coro)
    finally:
        if tune:
            gc.set_threshold(*previous)


def run_accounting_worker(coro):
    """For a dedicated process only. Give interactive work CPU precedence.

    Never change a parent, existing PostgreSQL process or configured nice
    value. A restricted container can refuse this hint without preventing
    the consumer from making progress.
    """
    if sys.platform == "linux":
        try:
            if os.getpriority(os.PRIO_PROCESS, 0) == 0:
                os.setpriority(os.PRIO_PROCESS, 0, 5)
        except OSError:
            pass
    return run_server(coro)


__all__ = ["HTTP_IDLE_SECONDS", "run", "run_server", "run_accounting_worker"]
