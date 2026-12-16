"""Offline activation of a new operator generation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

from .config import Generation, _write
from .installation import HERE, Refused


def _profile(candidate: Generation):
    provider = {
        "apiKeyEnv": "AGENT_GUARD_DSH_API_KEY", "api": "openai-completions",
        "baseURL": candidate.url, "models": [{"id": candidate.model}],
    }
    owner = {"private": True, "dependencies": {}, "dsh": {"profile": {
        "bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless"],
        "patchReload": "startup",
    }}}
    patch = [
        {"id": "session-title-llm", "disabled": True},
        {"id": "headless-runner", "disabled": True},
        {"id": "tool-bash", "disabled": True},
        {"id": "agent-default-model", "config": {"provider": "operator", "model": candidate.model}},
        {"id": "llm-pi-ai", "config": {"providers": {"operator": provider}}},
        {"insert": [{"id": "agent_guard", "name": str(HERE.parent / "lib/index.js"),
                     "config": {"exfilBashGuard": True}}]},
    ]
    return {
        "profiles/headless/package.json": json.dumps(owner).encode(),
        "fixed.yml": json.dumps(patch).encode(),
    }


def host_environment(candidate: Generation, directory: Path) -> dict:
    home = directory / "home"
    home.mkdir(mode=0o700)
    return {
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "HOME": str(home), "TMPDIR": str(directory), "LANG": "C.UTF-8",
        "SHELL": "/bin/bash", "DSH_HOME": str(candidate.state),
        "DSH_TELEMETRY_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1",
    }


def _probe(candidate: Generation, directory: Path):
    work = directory / "work"
    work.mkdir(mode=0o700)
    env = host_environment(candidate, directory)
    host = candidate.installation
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb", buffering=0) as reply:
        try:
            process = subprocess.Popen(
                [host.node, "--no-global-search-paths", HERE / "bootstrap.mjs",
                 host.executable, str(write_fd)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=env, cwd=work, pass_fds=(write_fd,), start_new_session=True, umask=0o077,
            )
        finally:
            os.close(write_fd)
        try:
            status = process.wait(timeout=30)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
            raise Refused("BINDING_TIMEOUT") from error
        os.set_blocking(read_fd, False)
        if status != 0 or reply.read(64) != b"HOST_READY\n":
            raise Refused("BINDING_REFUSED")


def prepare(candidate: Generation) -> bool:
    state = candidate.state
    (state / "profiles").mkdir(mode=0o700)
    (state / "profiles/headless").mkdir(mode=0o700)
    profile = _profile(candidate)
    for name, data in profile.items():
        _write(state / name, data)
    # DSH rewrites this empty root with its own header on every boot.
    root = state / "profiles/headless/cordis.yml"
    expected_root = "c300dcf2ebc5f02062d6591268d29d3db6fe45e0cb138f5467276fe2ba06076e"
    # Verify both first boot and a fresh process loading the persisted profile.
    for _ in range(2):
        with tempfile.TemporaryDirectory(dir=state) as directory:
            _probe(candidate, Path(directory))
        if (hashlib.sha256(root.read_bytes()).hexdigest() != expected_root
                or any((state / name).read_bytes() != data for name, data in profile.items())
                or (state / "sessions").exists()):
            raise Refused("PROFILE_INVALID")
    return True
