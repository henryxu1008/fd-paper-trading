"""Server-selected OKX Demo site. Never probe alternative hosts with a credential."""
import os
from enum import StrEnum

from .order_wire import ProtocolError


class DemoSite(StrEnum):
    GLOBAL = "global"
    US = "us"  # Accounts registered on app.okx.com, including Australia.
    EEA = "eea"

    @classmethod
    def configured(cls):
        try:
            return cls(os.environ.get("FD_SANDBOX_OKX_SITE", cls.GLOBAL.value))
        except ValueError:
            raise ProtocolError("site") from None

    @property
    def rest(self) -> str:
        return {
            DemoSite.GLOBAL: "https://openapi.okx.com/api/v5",
            DemoSite.US: "https://us.okx.com/api/v5",
            DemoSite.EEA: "https://eea.okx.com/api/v5",
        }[self]
