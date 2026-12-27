"""Typed exchange failures shared by account reads and transport adapters."""


DENIED = ("auth", "permissions", "restricted")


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
