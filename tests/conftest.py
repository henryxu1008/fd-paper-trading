"""Shared test fixtures and helpers.

General API tests use SQLite. Only tests requesting the paper venue need
the disposable PostgreSQL service and per-test clone fixtures.
"""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from fd_paper_trading.api.app import create_app
from fd_paper_trading.marketdata import SimulatedMarketDataProvider
from fd_paper_trading.persistence.base import init_db

TEST_DB_URL = "sqlite+aiosqlite://"
pytest_plugins = ("exchange_postgres",)


@pytest.fixture
def app_database_url():
    """Concurrent test modules can override this to use an isolated SQLite file."""
    return TEST_DB_URL


@pytest_asyncio.fixture
async def app(app_database_url):
    # Explicit simulated provider so tests never hit the network.
    application = create_app(
        database_url=app_database_url,
        market_data_provider=SimulatedMarketDataProvider(),
    )
    await init_db(application.state.db)
    yield application
    await application.state.db.engine.dispose()


@pytest_asyncio.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(scope="session", autouse=True)
def _isolate_exchange_accounts():
    """A developer's optional subscriptions and credentials must not reach the test scheduler."""
    import os

    with pytest.MonkeyPatch.context() as env:
        for key in list(os.environ):
            if (key in ("FD_EXCHANGE_VAULT", "FD_EXCHANGE_WORKSPACE_ID", "FD_EXCHANGE_PEAK_SECONDS",
                        "FD_EXCHANGE_TARGET", "FD_EXCHANGE_HOST_ID", "FD_EXCHANGE_RELEASE", "FD_EXCHANGE_PLAN_DIGEST")
                    or key.startswith(("FD_SANDBOX_", "FD_VENUE_", "FD_TRIAL_", "FD_TRON_NILE_"))):
                env.delenv(key)
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_legacy_market_data_env():
    """全程清掉已删除的旧变量（change1 6.4）。

    为什么 session 级：这些变量是**进程环境**，任何一条用例把它带进来，后面的
    用例都会被启动守卫拒掉——本轮实测本机 `.env` 里就有 `MARKET_DATA_PROVIDER=polygon`，
    于是 MCP 那批用例全 ERROR，而错误信息看起来像代码坏了。

    清掉而不是断言：测试关心的是"没有旧变量时行为正确"，"有旧变量时启动失败"
    由 `tests/marketdata/test_source_selection.py` 的专门用例覆盖。
    """
    import os

    names = ("MARKET_DATA_PROVIDER", "ASTOCK_SOURCE", "ASTOCK_CALENDAR_REFS")
    saved = {n: os.environ.pop(n, None) for n in names}
    yield
    for n, v in saved.items():
        if v is not None:
            os.environ[n] = v


@pytest.fixture
def register(client):
    async def _register(email="user@example.com", password="password123"):
        return await client.post(
            "/api/v1/auth/register", json={"email": email, "password": password}
        )

    return _register


@pytest.fixture
def login(client):
    async def _login(email="user@example.com", password="password123"):
        return await client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )

    return _login


@pytest.fixture
def auth_headers(register, login):
    async def _headers(email="user@example.com", password="password123"):
        await register(email, password)
        r = await login(email, password)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    return _headers


@pytest.fixture
def create_account(client):
    async def _create(headers, name="default", starting_balance=None):
        payload: dict = {"name": name}
        if starting_balance is not None:
            payload["starting_balance"] = str(starting_balance)
        return await client.post("/api/v1/accounts", json=payload, headers=headers)

    return _create


@pytest.fixture
def place_order(client):
    async def _place(
        headers,
        account_id,
        symbol="AAPL",
        side="BUY",
        order_type="MARKET",
        quantity="10",
        limit_price=None,
        client_order_id=None,
    ):
        payload: dict = {
            "account_id": str(account_id),
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "quantity": str(quantity),
        }
        if limit_price is not None:
            payload["limit_price"] = str(limit_price)
        if client_order_id is not None:
            payload["client_order_id"] = client_order_id
        return await client.post("/api/v1/orders", json=payload, headers=headers)

    return _place


# ===== Chat e2e test fixtures =====


@pytest.fixture
def litellm_mock():
    """Mock LiteLLM for deterministic chat testing."""

    class MockResponseChoice:
        def __init__(self, message):
            self.message = message

    class MockToolCallFunction:
        def __init__(self, name, arguments):
            self.name = name
            self.arguments = arguments

    class MockToolCall:
        def __init__(self, name, arguments):
            self.function = MockToolCallFunction(name, json.dumps(arguments))

    class MockCompletionResponse:
        def __init__(self, choices, tool_calls_response=None):
            if tool_calls_response:
                # Return a response that triggers tool calls
                message = type("obj", (object,), {"tool_calls": [tool_calls_response]})()
                self.choices = [MockResponseChoice(message)]
            else:
                content = tool_calls_response["return_content"] if isinstance(tool_calls_response, dict) else tool_calls_response
                message = type("obj", (object,), {"tool_calls": None, "content": content})()
                self.choices = [MockResponseChoice(message)]

        @classmethod
        def from_tool_call(cls, tool_name, tool_args, return_value, return_content=None):
            """Factory to create a mock response with tool call."""
            return cls(
                choices=None,
                tool_calls_response=cls._make_tool_call(tool_name, tool_args, return_value, return_content),
            )

        @staticmethod
        def _make_tool_call(tool_name, tool_args, return_value, return_content=None):
            class ToolCallWithResult:
                id = "call_abc123"
                function = type("obj", (object,), {"name": tool_name, "arguments": json.dumps(tool_args)})()
            return ToolCallWithResult()

    mock = MagicMock()
    mock.acompletion = AsyncMock(side_effect=lambda **kwargs: MockCompletionResponse(**kwargs) if kwargs.get("choices") is not None else MockCompletionResponse(choices=None, tool_calls_response=None))

    return mock


@pytest.fixture
def sample_accounts_list_fixture():
    """Sample response for list_accounts tool."""
    return {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "name": "default",
        "cash_balance": "100000.0000",
    }


@pytest.fixture
def sample_account_detail_fixture():
    """Sample response for get_account tool."""
    return {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "name": "default",
        "cash_balance": "100000.0000",
        "equity": "100000.0000",
        "open_positions": 0,
        "open_orders": 0,
    }


@pytest.fixture
def sample_place_order_result_fixture():
    """Sample response for place_order tool."""
    return {
        "id": "order-uuid-123",
        "symbol": "AAPL",
        "side": "BUY",
        "order_type": "MARKET",
        "quantity": "10",
        "status": "FILLED",
        "filled_quantity": "10",
    }


@pytest.fixture
def sample_orders_list_fixture():
    """Sample response for list_orders tool."""
    return [
        {
            "id": "order-uuid-123",
            "symbol": "AAPL",
            "side": "BUY",
            "order_type": "MARKET",
            "quantity": "10",
            "status": "FILLED",
            "filled_quantity": "10",
        }
    ]


@pytest.fixture
def sample_cancel_order_result_fixture():
    """Sample response for cancel_order tool."""
    return {
        "id": "order-uuid-123",
        "status": "CANCELLED",
    }


@pytest.fixture
def error_response_fixture():
    """Sample error response for failed tool execution."""
    return {"error": "Insufficient funds to place order"}


# ===== fd-quant compute plane (backtest-engine-v2, design D2) =====


def _compute_python(repo):
    """Use the compute checkout's interpreter on either Windows or POSIX."""
    import os
    import sys

    path = repo / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return path if path.exists() else sys.executable


def _warm_compute_plane(url: str, proc) -> None:
    """Port-open != ready: uvicorn binds its socket before the heavy compute
    imports finish, so on a loaded CI runner the first MCP ``initialize`` can
    exceed the client's 15s timeout (observed ReadTimeout flakes). Poll a real
    ``initialize`` until the server answers, then the session's first real call
    is a warmed, cheap round-trip."""
    import time

    import httpx

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"compute plane exited early with status {proc.returncode}")
        try:
            r = httpx.post(
                url,
                json={
                    "jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "fd-paper-trading-test", "version": "1"}},
                },
                timeout=10.0,
                trust_env=False,
            )
            if r.status_code == 200 and r.headers.get("mcp-session-id"):
                return
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"compute plane {url} did not answer initialize within 90s")


@pytest.fixture(scope="session")
def fd_quant_checkout():
    """The server and the byte-level risk check must use the same checkout."""
    import os
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    candidate = Path(os.environ.get("FD_QUANT_REPO", repo.parent / "fd-quant")).resolve()
    if not (candidate / "fd_quant" / "compute" / "server.py").is_file():
        pytest.fail(
            f"fd-quant compute plane not found at {candidate} — the backtest path "
            f"requires it (set FD_QUANT_REPO to the checkout)"
        )
    return candidate


@pytest.fixture(scope="session", autouse=True)
def compute_plane_server(fd_quant_checkout):
    """Start one real compute server per test session for the cross-repo contract."""
    import os
    import socket
    import subprocess

    candidate = fd_quant_checkout
    python = _compute_python(candidate)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    proc = subprocess.Popen(
        [str(python), "-m", "fd_quant.compute.server", "--http", str(port)],
        cwd=str(candidate), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        _warm_compute_plane(url, proc)
        with pytest.MonkeyPatch.context() as env:
            env.setenv("FD_QUANT_COMPUTE_ENDPOINT", url)
            if "FD_QUANT_COMPUTE_TIMEOUT" not in os.environ:
                env.setenv("FD_QUANT_COMPUTE_TIMEOUT", "60")
            yield url
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
