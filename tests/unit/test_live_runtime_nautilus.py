"""Nautilus runtime wiring, verified against the real ``[live]`` package.

Skipped when the optional extra is not installed (the base image and the normal
CI do not install it). Run with ``uv sync --extra live`` to execute.
"""

from __future__ import annotations

import asyncio
import importlib.util
import subprocess
import sys

import pytest

if importlib.util.find_spec("nautilus_trader") is None:
    pytest.skip("Install the optional live extra to test the sandbox node", allow_module_level=True)

from fd_paper_trading.live.data_client import make_data_client  # noqa: E402
from fd_paper_trading.live.runtime import NautilusLiveRuntime  # noqa: E402


class _Provider:
    async def get_bars(self, symbol, timeframe, limit):
        return []


def test_available_with_live_extra():
    assert NautilusLiveRuntime.available() is True


def test_paper_on_real_venue_node_builds_with_sandbox_exec():
    # Building the optional node imports the framework and disposing it stops
    # its event loop. Neither belongs to the pricing-path pytest interpreter.
    subprocess.run([sys.executable, __file__], check=True, timeout=60)


async def _build_sandbox():
    factory, config = make_data_client(_Provider(), ["BTC-USD"], interval_seconds=3600)
    return NautilusLiveRuntime().build_paper_on_real_venue("SANDBOX", factory, config)


if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    node = loop.run_until_complete(_build_sandbox())
    try:
        assert node.is_built() is True
        assert str(node.trader_id) == "FD-PAPER-001"
    finally:
        node.dispose()
        if not loop.is_closed():
            loop.close()
