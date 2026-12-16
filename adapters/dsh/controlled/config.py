"""One operator record, immutable generation inputs, mutable host sessions."""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
from urllib.parse import urlsplit

from .installation import Installation, Refused, verify


PROFILE = ("profiles/headless/package.json", "profiles/headless/cordis.yml", "fixed.yml")
OVERRIDES = ("." + "env", "settings.yaml", "cordis.patch.yml", "profiles/headless/cordis.patch.yml")
FIELDS = {"schema", "generation", "hostExecutable", "baseUrl", "model", "installationDigest"}


def route(url: str, model: str) -> str:
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
        raise Refused("MODEL_INVALID")
    if not isinstance(url, str) or not re.fullmatch(
            r"https?://(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]+)?/v1/?", url):
        raise Refused("ROUTE_INVALID")
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError as error:
        raise Refused("ROUTE_INVALID") from error
    if not host or port == 0 or (parsed.scheme == "http" and host not in ("127.0.0.1", "::1")):
        raise Refused("ROUTE_INVALID")
    if ":" not in host and not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                   for label in host.split(".")):
        raise Refused("ROUTE_INVALID")
    return url.rstrip("/")


def _private(path: Path, directory=False):
    info = path.lstat()
    expected = stat.S_IFDIR | 0o700 if directory else stat.S_IFREG | 0o600
    if info.st_uid != os.geteuid() or info.st_mode != expected or path.resolve() != path:
        raise Refused("PROFILE_INVALID")


def _write(path: Path, data: bytes):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)


@dataclass(frozen=True)
class Generation:
    state: Path
    installation: Installation
    url: str
    model: str

    def record(self) -> bytes:
        _private(self.state, directory=True)
        if any(os.path.lexists(self.state / name) for name in OVERRIDES):
            raise Refused("PROFILE_INVALID")
        digest = hashlib.sha256(self.installation.digest.encode())
        for name in PROFILE:
            path = self.state / name
            _private(path)
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        return json.dumps({
            "schema": 1, "generation": self.state.name,
            "hostExecutable": str(self.installation.executable),
            "baseUrl": self.url, "model": self.model,
            "installationDigest": digest.hexdigest(),
        }, sort_keys=True).encode()


class Store:
    def __init__(self, home: Path, workspace: Path):
        home = home.resolve()
        self.config = home / ".config/agent-guard/dsh"
        self.states = home / ".local/state/agent-guard/dsh"
        self.active = self.config / "active.json"
        work = workspace.resolve()
        for root in (self.config, self.states):
            if root.resolve() != root or root.is_relative_to(work) or work.is_relative_to(root):
                raise Refused("PROFILE_INVALID")
            if root.exists():
                _private(root, directory=True)

    @classmethod
    def current(cls):
        return cls(Path(pwd.getpwuid(os.geteuid()).pw_dir), Path.cwd())

    def _snapshot(self):
        try:
            _private(self.active)
        except FileNotFoundError:
            return None
        return self.active.read_bytes()

    def check(self) -> Generation:
        try:
            data = self._snapshot()
            if data is None:
                raise Refused("NOT_INITIALIZED")
            obj = json.loads(data)
            if (not isinstance(obj, dict) or obj.keys() != FIELDS or type(obj["schema"]) is not int
                    or obj["schema"] != 1 or not all(isinstance(obj[k], str) for k in FIELDS - {"schema"})
                    or not re.fullmatch("[0-9a-f]{24}", obj["generation"])):
                raise Refused("PROFILE_INVALID")
            state = self.states / obj["generation"]
            record = state / "record.json"
            _private(record)
            if record.read_bytes() != data:
                raise Refused("PROFILE_INVALID")
            url = route(obj["baseUrl"], obj["model"])
            host = verify(Path(obj["hostExecutable"]))
            current = Generation(state, host, url, obj["model"])
            if current.record() != data:
                raise Refused("INSTALL_DRIFT", host.version)
            return current
        except (OSError, ValueError, RuntimeError) as error:
            raise Refused("PROFILE_INVALID") from error

    def initialize(self, executable: Path, url: str, model: str, *, replace: bool, prepare) -> Generation:
        """The host must finish offline initialization and binding before publication."""
        url = route(url, model)
        previous = self._snapshot()
        if previous is not None and not replace:
            current = self.check()
            if not executable.is_absolute() or (executable.resolve(), url, model) != (
                    current.installation.executable, current.url, current.model):
                raise Refused("REPLACE_REQUIRED")
            return current

        host = verify(executable)
        for root in (self.config, self.states):
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        candidate = Generation(self.states / secrets.token_hex(12), host, url, model)
        candidate.state.mkdir(mode=0o700)
        if prepare(candidate) is not True:
            raise Refused("BINDING_REFUSED")
        data = candidate.record()
        _write(candidate.state / "record.json", data)
        pending = self.config / (candidate.state.name + ".pending")
        _write(pending, data)
        # Lock the directory, since the active file itself changes inode on publication.
        fd = os.open(self.config, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if previous != self._snapshot():
                raise Refused("CONFLICT")
            os.replace(pending, self.active)
        except BaseException:
            try:
                pending.unlink()
            except OSError:
                pass
            raise
        finally:
            os.close(fd)
        return candidate
