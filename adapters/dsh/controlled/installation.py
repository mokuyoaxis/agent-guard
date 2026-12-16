"""Verify an operator-selected installation without executing its code."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LOCK = HERE / "host-lock.json"
HOST = "@deepseek-ai/dsh"


class Refused(Exception):
    """Only fixed public reason codes cross the CLI boundary."""

    def __init__(self, code: str, version=None):
        super().__init__(code)
        self.version = version


@dataclass(frozen=True)
class Installation:
    executable: Path
    node: Path
    version: str
    digest: str


def _read_into(digest, path: Path):
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)


def _add_file(digest, path: Path, name: str):
    # Length-delimited input shared with the offline inventory tool.
    header = json.dumps([name, path.stat().st_size], separators=(",", ":"), ensure_ascii=False)
    digest.update(header.encode())
    _read_into(digest, path)


def _inventory(package: Path) -> str:
    digest = hashlib.sha256()

    def visit(directory):
        for item in sorted(directory.iterdir()):
            if item.is_symlink():
                raise Refused("INSTALL_DRIFT")
            if item.is_dir():
                visit(item)
            elif item.is_file():
                _add_file(digest, item, item.relative_to(package).as_posix())
            else:
                raise Refused("INSTALL_DRIFT")

    visit(package)
    return digest.hexdigest()


def _runtime() -> Path:
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        raise Refused("HOST_UNSUPPORTED")
    release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines()
                   if "=" in line)
    if release.get("ID", "").strip('"') != "ubuntu" or release.get("VERSION_ID", "").strip('"') != "24.04":
        raise Refused("HOST_UNSUPPORTED")
    search = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    node = shutil.which("node", path=search)
    if not node:
        raise Refused("HOST_UNSUPPORTED")
    return Path(node).resolve(strict=True)


def _agent_digest(executable: Path, node: Path) -> str:
    digest = hashlib.sha256()
    python = Path(sys.executable).resolve(strict=True)
    digest.update(json.dumps([str(ROOT), str(executable), str(node), str(python),
                              sys.version]).encode())
    _add_file(digest, python, "python")
    _add_file(digest, ROOT / "package.json", "package.json")
    for directory in (HERE, HERE.parent / "lib", ROOT / "core",
                      ROOT / "skills/exfil-guard/scripts", ROOT / "skills/delete-guard/scripts"):
        for path in sorted(directory.rglob("*")):
            if path.suffix in {".py", ".js", ".mjs", ".json"}:
                _add_file(digest, path, path.relative_to(ROOT).as_posix())
    return digest.hexdigest()


def verify(executable: Path) -> Installation:
    if not executable.is_absolute():
        raise Refused("HOST_UNSUPPORTED")
    try:
        binary = executable.resolve(strict=True)
        if (binary.parts[-5:] != ("node_modules", "@deepseek-ai", "dsh", "lib", "bin.js")
                or not binary.is_file() or not os.access(binary, os.X_OK)):
            raise Refused("HOST_UNSUPPORTED")
        modules = binary.parents[3]
        manifest = json.loads((modules / HOST / "package.json").read_bytes())
        lock = json.loads(LOCK.read_bytes())
        version = lock["packages"][HOST]["version"]
        if (not isinstance(manifest, dict) or manifest.get("name") != HOST
                or manifest.get("version") != version):
            raise Refused("HOST_UNSUPPORTED")
    except (OSError, RuntimeError, ValueError) as error:
        raise Refused("HOST_UNSUPPORTED") from error
    try:
        node = _runtime()
        digest = hashlib.sha256()
        _read_into(digest, node)
        if digest.hexdigest() != lock["node"]["sha256"]:
            raise Refused("INSTALL_DRIFT")
        for name, expected in lock["packages"].items():
            package = modules / name
            # A scoped sibling node_modules can shadow the hoisted dependencies.
            if package.resolve(strict=True) != package or (package.parent / "node_modules").exists():
                raise Refused("INSTALL_DRIFT")
            if _inventory(package) != expected["sha256"]:
                raise Refused("INSTALL_DRIFT")
        return Installation(binary, node, version, _agent_digest(binary, node))
    except Refused as error:
        raise Refused(str(error), version) from error
    except (OSError, RuntimeError, ValueError) as error:
        raise Refused("INSTALL_DRIFT", version) from error
