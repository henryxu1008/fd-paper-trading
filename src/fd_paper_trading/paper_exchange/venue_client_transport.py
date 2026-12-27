"""Fixed production REST surface. Credentials and upstream diagnostics stay inside this module."""

from .venue_adapter import Adapter, Site
from .venue_http import request_json

from .order_wire import ProtocolError, _decode


class VenueError(Exception):
    def __init__(self, code: str, *, risks=()):
        self.code = code
        self.risks = tuple(risks)
        super().__init__(code)


class GrantExpired(VenueError):
    """The one-use grant was refused locally, before signing or sending a request."""


def require(condition, code="unavailable") -> None:
    if not condition:
        raise VenueError(code)


def _result(action: str, status: int, data, binance: bool):
    operation = action.partition("_")[0]
    if operation in ("place", "fetch", "cancel", "amend") or (binance and isinstance(data, dict) and "code" in data):
        # Same wire envelopes as the test venues. Keep only typed error categories.
        try:
            return _decode(data, status, operation, binance)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
    if binance:
        require(status == 200)
        return data
    require(isinstance(data, dict))
    if data.get("code") in ("50101", "50103", "50104", "50105", "50111", "50113", "50119"):
        raise VenueError("auth")
    if data.get("code") == "50120":
        raise VenueError("permissions")
    require(status == 200 and data.get("code") == "0" and isinstance(data.get("data"), list))
    return data["data"]


class Transport:
    def __init__(self, venue: str, credentials: list[str], adapter: Adapter | None = None):
        self.adapter = adapter or Adapter(venue, Site.GLOBAL, False)
        require(not self.adapter.demo and self.adapter.venue == venue, "configuration")
        self.binance = venue == "binance"
        self._apis = {self.adapter.slot: credentials}

    async def request(self, action: str, fields: dict | list[dict]):
        public = action in ("instruments", "marks", "quotes")
        try:
            status, data = await request_json(self.adapter, {} if public else self._apis, action, fields)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
        return _result(action, status, data, self.binance)
