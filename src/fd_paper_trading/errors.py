"""Shared application failures, independent of the HTTP adapter."""


class APIError(Exception):
    """An application error with a stable code and default response status."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        fields: list[dict] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        self.fields = fields or []
        super().__init__(message)
