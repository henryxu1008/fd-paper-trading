"""Runtime options for the loopback-only paper launcher."""

import argparse
import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.exc import ArgumentError

from .persistence.base import is_local_paper_database


@dataclass(frozen=True, slots=True)
class VenueRuntime:
    dsn: str = field(repr=False)
    web_dist: Path
    port: int
    exchange: bool
    public_quotes: bool
    factor_key: str | None = field(repr=False)
    standby: bool = False
    accounting_worker: bool = False
    replica_ports: tuple[int, ...] = ()
    identity_key: str | None = field(default=None, repr=False)


def _file_key(path: Path, dist: Path) -> str:
    # Do not follow a replaced file or block on a FIFO. Check the same open
    # descriptor from which the key is read, not just path metadata.
    if path.resolve(strict=True).is_relative_to(dist):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_nlink != 1):
            raise ValueError
        raw = stream.read(47).removesuffix(b"\n").removesuffix(b"\r")
    if len(raw) != 44:
        raise ValueError
    from cryptography.fernet import Fernet

    Fernet(raw)
    return raw.decode("ascii")


def read_runtime(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None,
                 root: Path | None = None) -> VenueRuntime:
    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=env.get("PAPER_PORT", "38581"))
    parser.add_argument("--web-dist", type=Path, default=env.get("PAPER_WEB_DIST"))
    parser.add_argument("--exchange", action="store_true", help="Enable the local multi-market paper venue")
    parser.add_argument("--public-quotes", action="store_true", help="Read public prices in a separate practice venue")
    parser.add_argument("--standby", action="store_true", help="Wait for leadership on an already migrated venue")
    parser.add_argument("--accounting-worker", action="store_true", help="Delegate wallet checks to separate workers")
    parser.add_argument("--replica-port", action="append", type=int, default=[],
                        help="Add a loopback synthetic quote and receipt reader (repeat up to six times)")
    args = parser.parse_args(argv)
    if (args.standby or args.accounting_worker) and not args.exchange:
        parser.error("Standby and separate workers require the isolated exchange")
    if args.public_quotes and not args.exchange:
        parser.error("Public quotes require the isolated paper exchange")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be in the range 1..65535")
    ports = args.replica_port
    if ports and (not args.exchange or args.public_quotes or env.get("FD_TRIAL_LIVE_QUOTES") == "1"
                  or len(ports) > 6 or args.port in ports
                  or len(set(ports)) != len(ports) or any(not 1 <= p <= 65535 for p in ports)):
        parser.error("Read replicas require --exchange, synthetic quotes and 1-6 distinct loopback ports")

    dsn = env.get("PAPER_DATABASE_URL", "")
    try:
        local = bool(dsn) and is_local_paper_database(dsn)
    except (ArgumentError, ValueError):
        local = False
    if not local:
        parser.error("Set PAPER_DATABASE_URL to a loopback PostgreSQL DSN for paper_trading_local")

    root = root or Path(__file__).resolve().parents[2]
    dist = (args.web_dist or root / "web" / ("dist-exchange" if args.exchange else "dist")).resolve()
    index = dist / "index.html"
    if not index.is_file() or not index.resolve().is_relative_to(dist):
        mode = "paper-exchange" if args.exchange else "local-paper"
        parser.error(f"Build web first: npm run build -- --mode {mode}")

    key = env.get("PAPER_TOTP_KEY") if args.exchange else None
    key_file = env.get("PAPER_TOTP_KEY_FILE") if args.exchange else None
    if key_file is not None:
        if key:
            parser.error("Configure only one of PAPER_TOTP_KEY and PAPER_TOTP_KEY_FILE")
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            parser.error("PAPER_TOTP_KEY_FILE requires POSIX permissions. Use PAPER_TOTP_KEY on Windows.")
        try:
            key = _file_key(Path(key_file), dist)
        except (OSError, ValueError, RuntimeError):
            parser.error("PAPER_TOTP_KEY_FILE must be a private, owned 0400 or 0600 Fernet file outside web assets")
    identity = env.get("PAPER_IDENTITY_KEY") if args.exchange else None
    identity_file = env.get("PAPER_IDENTITY_KEY_FILE") if args.exchange else None
    if identity_file is not None:
        if identity or os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            parser.error("Configure one identity key. Use PAPER_IDENTITY_KEY on Windows.")
        try:
            identity = _file_key(Path(identity_file), dist)
        except (OSError, ValueError, RuntimeError):
            parser.error("PAPER_IDENTITY_KEY_FILE must be a private, owned 0400 or 0600 Fernet file outside web assets")
    if identity:
        from cryptography.fernet import Fernet

        try:
            Fernet(identity)
        except ValueError:
            parser.error("PAPER_IDENTITY_KEY must be a valid Fernet key")
        if identity == key:
            parser.error("Configure a separate identity document encryption key")
    return VenueRuntime(dsn, dist, args.port, args.exchange, args.public_quotes, key,
                        args.standby, args.accounting_worker, tuple(ports), identity)
