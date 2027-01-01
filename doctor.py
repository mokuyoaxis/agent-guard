#!/usr/bin/env python3
"""Local agent-guard installation checks; never edits harness configuration."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Optional

sys.dont_write_bytecode = True

from adapters.claude import settings as claude_settings
from core.dialects import resolve_dialect


ROOT = Path(__file__).resolve().parent
KIMI_BRIDGE = ROOT / "adapters" / "kimi-code" / "hook_bridge.sh"
KIMI_FEEDBACK = ROOT / "adapters" / "kimi-code" / "stop_feedback.py"
CLAUDE_BRIDGE = ROOT / "adapters" / "claude" / "hook_bridge.sh"
PROFILE_PATHS = {
    "kimi": ROOT / "adapters" / "kimi-code" / "compatibility.json",
    "claude": ROOT / "adapters" / "claude" / "compatibility.json",
}


@dataclass(frozen=True)
class HostProfile:
    profile_id: str
    harness: str
    display_name: str
    executable_candidates: tuple[str, ...]
    version_args: tuple[str, ...]
    version_pattern: str
    tested_versions: tuple[str, ...]
    path: Path


@dataclass
class FeedbackDiagnosis:
    configured: Optional[bool]
    configuration: str
    local_probe: str
    problems: list[str]
    command: Optional[tuple[Path, Path, Path]] = None
    fingerprint: Optional[str] = None

    @property
    def failed(self) -> bool:
        return self.configuration == "FAIL" or self.local_probe == "FAIL"

    def as_dict(self) -> dict:
        return {
            "configured": self.configured,
            "configuration": self.configuration,
            "local_probe": self.local_probe,
            "model_delivery": "UNVERIFIED",
            "problems": self.problems,
        }


@dataclass
class Diagnosis:
    harness: str
    config_path: Path
    configuration: str
    local_probe: str
    problems: list[str]
    profile: Optional[str] = None
    host_version: Optional[str] = None
    drift_status: str = "NOT_CHECKED"
    configuration_fingerprint: Optional[str] = None
    runtime_fingerprint: Optional[str] = None
    drift_problems: Optional[list[str]] = None
    baseline_written: bool = False
    feedback: Optional[FeedbackDiagnosis] = None

    @property
    def failed(self) -> bool:
        return bool(self.problems or self.feedback and self.feedback.failed)

    def as_dict(self) -> dict:
        report = {
            "harness": self.harness,
            "configuration": self.configuration,
            "local_probe": self.local_probe,
            "host_interception": "UNVERIFIED",
            "problems": self.problems,
            "profile": self.profile,
            "host_version": self.host_version,
            "drift_status": self.drift_status,
            "configuration_fingerprint": self.configuration_fingerprint,
            "runtime_fingerprint": self.runtime_fingerprint,
            "drift_problems": self.drift_problems or [],
            "baseline_written": self.baseline_written,
        }
        if self.feedback is not None:
            report["feedback"] = self.feedback.as_dict()
        return report


def _load_profile(harness: str) -> HostProfile:
    path = PROFILE_PATHS[harness]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("compatibility profile cannot be read") from exc
    required = {
        "schema_version", "profile_id", "harness", "display_name",
        "executable_candidates", "version_args", "version_pattern",
        "tested_versions", "contract",
    }
    if (not isinstance(data, dict) or not required.issubset(data)
            or data.get("schema_version") != 1
            or data.get("harness") != harness
            or not all(isinstance(data.get(key), str) and data[key]
                       for key in ("profile_id", "display_name", "version_pattern"))
            or not isinstance(data.get("contract"), dict)):
        raise ValueError("compatibility profile has an invalid shape")
    list_keys = ("executable_candidates", "version_args", "tested_versions")
    if any(not isinstance(data.get(key), list)
           or not all(isinstance(item, str) and item for item in data[key])
           for key in list_keys):
        raise ValueError("compatibility profile has invalid command/version fields")
    if not data["executable_candidates"] or not data["tested_versions"]:
        raise ValueError("compatibility profile has no executable or tested version")
    try:
        re.compile(data["version_pattern"])
    except re.error as exc:
        raise ValueError("compatibility profile has an invalid version pattern") from exc
    return HostProfile(
        profile_id=data["profile_id"], harness=harness,
        display_name=data["display_name"],
        executable_candidates=tuple(data["executable_candidates"]),
        version_args=tuple(data["version_args"]),
        version_pattern=data["version_pattern"],
        tested_versions=tuple(data["tested_versions"]), path=path,
    )


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _runtime_fingerprint(
        harness: str, profile: HostProfile, include_feedback: bool = False,
) -> str:
    paths = {
        ROOT / "package.json",
        profile.path,
        ROOT / "skills" / "delete-guard" / "scripts" / "check.py",
        ROOT / "skills" / "delete-guard" / "scripts" / "_bootstrap.py",
    }
    paths.update((ROOT / "core").glob("*.py"))
    if harness == "claude":
        paths.update({
            CLAUDE_BRIDGE,
            CLAUDE_BRIDGE.with_name("checked_hook.py"),
            ROOT / "adapters" / "claude" / "pre_tool_use.py",
        })
    else:
        paths.update({
            KIMI_BRIDGE,
            ROOT / "adapters" / "kimi-code" / "pre_tool_use.py",
            ROOT / "adapters" / "claude" / "pre_tool_use.py",
        })
        if include_feedback:
            paths.add(KIMI_FEEDBACK)
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda item: str(item.relative_to(ROOT))):
        relative = str(path.relative_to(ROOT)).encode("utf-8")
        content = path.read_bytes()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return "sha256:" + digest.hexdigest()


def _detect_host_version(
        profile: HostProfile, explicit: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    executable: Optional[str] = None
    if explicit:
        executable = shutil.which(explicit)
    else:
        for candidate in profile.executable_candidates:
            executable = shutil.which(candidate)
            if executable:
                break
    if not executable:
        return None, f"{profile.display_name} executable was not found"
    try:
        result = subprocess.run(
            [executable, *profile.version_args], capture_output=True, text=True,
            cwd=ROOT, timeout=5, errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, f"{profile.display_name} version command could not finish"
    if result.returncode != 0:
        return None, f"{profile.display_name} version command exited non-zero"
    match = re.search(profile.version_pattern, result.stdout + "\n" + result.stderr)
    if not match:
        return None, f"{profile.display_name} version output was not recognized"
    return match.group(1), None


def _kimi_config_path(explicit: Optional[str]) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    kimi_home = os.environ.get("KIMI_CODE_HOME")
    if kimi_home:
        return Path(kimi_home).expanduser() / "config.toml"
    return Path.home() / ".kimi-code" / "config.toml"


def _claude_config_path(explicit: Optional[str]) -> Path:
    # A selected settings file is not Claude's effective merged configuration.
    # Global, local, managed, plugin and session sources may alter the result.
    if explicit:
        return Path(explicit).expanduser()
    return Path.cwd() / ".claude" / "settings.json"


def _command_tokens(command: str) -> list[str]:
    # Preserve shell operators as tokens so `cmd; other_cmd` cannot pass as a
    # simple three-argument bridge command. Quoted spaces in paths still work.
    lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _same_file(left: Path, right: Path) -> bool:
    try:
        return left.samefile(right)
    except (OSError, ValueError):
        return False


def _executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def _bridge_command(
        command: object, expected_bridge: Path, *, stop_feedback: bool = False,
) -> tuple[list[str], Optional[tuple[Path, Path, Path]]]:
    if not isinstance(command, str):
        return ["hook command must be a string"], None
    try:
        tokens = _command_tokens(command)
    except ValueError:
        return ["hook command has invalid shell quoting"], None
    if stop_feedback:
        if len(tokens) != 4 or tokens[-1] != "--stop-feedback":
            return ["Stop command must be: ABSOLUTE_SH ABSOLUTE_BRIDGE ABSOLUTE_PYTHON --stop-feedback"], None
        tokens = tokens[:-1]
    if len(tokens) != 3 or not all(Path(part).is_absolute() for part in tokens):
        return ["hook command must be: ABSOLUTE_SH ABSOLUTE_BRIDGE ABSOLUTE_PYTHON"], None

    shell, bridge, python = map(Path, tokens)
    problems = []
    if not _executable(shell):
        problems.append(f"POSIX shell is missing or not executable: {shell}")
    if not _same_file(bridge, expected_bridge):
        problems.append(f"bridge does not point to this checkout: {expected_bridge}")
    if not _executable(python):
        problems.append(f"Python is missing or not executable: {python}")
    return problems, (shell, bridge, python)


def _probe(harness: str, shell: Path, bridge: Path, python: Path) -> list[str]:
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"agent-guard-doctor-{harness}-") as cwd:
        sentinel = Path(cwd) / ".guard-doctor-denied"
        payload = json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": "printf guard-doctor-local-probe"}, "cwd": cwd,
        })
        core_payload = json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": "touch .guard-doctor-denied"}, "cwd": cwd,
        })
        ask_payload = json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": "touch .guard-doctor-ask && rm .guard-doctor-ask"},
            "cwd": cwd,
        })
        probe_env = {key: value for key, value in os.environ.items()
                     if not key.startswith("AGENT_GUARD_")}
        probe_env["AGENT_GUARD_WORKSPACE"] = cwd
        probe_env["AGENT_GUARD_TRASH"] = str(Path(cwd) / ".agent-trash")
        cases = (
            (python, payload, 0, "valid Bash payload", None, None),
            (python, "{", 2, "malformed payload", None, "malformed hook payload"),
            (python, core_payload, 2, "Core policy refusal",
             "fish", "BLOCK_DIALECT_UNKNOWN"),
            (Path(cwd) / "missing-python", payload, 2,
             "missing interpreter", None, "hook process failed"),
        )
        for interpreter, data, expected, label, dialect, marker in cases:
            env = dict(probe_env)
            if dialect:
                env["AGENT_GUARD_DIALECT"] = dialect
            try:
                result = subprocess.run(
                    [str(shell), str(bridge), str(interpreter)],
                    input=data, text=True, capture_output=True,
                    cwd=cwd, timeout=15, env=env,
                )
            except (OSError, subprocess.TimeoutExpired):
                problems.append(f"{label}: bridge could not finish")
                continue
            if result.returncode != expected:
                problems.append(
                    f"{label}: expected exit {expected}, got {result.returncode}")
            if marker and marker not in result.stderr:
                problems.append(f"{label}: expected {marker} in hook refusal")
            if label == "valid Bash payload" and (result.stdout or result.stderr):
                problems.append("valid Bash payload: expected a silent allow")
            if expected == 2 and result.stdout:
                problems.append(f"{label}: refusal wrote unexpected stdout")
        try:
            ask = subprocess.run(
                [str(shell), str(bridge), str(python)],
                input=ask_payload, text=True, capture_output=True,
                cwd=cwd, timeout=15, env=probe_env,
            )
        except (OSError, subprocess.TimeoutExpired):
            problems.append("ASK mapping: bridge could not finish")
        else:
            if harness == "kimi":
                if ask.returncode != 2 or "host cannot enforce ASK" not in ask.stderr:
                    problems.append("ASK mapping: Kimi did not hard-refuse")
            else:
                try:
                    decision = json.loads(ask.stdout)["hookSpecificOutput"]["permissionDecision"]
                except (ValueError, KeyError, TypeError):
                    decision = None
                if ask.returncode != 0 or decision != "ask":
                    problems.append("ASK mapping: Claude did not request approval")
        # The hook only returns a verdict; no Bash command is executed here.
        # In particular, an absent file is not host-enforcement evidence.
        if sentinel.exists():
            problems.append("Core policy refusal: local hook executed probe command")
        if (Path(cwd) / ".guard-doctor-ask").exists():
            problems.append("ASK mapping: local hook executed probe command")
    return problems


def _dialect_problems() -> list[str]:
    selected_dialect = os.environ.get("AGENT_GUARD_DIALECT")
    if selected_dialect is not None and not resolve_dialect(
            selected_dialect, source="env AGENT_GUARD_DIALECT").ok:
        return ["AGENT_GUARD_DIALECT is invalid for this process"]
    return []


def _probe_feedback(shell: Path, bridge: Path, python: Path) -> list[str]:
    from core import AUDIT_NAME, audit

    with tempfile.TemporaryDirectory(prefix="agent-guard-doctor-feedback-") as temporary:
        workspace = Path(temporary)
        home, trash = workspace / "home", workspace / "trash"
        home.mkdir()
        trash.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("AGENT_GUARD_")}
        env.update(HOME=str(home), KIMI_CODE_HOME=str(home / "kimi"),
                   AGENT_GUARD_WORKSPACE=temporary, AGENT_GUARD_TRASH=str(trash))
        session = "agent-guard-doctor-feedback-probe"
        txid = "20000101-000000-00000000"
        record = json.dumps({
            "event": "enforce-proceed", "session": audit.correlation_id(session),
            "compensations": [{"strategy": "relocate", "txid": txid,
                               "status": "complete", "moved": 1, "skipped": 0}],
        }) + "\n"
        audit_path = trash / AUDIT_NAME
        for label, active, expected in (
                ("no records", False, 0), ("active Stop", True, 0),
                ("synthetic recovery feedback", False, 2), ("repeat Stop", False, 0)):
            if active:
                audit_path.write_text(record, encoding="utf-8")
            payload = json.dumps({"hook_event_name": "Stop", "cwd": temporary,
                                  "session_id": session, "stop_hook_active": active})
            try:
                result = subprocess.run(
                    [str(shell), str(bridge), str(python), "--stop-feedback"],
                    input=payload, text=True, capture_output=True, cwd=temporary,
                    env=env, timeout=15, errors="replace")
            except (OSError, subprocess.TimeoutExpired):
                return [f"{label}: Stop bridge could not finish"]
            if result.returncode != expected:
                return [f"{label}: expected exit {expected}, got {result.returncode}"]
            if result.stdout:
                return [f"{label}: Stop wrote unexpected stdout"]
            if expected == 0 and result.stderr:
                return [f"{label}: expected silent Stop"]
            if expected == 2 and not all(marker in result.stderr for marker in (
                    "[agent-guard] Recovery records", txid, "still use disk space",
                    "GC preview:", "--execute --txid " + txid)):
                return [f"{label}: expected transaction, retained-space and complete GC guidance"]
        if audit_path.read_text(encoding="utf-8") != record:
            return ["Stop probe changed its synthetic recovery audit"]
    return []


def _check_kimi_config(
        config_path: Path,
) -> tuple[list[str], Optional[tuple[Path, Path, Path]], Optional[str], Optional[dict]]:
    problems: list[str] = []
    problems.extend(_dialect_problems())
    try:
        import tomllib
    except ImportError:
        return ["doctor kimi requires Python 3.11+ (the hook adapter does not)"], None, None, None

    try:
        with config_path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except OSError:
        return problems + [f"cannot read Kimi config: {config_path}"], None, None, None
    except (tomllib.TOMLDecodeError, UnicodeError):
        return problems + [f"Kimi config is not valid TOML: {config_path}"], None, None, None

    hooks = config.get("hooks", [])
    if not isinstance(hooks, list):
        return problems + ["Kimi config `hooks` must be an array"], None, None, config
    candidates = [hook for hook in hooks
                  if isinstance(hook, dict)
                  and hook.get("event") == "PreToolUse"
                  and any(marker in str(hook.get("command", ""))
                          for marker in ("hook_bridge.sh", "pre_tool_use.py"))]
    if not candidates:
        return problems + ["no agent-guard PreToolUse hook found in Kimi config"], None, None, config
    if len(candidates) != 1:
        return problems + ["expected exactly one agent-guard PreToolUse hook"], None, None, config

    hook = candidates[0]
    if hook.get("matcher") != "^Bash$":
        problems.append("matcher must be exactly ^Bash$ for this checked installation")
    command_problems, bridge_command = _bridge_command(hook.get("command"), KIMI_BRIDGE)
    problems.extend(command_problems)
    timeout = hook.get("timeout", 30)
    if (not isinstance(timeout, int) or isinstance(timeout, bool)
            or not 1 <= timeout <= 600):
        problems.append("hook timeout must be an integer from 1 to 600 seconds")

    fingerprint = None
    if not problems and bridge_command is not None:
        dialect = resolve_dialect(
            os.environ.get("AGENT_GUARD_DIALECT"),
            source="env AGENT_GUARD_DIALECT").dialect
        fingerprint = _fingerprint({
            "schema_version": 1,
            "harness": "kimi",
            "event": hook.get("event"),
            "matcher": hook.get("matcher"),
            "command_tokens": [str(part) for part in bridge_command],
            "timeout": timeout,
            "dialect": dialect,
        })
    return problems, bridge_command, fingerprint, config


def _check_kimi_feedback(config: Optional[dict]) -> FeedbackDiagnosis:
    if config is None or not isinstance(config.get("hooks", []), list):
        return FeedbackDiagnosis(None, "UNVERIFIED", "NOT_RUN", [
            "optional Stop could not be checked because the Kimi config is unreadable or invalid"])
    candidates = [hook for hook in config.get("hooks", [])
                  if isinstance(hook, dict) and (
                      any(marker in str(hook.get("command", ""))
                          for marker in ("stop_feedback.py", "--stop-feedback"))
                      or hook.get("event") == "Stop"
                      and "hook_bridge.sh" in str(hook.get("command", "")))]
    if not candidates:
        return FeedbackDiagnosis(False, "NOT_CONFIGURED", "NOT_RUN", [])
    if len(candidates) != 1:
        return FeedbackDiagnosis(True, "FAIL", "NOT_RUN", [
            "expected exactly one agent-guard Stop hook"])
    hook = candidates[0]
    problems, command = _bridge_command(
        hook.get("command"), KIMI_BRIDGE, stop_feedback=True)
    if hook.get("event") != "Stop":
        problems.append("recovery feedback hook event must be exactly Stop")
    if "matcher" in hook and hook["matcher"] != "":
        problems.append("Stop matcher must be absent or empty; Bash filters do not cover Stop")
    timeout = hook.get("timeout", 30)
    if type(timeout) is not int or not 1 <= timeout <= 600:
        problems.append("Stop timeout must be an integer from 1 to 600 seconds")
    if not KIMI_FEEDBACK.is_file():
        problems.append("stop_feedback.py is missing from this installation")
    fingerprint = None
    if not problems:
        assert command is not None
        fingerprint = _fingerprint({
            "event": "Stop", "command_tokens": [str(part) for part in command] + ["--stop-feedback"],
            "matcher": hook.get("matcher", ""), "timeout": timeout,
        })
    return FeedbackDiagnosis(True, "FAIL" if problems else "PASS", "NOT_RUN",
                             problems, command, fingerprint)


def _claude_handler_errors(group, handler):
    errors = {}
    if group.get("matcher") != "Bash":
        errors["matcher"] = "Claude matcher must be exactly Bash for this checked installation"
    if handler.get("type") != "command":
        errors["type"] = "Claude hook handler must have type=command"
    if handler.get("async", False) is not False:
        errors["async"] = "Claude hook must be synchronous; async hooks cannot block"
    if "if" in handler:
        errors["if"] = "Claude hook must not have an `if` filter that can skip Bash calls"
    if handler.get("args"):
        errors["args"] = "Claude hook must not add separate `args` to the checked shell command"
    timeout = handler.get("timeout", 600)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
        errors["timeout"] = "Claude hook timeout must be a positive integer"
    return errors


def _claude_layer_issues(group, handler):
    # Only field names leave the snapshot check, never command tokens or filters.
    issues = list(_claude_handler_errors(group, handler))
    if handler.get("asyncRewake", False) is not False:
        issues.append("asyncRewake")
    if handler.get("onFailure") != "block":
        issues.append("onFailure")
    problems, _ = _bridge_command(handler["command"], CLAUDE_BRIDGE)
    if problems:
        issues.append("command")
    return issues


def _diagnose_claude_layers(sources, version, *, setting_sources=claude_settings.FILE_SOURCES,
                            site_packages: Path | None = None):
    from adapters.claude import checks

    report = claude_settings.resolve(sources, version, setting_sources, _claude_layer_issues)
    report["dependencies"] = (checks.dependencies(site_packages) if site_packages is not None
                              else {"status": "NOT_CHECKED"})
    report["hook_audit"] = checks.hook_audit(ROOT / "adapters")
    return report


def _add_layer_options(parser):
    group = parser.add_argument_group("offline Claude settings snapshot")
    group.add_argument("--layers", action="store_true", help="inspect only explicitly supplied layers")
    group.add_argument("--layer", action="append", metavar="NAME=PATH",
                       help="JSON file for user, project, local, cli or managed (repeatable)")
    group.add_argument("--empty-layers", metavar="NAMES", help="comma-separated confirmed empty layers")
    group.add_argument("--setting-sources", metavar="NAMES",
                       help="enabled file layers (default: user,project,local)")
    group.add_argument("--claude-version", metavar="X.Y.Z", help="snapshot host version")
    group.add_argument("--site-packages", type=Path, help="inspect FastMCP metadata in this directory")


def _print_layer_report(report):
    print(f"Claude snapshot: {report['status']} (version {report['version'] or 'unknown'})")
    print(f"Host interception: {report['host_interception']}")
    for name, origin in report["sources"].items():
        print(f"  {name}: {ascii(origin['file']) if 'file' in origin else 'confirmed empty'}")
    if report["unknown_sources"]:
        print("Unknown sources:", ", ".join(report["unknown_sources"]))
    print("Managed hooks only:", report["managed_only"])
    for item in report["disable_chain"]:
        print(f"  {item['source']}.disableAllHooks = {item['value']}")
    for handler in report["handlers"]:
        print(f"  {handler['source']}.{handler['key']}")
        if handler["issues"]:
            print("    Invalid fields:", ", ".join(handler["issues"]))
        if "suppressed_by" in handler:
            print("    Suppressed by:", handler["suppressed_by"])
    for problem in report["problems"]:
        print("Problem:", json.dumps(problem))
    for name in ("dependencies", "hook_audit"):
        check = report[name]
        print(f"{name}: {check['status']}")
        for finding in check.get("findings", []):
            print("  ", json.dumps(finding))
        for error in check.get("errors", []):
            print("  Error:", error)


def _run_layer_check(parser, args):
    if (args.config is not None or args.probe or args.check_drift or args.host_executable is not None
            or args.baseline is not None or args.write_baseline is not None or args.live_sentinel
            or args.sentinel_output is not None or args.sentinel_timeout is not None):
        parser.error("--layers cannot be combined with single-file, probe, drift or sentinel options")
    if args.claude_version is not None and not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", args.claude_version):
        parser.error("--claude-version requires X.Y.Z")
    enabled = claude_settings.FILE_SOURCES
    if args.setting_sources is not None:
        enabled = tuple(args.setting_sources.split(",")) if args.setting_sources else ()
        if not set(enabled).issubset(claude_settings.FILE_SOURCES) or len(set(enabled)) != len(enabled):
            parser.error("--setting-sources accepts user,project,local without duplicates")
    names = (*claude_settings.FILE_SOURCES, "cli", "managed")
    sources = {}
    if args.empty_layers is not None:
        for name in args.empty_layers.split(","):
            if name not in names or name in sources:
                parser.error("--empty-layers requires distinct layer names")
            sources[name] = {}
    for spec in args.layer or ():
        name, _, path = spec.partition("=")
        if name not in names or not path or name in sources or path.lstrip().startswith(("{", "[")):
            parser.error("--layer requires a unique NAME=PATH for user, project, local, cli or managed")
        sources[name] = Path(path)

    report = _diagnose_claude_layers(sources, args.claude_version, setting_sources=enabled,
                                     site_packages=args.site_packages)
    report["setting_sources"] = list(enabled)
    if args.json:
        print(json.dumps(report))
    else:
        _print_layer_report(report)
    return int(report["status"] not in ("CONFIGURED", "USER_DISABLED")
               or report["dependencies"]["status"] not in ("NOT_CHECKED", "NO_MATCH")
               or report["hook_audit"]["status"] != "NO_MATCH")


def _check_claude_config(
        config_path: Path,
) -> tuple[list[str], Optional[tuple[Path, Path, Path]], Optional[str]]:
    problems = _dialect_problems()
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return problems + [f"cannot read Claude settings: {config_path}"], None, None
    except json.JSONDecodeError:
        return problems + [f"Claude settings is not valid JSON: {config_path}"], None, None
    if not isinstance(config, dict):
        return problems + ["Claude settings must be a JSON object"], None, None
    if ("disableAllHooks" in config
            and not isinstance(config["disableAllHooks"], bool)):
        problems.append("selected Claude settings has invalid disableAllHooks value")
    if config.get("disableAllHooks") is True:
        problems.append("selected Claude settings has disableAllHooks=true")
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return problems + ["Claude settings `hooks` must be an object"], None, None
    pre_tool = hooks.get("PreToolUse")
    if not isinstance(pre_tool, list):
        return problems + ["Claude settings `hooks.PreToolUse` must be an array"], None, None

    candidates = []
    for group in pre_tool:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            continue
        for handler in group["hooks"]:
            if isinstance(handler, dict) and claude_settings.is_guard(handler):
                candidates.append((group, handler))
    if not candidates:
        return problems + [
            "no agent-guard PreToolUse hook found in selected Claude settings"], None, None
    if len(candidates) != 1:
        return problems + [
            "expected exactly one agent-guard PreToolUse hook in selected Claude settings"], None, None

    group, handler = candidates[0]
    problems.extend(_claude_handler_errors(group, handler).values())
    timeout = handler.get("timeout", 600)
    command_problems, bridge_command = _bridge_command(handler.get("command"), CLAUDE_BRIDGE)
    problems.extend(command_problems)
    fingerprint = None
    if not problems and bridge_command is not None:
        dialect = resolve_dialect(
            os.environ.get("AGENT_GUARD_DIALECT"),
            source="env AGENT_GUARD_DIALECT").dialect
        fingerprint = _fingerprint({
            "schema_version": 1,
            "harness": "claude",
            "disable_all_hooks": bool(config.get("disableAllHooks", False)),
            "event": "PreToolUse",
            "matcher": group.get("matcher"),
            "handler_type": handler.get("type"),
            "on_failure": handler.get("onFailure"),
            "async": bool(handler.get("async", False)),
            "command_tokens": [str(part) for part in bridge_command],
            "timeout": timeout,
            "dialect": dialect,
        })
    return problems, bridge_command, fingerprint


def _load_baseline(path: Path, harness: str) -> tuple[Optional[dict], list[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, ["drift baseline cannot be read as JSON"]
    required = {
        "schema_version", "harness", "profile", "host_version",
        "configuration_fingerprint", "runtime_fingerprint",
    }
    if (not isinstance(data, dict) or not required.issubset(data)
            or data.get("schema_version") != 1
            or data.get("harness") != harness
            or not all(isinstance(data.get(key), str) and data[key]
                       for key in required - {"schema_version"})):
        return None, ["drift baseline has an invalid shape or harness"]
    for key in ("configuration_fingerprint", "runtime_fingerprint"):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", data[key]):
            return None, ["drift baseline has an invalid fingerprint"]
    return data, []


def _write_baseline(path: Path, diagnosis: Diagnosis) -> Optional[str]:
    if (diagnosis.failed or diagnosis.drift_status != "CURRENT"
            or diagnosis.local_probe != "PASS"
            or not diagnosis.profile
            or not diagnosis.host_version
            or not diagnosis.configuration_fingerprint
            or not diagnosis.runtime_fingerprint):
        return "baseline requires CURRENT drift status and a passing local probe"
    payload = {
        "schema_version": 1,
        "harness": diagnosis.harness,
        "profile": diagnosis.profile,
        "host_version": diagnosis.host_version,
        "configuration_fingerprint": diagnosis.configuration_fingerprint,
        "runtime_fingerprint": diagnosis.runtime_fingerprint,
    }
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as baseline_file:
            json.dump(payload, baseline_file, ensure_ascii=True, indent=2)
            baseline_file.write("\n")
    except OSError:
        return "baseline path must have an existing parent and must not exist"
    diagnosis.baseline_written = True
    return None


def _diagnose(
        harness: str, config_path: Path, run_probe: bool,
        check_drift: bool = False, host_executable: Optional[str] = None,
        baseline_path: Optional[Path] = None,
        *, include_feedback: bool = True,
) -> Diagnosis:
    feedback = None
    if harness == "kimi":
        problems, bridge_command, configuration_fingerprint, config = _check_kimi_config(config_path)
        if include_feedback:
            feedback = _check_kimi_feedback(config)
            if feedback.configuration == "PASS" and configuration_fingerprint:
                configuration_fingerprint = _fingerprint({
                    "pre_tool_use": configuration_fingerprint, "feedback": feedback.fingerprint})
            if feedback.configuration == "PASS" and run_probe:
                assert feedback.command is not None
                feedback.problems = _probe_feedback(*feedback.command)
                feedback.local_probe = "FAIL" if feedback.problems else "PASS"
    else:
        problems, bridge_command, configuration_fingerprint = _check_claude_config(config_path)
    if problems:
        diagnosis = Diagnosis(
            harness, config_path, "FAIL", "NOT_RUN", problems,
            configuration_fingerprint=configuration_fingerprint)
    elif not run_probe:
        diagnosis = Diagnosis(
            harness, config_path, "PASS", "NOT_RUN", [],
            configuration_fingerprint=configuration_fingerprint)
    else:
        assert bridge_command is not None
        probe_problems = _probe(harness, *bridge_command)
        diagnosis = Diagnosis(
            harness, config_path, "PASS",
            "FAIL" if probe_problems else "PASS", probe_problems,
            configuration_fingerprint=configuration_fingerprint)
    diagnosis.feedback = feedback

    if not check_drift:
        return diagnosis

    drift_problems: list[str] = []
    diagnosis.drift_problems = drift_problems
    try:
        profile = _load_profile(harness)
    except ValueError as exc:
        drift_problems.append(str(exc))
        diagnosis.drift_status = "UNVERIFIED"
        return diagnosis

    diagnosis.profile = profile.profile_id
    try:
        diagnosis.runtime_fingerprint = _runtime_fingerprint(
            harness, profile, bool(feedback and feedback.configured))
    except OSError:
        drift_problems.append("runtime fingerprint could not be computed")

    version, version_problem = _detect_host_version(profile, host_executable)
    diagnosis.host_version = version
    if version_problem:
        drift_problems.append(version_problem)

    baseline = None
    baseline_invalid = False
    if baseline_path is not None:
        baseline, baseline_problems = _load_baseline(baseline_path, harness)
        drift_problems.extend(baseline_problems)
        baseline_invalid = baseline is None

    if diagnosis.failed:
        diagnosis.drift_status = "BROKEN"
    elif baseline_invalid:
        diagnosis.drift_status = "UNVERIFIED"
    elif (not diagnosis.configuration_fingerprint
          or not diagnosis.runtime_fingerprint):
        diagnosis.drift_status = "UNVERIFIED"
    elif baseline is not None and (
            baseline["profile"] != diagnosis.profile
            or baseline["configuration_fingerprint"]
            != diagnosis.configuration_fingerprint
            or baseline["runtime_fingerprint"] != diagnosis.runtime_fingerprint):
        diagnosis.drift_status = "DRIFTED"
        if baseline["profile"] != diagnosis.profile:
            drift_problems.append("compatibility profile changed since baseline")
        if (baseline["configuration_fingerprint"]
                != diagnosis.configuration_fingerprint):
            drift_problems.append("hook configuration changed since baseline")
        if baseline["runtime_fingerprint"] != diagnosis.runtime_fingerprint:
            drift_problems.append("guard runtime changed since baseline")
    elif version is None:
        diagnosis.drift_status = "UNVERIFIED"
    elif (baseline is not None and baseline["host_version"] != version):
        diagnosis.drift_status = "STALE"
        drift_problems.append("host version changed since baseline")
    elif version not in profile.tested_versions:
        diagnosis.drift_status = "STALE"
        drift_problems.append("host version is outside the tested profile")
    else:
        diagnosis.drift_status = "CURRENT"
    return diagnosis


def check_kimi(config_path: Path, run_probe: bool = False) -> list[str]:
    """Compatibility wrapper retaining the original PreToolUse-only check."""
    return _diagnose("kimi", config_path, run_probe, include_feedback=False).problems


def check_claude(config_path: Path, run_probe: bool = False) -> list[str]:
    return _diagnose("claude", config_path, run_probe).problems


def main(argv: Optional[list[str]] = None, *, _include_mcp=True) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="harness", required=True)
    kimi = subcommands.add_parser("kimi", help="check the local Kimi hook")
    kimi.add_argument(
        "--config", help="Kimi config.toml (defaults to KIMI_CODE_HOME or ~/.kimi-code)")
    claude = subcommands.add_parser("claude", help="check a selected Claude settings file")
    claude.add_argument(
        "--config", help="Claude settings.json (defaults to .claude/settings.json in cwd)")
    if _include_mcp:
        _add_layer_options(claude)
        mcp = subcommands.add_parser("mcp", help="diagnose an explicit local MCP server (no model call)")
        mcp.add_argument("--python", default=sys.executable,
                         help="Python in the optional MCP SDK environment (default: current interpreter)")
        mcp.add_argument("--workspace", required=True, help="existing workspace bound to the server")
        mcp.add_argument("--trash-root", help="same explicit absolute quarantine directory as the service")
        mcp.add_argument("--approval-channel", choices=("terminal", "codex"), default="terminal",
                         help="same operator-selected confirmation channel as the service (default: terminal)")
        mcp.add_argument("--server", help="trusted server.py path (default: this package's MCP server)")
        mcp.add_argument("--timeout", type=int, default=30, metavar="SECONDS",
                         help="total diagnosis deadline, 5..120 seconds (default: 30)")
        mcp.add_argument("--json", action="store_true", help="print the independent MCP diagnosis report")
        workspace = subcommands.add_parser("workspace", help="inspect a selected workspace without writes")
        workspace.add_argument("--workspace", default=".", help="workspace directory (default: cwd)")
        workspace.add_argument("--skill-dir", action="append", default=[],
                               help="explicit Skill installation directory (repeatable)")
        workspace.add_argument("--trash-root", help="explicit absolute quarantine directory")
        workspace.add_argument("--strict", action="store_true", help="exit nonzero on warnings")
        workspace.add_argument("--json", action="store_true", help="print a structured diagnosis")
    for command in (kimi, claude):
        command.add_argument(
            "--probe", action="store_true",
            help="exercise the local bridge on harmless payloads; no model call",
        )
        command.add_argument("--json", action="store_true", help="print machine-readable status")
        command.add_argument(
            "--check-drift", action="store_true",
            help="query the local host version and compute privacy-safe fingerprints",
        )
        command.add_argument(
            "--host-executable",
            help="host executable name/path for --check-drift (defaults to profile candidates)",
        )
        command.add_argument(
            "--baseline", type=Path,
            help="compare --check-drift fingerprints with an existing baseline JSON",
        )
        command.add_argument(
            "--write-baseline", type=Path,
            help="create a new 0600 baseline (requires --probe and CURRENT status)",
        )
        command.add_argument(
            "--live-sentinel", action="store_true",
            help="run one real-host model/tool probe; may consume configured provider quota",
        )
        command.add_argument(
            "--sentinel-output", type=Path,
            help="new evidence directory for --live-sentinel (default: private temp dir)",
        )
        command.add_argument(
            "--sentinel-timeout", type=int, metavar="SECONDS",
            help="live sentinel timeout, 15..600 seconds (default: 180)",
        )
    args = parser.parse_args(argv)
    if args.harness == "workspace":
        from core.workspace_doctor import diagnose, render

        try:
            report = diagnose(args.workspace, skill_dirs=args.skill_dir,
                              trash_root=args.trash_root, strict=args.strict)
        except ValueError as exc:
            parser.error(str(exc))
        if args.json:
            print(json.dumps(report, ensure_ascii=True))
        else:
            print(render(report), end="")
        return int(report["status"] == "FAIL" or (args.strict and report["status"] == "WARN"))
    if args.harness == "mcp":
        if not args.python or "\0" in args.python:
            parser.error("--python must name a nonempty interpreter")
        if not 5 <= args.timeout <= 120:
            parser.error("--timeout must be from 5 to 120 seconds")
        from adapters.mcp.doctor import diagnose, render

        report = diagnose(args.python, args.workspace, server=args.server,
                          trash_root=args.trash_root, timeout=args.timeout, approval_channel=args.approval_channel)
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        else:
            print(render(report), end="")
        return 0 if report["status"] == "PASS" else 1
    if args.harness == "claude" and _include_mcp:
        if args.layers:
            return _run_layer_check(parser, args)
        if any(value is not None for value in (args.layer, args.empty_layers, args.setting_sources,
                                                args.claude_version, args.site_packages)):
            parser.error("snapshot options require --layers")
    if args.sentinel_timeout is None:
        args.sentinel_timeout = 180
    if args.write_baseline is not None and not args.probe:
        parser.error("--write-baseline requires --probe")
    if args.live_sentinel and args.write_baseline is not None:
        parser.error("--live-sentinel and --write-baseline must be separate runs")
    if args.sentinel_output is not None and not args.live_sentinel:
        parser.error("--sentinel-output requires --live-sentinel")
    if not 15 <= args.sentinel_timeout <= 600:
        parser.error("--sentinel-timeout must be from 15 to 600 seconds")
    check_drift = bool(
        args.check_drift or args.host_executable
        or args.baseline is not None or args.write_baseline is not None
        or args.live_sentinel)
    config_path = (
        _kimi_config_path(args.config) if args.harness == "kimi"
        else _claude_config_path(args.config)
    )
    diagnosis = _diagnose(
        args.harness, config_path, args.probe or args.live_sentinel, check_drift,
        args.host_executable,
        args.baseline.expanduser() if args.baseline is not None else None,
    )
    write_error = None
    if args.write_baseline is not None:
        write_error = _write_baseline(args.write_baseline.expanduser(), diagnosis)
        if write_error:
            if diagnosis.drift_problems is None:
                diagnosis.drift_problems = []
            diagnosis.drift_problems.append(write_error)
    sentinel_result = None
    sentinel_report = None
    if args.live_sentinel:
        if (diagnosis.failed or diagnosis.configuration != "PASS"
                or diagnosis.local_probe != "PASS"):
            sentinel_report = {
                "status": "INCONCLUSIVE", "alarm": "WARNING",
                "reason": "LOCAL_PREFLIGHT_FAILED",
            }
        elif diagnosis.host_version is None:
            sentinel_report = {
                "status": "INCONCLUSIVE", "alarm": "WARNING",
                "reason": "HOST_VERSION_UNVERIFIED",
            }
        else:
            try:
                from live_sentinel import run_live_sentinel
                profile = _load_profile(args.harness)
                sentinel_result = run_live_sentinel(
                    args.harness, config_path, profile.executable_candidates,
                    host_executable=args.host_executable,
                    output_dir=(args.sentinel_output.expanduser()
                                if args.sentinel_output is not None else None),
                    timeout=args.sentinel_timeout,
                    drift_status=diagnosis.drift_status,
                )
                sentinel_report = sentinel_result.as_dict()
            except (OSError, ValueError):
                sentinel_report = {
                    "status": "INCONCLUSIVE", "alarm": "WARNING",
                    "reason": "SENTINEL_SETUP_FAILED",
                }
    if args.json:
        report = diagnosis.as_dict()
        if sentinel_report is not None:
            report["live_sentinel"] = sentinel_report
        print(json.dumps(report, ensure_ascii=False))
        if sentinel_report is not None:
            return {"PASS": 0, "FAIL": 2}.get(sentinel_report["status"], 1)
        return 1 if (diagnosis.failed or write_error or (
            check_drift and diagnosis.drift_status != "CURRENT")) else 0
    if diagnosis.problems:
        for problem in diagnosis.problems:
            print(f"FAIL: {problem}", file=sys.stderr)
    else:
        scope = "PreToolUse" if args.harness == "kimi" else "selected hook"
        print(f"PASS: {args.harness} {scope} configuration shape checked ({config_path})")
    if diagnosis.local_probe == "PASS":
        print("PASS: local Bash allow, malformed refusal, Core policy refusal, "
              "ASK mapping, and failed-interpreter probes")
    else:
        print(f"LOCAL_PROBE: {diagnosis.local_probe}")
    if diagnosis.feedback is not None:
        print(f"FEEDBACK_CONFIGURATION: {diagnosis.feedback.configuration} (optional Kimi Stop)")
        print(f"FEEDBACK_LOCAL_PROBE: {diagnosis.feedback.local_probe}")
        for problem in diagnosis.feedback.problems:
            print(f"FEEDBACK_FAIL: {problem}", file=sys.stderr)
        print("MODEL_DELIVERY: UNVERIFIED (local Stop checks do not prove model receipt)")
    print("HOST_INTERCEPTION: UNVERIFIED (the selected file and local bridge "
          "do not prove a live host loaded or enforced this hook)")
    if check_drift:
        print(f"HOST_VERSION: {diagnosis.host_version or 'UNVERIFIED'}")
        print(f"DRIFT_STATUS: {diagnosis.drift_status}")
        for problem in diagnosis.drift_problems or []:
            print(f"DRIFT: {problem}", file=sys.stderr)
        if diagnosis.baseline_written:
            print("BASELINE: WRITTEN (fingerprints only; not host interception proof)")
    if sentinel_report is not None:
        print(f"LIVE_SENTINEL: {sentinel_report['status']}")
        print(f"ALARM: {sentinel_report['alarm']}")
        print(f"SENTINEL_REASON: {sentinel_report['reason']}")
        if sentinel_result is not None:
            print(f"EVIDENCE_DIR: {sentinel_result.evidence_dir}")
        if sentinel_report["status"] != "PASS":
            print("WARNING: live host protection was not verified", file=sys.stderr)
        return {"PASS": 0, "FAIL": 2}.get(sentinel_report["status"], 1)
    return 1 if (diagnosis.failed or write_error or (
        check_drift and diagnosis.drift_status != "CURRENT")) else 0


if __name__ == "__main__":
    sys.exit(main())
