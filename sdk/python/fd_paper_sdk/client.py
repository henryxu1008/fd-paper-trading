"""The simulator's versioned key-only HTTP surface. No session or admin operations."""

import re
from uuid import UUID

import httpx


class PaperError(Exception):
    """A non-successful HTTP response, without retaining its headers or body."""

    def __init__(self, status_code: int, code: str):
        self.status_code = status_code
        self.code = code
        super().__init__(f"Practice API returned {status_code} ({code})")


def _uuid(value: UUID | str) -> str:
    return str(UUID(str(value)))


class PaperClient:
    """Use as a context manager, or call close() when done. Never retries a command."""

    def __init__(self, key: str, *, port: int = 38981, timeout: float = 10):
        if type(port) is not int or port not in (38981, 39081, 39181):
            raise ValueError("Choose local venue port 38981, 39081 or 39181")
        if not isinstance(key, str) or not re.fullmatch(r"fdp_[A-Za-z0-9_-]{43}", key):
            raise ValueError("Expected a practice developer key")
        self._client = httpx.Client(
            base_url=f"http://127.0.0.1:{port}/api/v1/exchange/developer/",
            headers={"Authorization": "Bearer " + key},
            follow_redirects=False, trust_env=False, timeout=timeout,
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self._client.close()

    def _parse(self, response: httpx.Response) -> dict:
        if not response.is_success:
            try:
                code = response.json()["error"]["code"]
            except (ValueError, TypeError, KeyError):
                code = None
            if not isinstance(code, str) or "fdp_" in code or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                code = "http_error"
            raise PaperError(response.status_code, code)
        return response.json()

    def _get(self, path, **filters):
        params = {k: v for k, v in filters.items() if v is not None}
        if any("fdp_" in str(value) for value in params.values()):
            raise ValueError("Do not include developer keys in query parameters")
        return self._parse(self._client.get(path, params=params))

    def markets(self, symbol: str | None = None, *, timeframe: str = "1m", limit: int = 240) -> dict:
        """Request a snapshot. Use result['time'] as quoted_at when placing a new order."""
        return self._get("markets", symbol=symbol, timeframe=timeframe, limit=limit)

    def portfolio(self) -> dict:
        return self._get("portfolio")

    def orders(
        self, *, symbol: str | None = None, product: str | None = None,
        status: str | None = None, source: str | None = None, start: int | None = None,
        end: int | None = None, before: int | None = None,
    ) -> dict:
        return self._get("orders", symbol=symbol, product=product, status=status, source=source,
                         start=start, end=end, before=before)

    def order(self, order_id: UUID | str) -> dict:
        value = str(order_id)
        if not re.fullmatch(r"copy-[1-9][0-9]{0,18}", value):
            value = _uuid(value)
        return self._get("orders/" + value)

    def place_order(
        self, *, request_id: UUID | str, quoted_at: int, product: str, side: str,
        symbol: str, quantity: str, **options,
    ) -> dict:
        """Prices and quantities are decimal strings. Extra fields follow the venue's order schema."""
        body = dict(request_id=_uuid(request_id), quoted_at=quoted_at, product=product,
                    side=side, symbol=symbol, quantity=quantity, **options)
        return self._parse(self._client.post("orders", json=body))

    def cancel_order(self, order_id: UUID | str, *, request_id: UUID | str) -> dict:
        return self._parse(self._client.post(
            f"orders/{_uuid(order_id)}/cancel", json={"request_id": _uuid(request_id)},
        ))

    def close_order(
        self, order_id: UUID | str, *, request_id: UUID | str, quoted_at: int, quantity: str | None = None,
    ) -> dict:
        """Close an active simulated futures position, optionally in part."""
        body = {"request_id": _uuid(request_id), "quoted_at": quoted_at}
        if quantity is not None:
            body["quantity"] = quantity
        return self._parse(self._client.post(f"orders/{_uuid(order_id)}/close", json=body))
