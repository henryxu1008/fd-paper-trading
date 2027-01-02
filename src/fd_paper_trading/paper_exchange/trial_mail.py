"""Trial delivery boundary. The local transport is for a loopback mail sink only."""
import os
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

from email_validator import EmailNotValidError, validate_email

from ..errors import APIError

MAX_SEATS = 500


def address(value: str) -> str:
    try:
        # The platform treats logins case-insensitively. Support reserved .test
        # mailboxes for the isolated rehearsal without performing DNS queries.
        result = validate_email(value.strip().lower(), check_deliverability=False,
                                allow_smtputf8=False, test_environment=True)
    except EmailNotValidError:
        raise APIError("trial_invalid_email", "Enter a valid email address") from None
    return result.ascii_email


@dataclass(frozen=True)
class TrialSettings:
    limit: int | None
    sender: str
    host: str
    port: int
    mode: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    public_signup: bool = False

    @classmethod
    def read(cls):
        public = os.getenv("FD_TRIAL_PUBLIC_SIGNUP", "0")
        if public not in {"0", "1"}:
            raise ValueError("FD_TRIAL_PUBLIC_SIGNUP must be 0 or 1")
        host = os.getenv("FD_TRIAL_SMTP_HOST", "")
        mode = os.getenv("FD_TRIAL_SMTP_MODE", "")
        username = os.getenv("FD_TRIAL_SMTP_USER", "")
        path = os.getenv("FD_TRIAL_SMTP_PASSWORD_FILE", "")
        try:
            port = int(os.environ["FD_TRIAL_SMTP_PORT"])
            raw_limit = os.getenv("FD_TRIAL_LIMIT", "30")
            limit = None if raw_limit == "unlimited" else int(raw_limit)
            sender = address(os.environ["FD_TRIAL_FROM"])
            if not ((limit is None or 1 <= limit <= MAX_SEATS) and 1 <= port <= 65535 and host):
                raise ValueError
            if mode == "local" and host in {"127.0.0.1", "::1"} and not (username or path):
                return cls(limit, sender, host, port, mode, "", "", public_signup=public == "1")
            if mode in {"starttls", "tls"} and username and path:
                password = Path(path).read_text(encoding="utf8").rstrip("\r\n")
                if password:
                    return cls(limit, sender, host, port, mode, username, password, public_signup=public == "1")
        except (APIError, KeyError, ValueError, OSError):
            pass
        raise ValueError("Check the trial limit, sender and SMTP transport configuration")

    def send(self, recipient: str, code: str, purpose: str) -> None:
        invitation = purpose == "invite"
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = recipient
        message["Subject"] = "Paper trading trial " + ("invitation" if invitation else "password reset")
        duration = "24 hours" if invitation else "15 minutes"
        message.set_content(
            f"Your one-time code for the simulated trading trial expires in {duration}.\n\n"
            f"{code}\n\nEnter it only in the trial site. Do not share this code.\n"
            "If you did not request this, ignore this message.\n"
        )
        if self.mode == "tls":
            client = smtplib.SMTP_SSL(self.host, self.port, timeout=10, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(self.host, self.port, timeout=10)
        with client:
            if self.mode == "starttls":
                client.starttls(context=ssl.create_default_context())
            if self.mode != "local":
                client.login(self.username, self.password)
            client.send_message(message)
