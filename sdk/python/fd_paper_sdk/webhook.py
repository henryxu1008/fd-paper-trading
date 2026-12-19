"""Verify FD practice events using the Standard Webhooks implementation."""

import re
from collections.abc import Mapping

from standardwebhooks.webhooks import Webhook, WebhookVerificationError


class Receiver:
    def __init__(self, secret: str):
        # Fail closed on a missing, truncated or accidentally substituted API key.
        if not re.fullmatch(r"whsec_[A-Za-z0-9+/]{43}=", secret):
            raise ValueError("Expected a practice webhook signing secret")
        self._hook = Webhook(secret)

    def challenge(self, token: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ValueError("Invalid endpoint challenge")
        return self._hook.endpoint_verification_response(token)

    def verify(self, body: bytes, headers: Mapping[str, str]) -> dict:
        """Verify timestamp, original bytes and event ID before processing."""
        metadata = {k.lower(): v for k, v in headers.items()}
        event = self._hook.verify(body, metadata)
        if (not isinstance(event, dict) or event.get("type") != "ledger.entry"
                or event.get("id") != metadata["webhook-id"] or not isinstance(event.get("data"), dict)):
            raise WebhookVerificationError("Unexpected practice event")
        return event
