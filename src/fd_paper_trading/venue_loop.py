"""Use Uvicorn's optional uvloop on supported systems, stdlib proactor on Windows."""
import asyncio
import gc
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


__all__ = ["HTTP_IDLE_SECONDS", "run", "run_server"]
