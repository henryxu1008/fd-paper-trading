"""Run a generated Compose test project on a local daemon only."""

import os
import subprocess
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def local_env():
    # An ephemeral port bound on a remote daemon is not our local test service.
    env = dict(os.environ, EXCHANGE_HTTP_PORT="0", EXCHANGE_QUOTE_SOURCE="synthetic", COMPOSE_DISABLE_ENV_FILE="1",
               FD_EXCHANGE_TARGET="compose-check", FD_EXCHANGE_RELEASE="a" * 40,
               FD_EXCHANGE_WORKSPACE_ID="", FD_EXCHANGE_PLAN_DIGEST="", FD_EXCHANGE_PEAK_SECONDS="")
    host = env.get("DOCKER_HOST") if not env.get("DOCKER_CONTEXT") else None
    if not host:
        host = subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
        ).strip()
    if not host.startswith(("npipe:////./pipe/", "unix:///")):
        raise SystemExit("Use a local Docker socket or Windows named pipe.")
    for name in ("DOCKER_CONTEXT", "COMPOSE_ENV_FILES", "COMPOSE_PROFILES", "COMPOSE_FILE"):
        env.pop(name, None)
    env["DOCKER_HOST"] = host
    return env


def project(env, *overlays):
    command = ["docker", "compose", "-f", "compose.exchange.yaml"]
    for overlay in overlays:
        command.extend(["-f", overlay])
    command.extend(["-p", "fd-check-" + uuid4().hex])

    def compose(*parts, capture=False, stdin=None):
        process = subprocess.run([*command, *parts], check=True, env=env, cwd=ROOT, input=stdin,
                                 stdout=subprocess.PIPE if capture else None, text=True, encoding="utf-8")
        return process.stdout.strip() if capture else None

    return compose
