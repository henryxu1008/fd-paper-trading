"""Read the Compose-only login and delegate to the normal loopback launcher."""

import asyncio
import os
import sys
from pathlib import Path

import asyncpg
from cryptography.fernet import Fernet



async def initialize_key(path: Path, dsn: str):
    if path.exists():
        return  # The standard launcher validates file ownership, mode and format.
    db = await asyncpg.connect(dsn.replace("postgresql+asyncpg:", "postgresql:", 1))
    try:
        if await db.fetchval("SELECT to_regclass('exchange_authenticators') IS NOT NULL"):
            raise SystemExit("Missing authenticator volume. Restore the original venue keys before starting.")
    finally:
        await db.close()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(Fernet.generate_key())
        stream.flush()
        os.fsync(stream.fileno())


def main():
    source = os.environ["EXCHANGE_QUOTE_SOURCE"]
    if source not in ("synthetic", "public"):
        raise SystemExit("Choose synthetic or public for EXCHANGE_QUOTE_SOURCE")
    if os.getenv("FD_TRIAL_ENABLED") == "1" and (source != "synthetic" or "--public-quotes" in sys.argv):
        raise SystemExit("Trial deployments require synthetic quotes")
    mode = os.getenv("EXCHANGE_SERVICE", "api")
    if mode not in ("worker", "observer", "api"):
        raise SystemExit("Unknown venue service")
    folder, role = ("venue", "venue") if mode == "api" else (mode, "venue_" + mode)
    password = Path(f"/{folder}-login/password").read_text().strip()
    if len(password) != 64 or any(c not in "0123456789abcdef" for c in password):
        raise SystemExit("Invalid venue login file")
    dsn = f"postgresql+asyncpg://{role}:{password}@127.0.0.1:5432/paper_trading_local"
    os.environ["PAPER_DATABASE_URL"] = dsn
    if source == "public":
        sys.argv.append("--public-quotes")
    if mode != "api":
        from fd_paper_trading.paper_exchange import ops_cli

        args = sys.argv[1:]
        if mode == "observer" and args[:1] == ["soak"]:
            raise SystemExit(ops_cli.main(args))
        operation = "worker" if mode == "worker" else "observe"
        raise SystemExit(ops_cli.main([operation, *args]))
    from fd_paper_trading import local_paper
    from fd_paper_trading.paper_exchange import admin_cli

    if sys.argv[1:2] == ["trial-invite"]:
        if os.getenv("FD_TRIAL_ENABLED") != "1":
            raise SystemExit("Trial invitations require a dedicated trial deployment")
        from fd_paper_trading.paper_exchange import trial_bootstrap

        del sys.argv[1]
        raise SystemExit(trial_bootstrap.main())
    if sys.argv[1:2] == ["admin"]:
        del sys.argv[1]
        admin_cli.main()
        return
    key = Path("/venue-keys/totp.key")
    asyncio.run(initialize_key(key, dsn))
    os.environ["PAPER_TOTP_KEY_FILE"] = str(key)
    identity_key = Path("/venue-keys/identity-review.key")
    if identity_key.exists() and not (os.getenv("PAPER_IDENTITY_KEY") or os.getenv("PAPER_IDENTITY_KEY_FILE")):
        os.environ["PAPER_IDENTITY_KEY_FILE"] = str(identity_key)
    sys.argv.append("--exchange")
    local_paper.main()


if __name__ == "__main__":
    main()
