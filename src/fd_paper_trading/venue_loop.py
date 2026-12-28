"""Use Uvicorn's optional uvloop on supported systems, stdlib proactor on Windows."""
import asyncio

try:
    from uvloop import run
except ImportError:
    run = asyncio.run

__all__ = ["run"]
