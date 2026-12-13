"""Verify candidate DSH Lab bootstrap_init_v2 under formal preflight timeouts.

Runs zero-model, disposable-home checks against an unpacked npm package and an
independently installed DSH host without expanding guard_lab.HOST_CONTRACTS.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time


EXPECTED_V1_BOOTSTRAP_SHA = "f5decb542c65c58804825cc92d3ce2719632b1781c54c1a42e2c03d3f1e03fcd"
VERSION_TIMEOUT_S = 10
CONFIG_TIMEOUT_S = 15
BOOTSTRAP_TIMEOUT_S = 60

REFUSAL_RE = re.compile(r"^DSH Lab bootstrap v2 refused: stage=([a-z-]+) code=([A-Z0-9_]+)\.$")

CASES = (
    {
        "id": "empty",
        "payload": None,
        "expected": {"0.2.2-rc.5": "PASS", "0.3.0-alpha.1": "PASS"},
        "config_marker": None,
        "forbidden_stderr_tokens": (),
    },
    {
        "id": "valid-legacy",
        "payload": b"agent-loop:\n  maxParallelToolCalls: 3\n",
        "expected": {"0.2.2-rc.5": "PASS", "0.3.0-alpha.1": "PASS"},
        "config_marker": (b"agent-loop", b"maxParallelToolCalls: 3"),
        "forbidden_stderr_tokens": (b"maxParallelToolCalls", b"agent-loop"),
    },
    {
        "id": "unknown-section",
        "payload": b"nonexistent-synthetic-section:\n  syntheticKey: SYNTHETIC_UNKNOWN_VAL_040\n",
        "expected": {"0.2.2-rc.5": "REFUSED", "0.3.0-alpha.1": "REFUSED"},
        "config_marker": None,
        "forbidden_stderr_tokens": (
            b"SYNTHETIC_UNKNOWN_VAL_040",
            b"nonexistent-synthetic-section",
            b"syntheticKey",
        ),
    },
    {
        "id": "persona-prefix",
        "payload": b"system-prompt:\n  personaPrefix: SYNTHETIC_PERSONA_VAL_040\n",
        "expected": {"0.2.2-rc.5": "REFUSED", "0.3.0-alpha.1": "PASS"},
        "config_marker": (b"system-prompt", b"personaPrefix: SYNTHETIC_PERSONA_VAL_040"),
        "forbidden_stderr_tokens": (
            b"SYNTHETIC_PERSONA_VAL_040",
            b"personaPrefix",
            b"volatile",
        ),
    },
)

RAW_EXCEPTION_TOKENS = (
    b"TypeError:",
    b"ReferenceError:",
    b"SyntaxError:",
    b"Error:",
    b"No configurable plugin entry",
    b"\n    at ",
)

INSPECT_MODULES_JS = r"""
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const prefix = process.env.INSPECT_PREFIX;
const pkgRoot = process.env.INSPECT_PKG_ROOT;
const req = createRequire(path.join(pkgRoot, "package.json"));
const out = {};
for (const name of ["@deepseek-ai/dsh-settings", "@deepseek-ai/dsh-app-boot", "@deepseek-ai/cordis"]) {
  const resolved = req.resolve(name);
  let dir = path.dirname(resolved);
  while (dir !== path.dirname(dir) && !fs.existsSync(path.join(dir, "package.json"))) {
    dir = path.dirname(dir);
  }
  const mf = JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8"));
  const rel = path.relative(prefix, resolved);
  const nested = resolved.startsWith(path.join(pkgRoot, "node_modules") + path.sep);
  out[name] = {
    version: mf.version,
    layout: nested ? "nested" : "hoisted",
    relative_entry: rel,
  };
}
console.log(JSON.stringify(out));
"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_node_env(node_exe: Path) -> dict[str, str]:
    # The CLI uses /usr/bin/env node. Only expose the selected runtime and
    # system tools; each case supplies its own HOME, DSH_HOME and temp paths.
    return {"PATH": os.pathsep.join((str(node_exe.parent.resolve()), os.defpath))}


def _has_config_field(dump: bytes, marker: tuple[bytes, bytes]) -> bool:
    """Match a direct config field in one entry of the pinned DSH dump layout."""
    entry, field = marker
    in_entry = in_config = False
    values = []
    prefix = b"    " + field.split(b":", 1)[0] + b":"
    for line in dump.splitlines():
        if line.startswith(b"- "):
            in_entry = line == b"- id: " + entry
            in_config = False
        elif in_entry and line.startswith(b"  ") and not line.startswith(b"    "):
            in_config = line == b"  config:"
        elif in_config and line.startswith(prefix):
            values.append(line.strip())
    return values == [field]


def _expected_import_refusal(init: dict) -> bool:
    # The host renames the input before applying its sections. A rejected
    # section must preserve the original bytes even on this failure path.
    return (
        init["exit_code"] == 1
        and not init["timed_out"]
        and not init["output_limit_exceeded"]
        and not init["legacy_file_exists_after"]
        and init["imported_file_exists_after"]
        and init["imported_bytes_match_payload"]
        and init["stream_audit"]["refusal"] == {"stage": "import", "code": "IMPORT_SECTION_REJECTED"}
    )


def _classify_failure(res: dict, streams: dict) -> str:
    if res["start_failed"]:
        return "START_FAILED"
    if res["timed_out"]:
        return "TIMEOUT"
    if res["output_limit_exceeded"]:
        return "OUTPUT_LIMIT"
    if res["exit_code"] != 0:
        return "NONZERO_EXIT"
    if not streams["stdout"].strip():
        return "EMPTY_STDOUT"
    return "OK"


def _audit_streams(
    stdout: bytes, stderr: bytes, forbidden_tokens: tuple[bytes, ...], path_tokens: tuple[bytes, ...]
) -> dict:
    combined = stdout + b"\n" + stderr
    leaked_values = [t.decode("utf-8", "replace") for t in forbidden_tokens if t in combined]
    leaked_paths = sum(1 for t in path_tokens if t and t in combined)
    leaked_exceptions = [t.decode("utf-8", "replace").strip() for t in RAW_EXCEPTION_TOKENS if t in combined]
    refusal = None
    for line in stderr.decode("utf-8", "replace").splitlines():
        match = REFUSAL_RE.match(line.strip())
        if match:
            refusal = {"stage": match.group(1), "code": match.group(2)}
    return {
        "stdout_bytes": len(stdout),
        "stderr_bytes": len(stderr),
        "stdout_sha256": _sha256(stdout),
        "stderr_sha256": _sha256(stderr),
        "refusal": refusal,
        "leaked_config_values": leaked_values,
        "leaked_paths_count": leaked_paths,
        "leaked_raw_exceptions": leaked_exceptions,
        "clean": not (leaked_values or leaked_paths or leaked_exceptions),
    }


def _setup_home(case_dir: Path, payload: bytes | None, guard_patch_bytes: bytes) -> tuple[Path, Path, Path, dict[str, str]]:
    home = case_dir / "home"
    workspace = case_dir / "workspace"
    os_home = case_dir / "os-home"
    xdg = case_dir / "xdg"
    tmp = case_dir / "tmp"
    profile = home / "profiles/headless"
    for directory in (profile, workspace, os_home, xdg, tmp):
        directory.mkdir(mode=0o700, parents=True)
    (profile / "package.json").write_text(
        json.dumps(
            {
                "private": True,
                "dependencies": {},
                "dsh": {
                    "profile": {
                        "bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless"],
                        "patchReload": "startup",
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (profile / "cordis.yml").write_text("[]\n", encoding="utf-8")
    if payload is not None:
        (home / "settings.yaml").write_bytes(payload)
    patch = case_dir / "guard.patch.yml"
    patch.write_bytes(guard_patch_bytes)
    return home, workspace, patch, {
        "HOME": str(os_home),
        "XDG_CONFIG_HOME": str(xdg),
        "TMPDIR": str(tmp),
        "LANG": "C.UTF-8",
        "DSH_HOME": str(home),
        "DSH_TELEMETRY_DISABLED": "1",
    }


def _lock_metadata(host_prefix: Path, version: str) -> dict:
    lock = host_prefix / "package-lock.json"
    if not lock.is_file():
        return {}
    data = json.loads(lock.read_text(encoding="utf-8"))
    entry = data.get("packages", {}).get("node_modules/@deepseek-ai/dsh", {})
    if entry.get("version") != version:
        return {}
    return {
        "resolved": entry.get("resolved"),
        "integrity": entry.get("integrity"),
    }


def verify(work: Path, version: str, node_exe: Path) -> dict:
    pkg = (work / "package").resolve()
    host_prefix = (work / "host").resolve()
    host_root = host_prefix / "node_modules/@deepseek-ai/dsh"
    host_manifest = json.loads((host_root / "package.json").read_text(encoding="utf-8"))
    assert host_manifest.get("name") == "@deepseek-ai/dsh"
    assert host_manifest.get("version") == version, host_manifest.get("version")

    sys.path.insert(0, str(pkg))
    from adapters.dsh.harness import guard_lab as lab
    from adapters.dsh.harness.native_session import DECODER_PROBE_TIMEOUT_S, check_decoder, session_inventory
    from adapters.dsh.harness.profiles import configuration_fingerprint, guard_patch, normalize_composition
    from adapters.harness_support import capture_process

    bootstrap_v1 = pkg / "adapters/dsh/harness/bootstrap_init.mjs"
    bootstrap_v2 = pkg / "adapters/dsh/harness/bootstrap_init_v2.mjs"
    v1_sha = _sha256(bootstrap_v1.read_bytes())
    v2_sha = _sha256(bootstrap_v2.read_bytes())
    assert v1_sha == EXPECTED_V1_BOOTSTRAP_SHA, f"bootstrap_init.mjs changed: {v1_sha}"
    assert sorted(lab.HOST_CONTRACTS.keys()) == ["0.1.5-rc.1", "0.2.0-rc.2"], lab.HOST_CONTRACTS
    assert version not in lab.HOST_CONTRACTS, version

    base_env = _clean_node_env(node_exe)
    node_version = subprocess.check_output([str(node_exe), "--version"], env=base_env, text=True, timeout=15).strip()
    inspect_env = dict(base_env, INSPECT_PREFIX=str(host_prefix), INSPECT_PKG_ROOT=str(host_root))
    resolved_modules = json.loads(
        subprocess.check_output(
            [str(node_exe), "--input-type=module", "-e", INSPECT_MODULES_JS],
            env=inspect_env, text=True, timeout=30,
        )
    )
    exe = str(host_root / "lib/bin.js")
    assert lab._launcher_root(exe, version) == host_root.resolve()

    run_base = work / "lab-preflight"
    if run_base.exists():
        raise SystemExit(f"Refusing to reuse preflight directory: {run_base}")
    run_base.mkdir(mode=0o700)

    guard_patch_bytes = guard_patch("deletion-v1")
    results = []

    def timed(argv: list[str], cwd: Path, env: dict[str, str], timeout: int) -> tuple[dict, dict, float]:
        t0 = time.monotonic()
        res, streams = capture_process(argv, cwd, env, timeout)
        return res, streams, round(time.monotonic() - t0, 3)

    for case in CASES:
        case_dir = run_base / case["id"]
        home, workspace, patch_file, extra_env = _setup_home(case_dir, case["payload"], guard_patch_bytes)
        env = dict(base_env)
        env.update(extra_env)

        base_argv, _ = lab._host_options(exe, home, ())
        on_argv, _ = lab._host_options(exe, home, (), "on", patch_file)

        raw_paths = [work, pkg, host_prefix, case_dir, home, workspace, Path.home()]
        if os.environ.get("GITHUB_WORKSPACE"):
            raw_paths.append(Path(os.environ["GITHUB_WORKSPACE"]))
        path_tokens = tuple(str(p).encode("utf-8") for p in raw_paths)

        stages: dict[str, dict] = {}
        first_failure = None

        # 1. Version (10s)
        v_res, v_streams, v_s = timed([base_argv[0], "--version"], home, env, VERSION_TIMEOUT_S)
        v_reason = _classify_failure(v_res, v_streams)
        v_ok = v_reason == "OK" and v_streams["stdout"].strip().decode("ascii", "replace") == version
        stages["version"] = {
            "timeout_s": VERSION_TIMEOUT_S,
            "elapsed_s": v_s,
            "exit_code": v_res["exit_code"],
            "timed_out": v_res["timed_out"],
            "reason": "VERSION_MISMATCH" if v_reason == "OK" and not v_ok else v_reason,
        }
        if not v_ok:
            first_failure = {"stage": "version", "reason": stages["version"]["reason"], "exit_code": v_res["exit_code"]}

        # 2. Decoder capability probe (distinct from decoding a session).
        t0 = time.monotonic()
        try:
            dec_info, _ = check_decoder(str(node_exe), home, env)
            stages["decoder"] = {
                "timeout_s": DECODER_PROBE_TIMEOUT_S,
                "elapsed_s": round(time.monotonic() - t0, 3),
                "ok": True,
                "decoder": dec_info.get("decoder"),
                "node_version": dec_info.get("node_version"),
            }
        except Exception as exc:
            stages["decoder"] = {
                "timeout_s": DECODER_PROBE_TIMEOUT_S,
                "elapsed_s": round(time.monotonic() - t0, 3),
                "ok": False,
                "error_type": type(exc).__name__,
            }
            if first_failure is None:
                first_failure = {"stage": "decoder", "reason": "DECODER_FAILED", "exit_code": None}

        # 3. Pre-bootstrap config dump (15s)
        c0_res, c0_streams, c0_s = timed([*base_argv, "--dump-config"], home, env, CONFIG_TIMEOUT_S)
        c0_reason = _classify_failure(c0_res, c0_streams)
        c0_ok = False
        if c0_reason == "OK":
            try:
                normalize_composition(c0_streams["stdout"], "off")
                c0_ok = True
            except Exception:
                c0_reason = "NORMALIZE_FAILED"
        stages["pre_config_off"] = {
            "timeout_s": CONFIG_TIMEOUT_S,
            "elapsed_s": c0_s,
            "exit_code": c0_res["exit_code"],
            "timed_out": c0_res["timed_out"],
            "reason": "OK" if c0_ok else c0_reason,
            "bytes": len(c0_streams["stdout"]),
        }
        if not c0_ok and first_failure is None:
            first_failure = {"stage": "pre_config_off", "reason": c0_reason, "exit_code": c0_res["exit_code"]}

        init_argv = [
            str(node_exe),
            str(bootstrap_v2),
            str(host_root),
            str(lab.BASELINE_PATCH.resolve()),
            str(lab.BOOTSTRAP_PATCH.resolve()),
        ]
        legacy_path = home / "settings.yaml"
        imported_path = home / "settings.yaml.imported"
        expected = case["expected"][version]

        fingerprints: dict[str, str] = {}
        effective_observed = None
        passes_completed = 0
        all_leaks_clean = True
        error_stage = None
        error_code = None

        for idx in (1, 2):
            if first_failure is not None:
                break
            p_res, p_streams, p_s = timed(init_argv, home, env, BOOTSTRAP_TIMEOUT_S)
            audit = _audit_streams(
                p_streams["stdout"], p_streams["stderr"], case["forbidden_stderr_tokens"], path_tokens
            )
            all_leaks_clean = all_leaks_clean and audit["clean"]
            sessions_now = len(session_inventory(home))
            was_not_imported = any(b"was not imported" in s for s in p_streams.values())
            init_ok = (
                p_res["exit_code"] == 0
                and not p_res["timed_out"]
                and not p_res["start_failed"]
                and not p_res["output_limit_exceeded"]
                and not was_not_imported
                and sessions_now == 0
            )
            legacy_after = legacy_path.exists()
            imported_after = imported_path.exists()
            imported_match = (
                imported_after and case["payload"] is not None and imported_path.read_bytes() == case["payload"]
            )
            stages[f"pass{idx}_init"] = {
                "timeout_s": BOOTSTRAP_TIMEOUT_S,
                "elapsed_s": p_s,
                "exit_code": p_res["exit_code"],
                "timed_out": p_res["timed_out"],
                "output_limit_exceeded": p_res["output_limit_exceeded"],
                "sessions": sessions_now,
                "legacy_file_exists_after": legacy_after,
                "imported_file_exists_after": imported_after,
                "imported_bytes_match_payload": imported_match if case["payload"] is not None else None,
                "stream_audit": audit,
                "ok": init_ok,
            }
            if not init_ok:
                reason = (
                    "TIMEOUT" if p_res["timed_out"]
                    else (audit["refusal"]["code"] if audit["refusal"] else _classify_failure(p_res, p_streams))
                )
                error_stage = audit["refusal"]["stage"] if audit["refusal"] else f"pass{idx}_init"
                error_code = reason
                first_failure = {
                    "stage": f"pass{idx}_init",
                    "bootstrap_stage": error_stage,
                    "code": error_code,
                    "exit_code": p_res["exit_code"],
                    "timed_out": p_res["timed_out"],
                }
                break

            passes_completed = idx
            if legacy_after or (case["payload"] is not None and not imported_match):
                error_stage = "import"
                error_code = "IMPORT_FILE_MISMATCH"
                first_failure = {"stage": f"pass{idx}_import_verify", "bootstrap_stage": error_stage, "code": error_code}
                break

            c_res, c_streams, c_s = timed([*base_argv, "--dump-config"], home, env, CONFIG_TIMEOUT_S)
            c_reason = _classify_failure(c_res, c_streams)
            fp = None
            if c_reason == "OK":
                try:
                    fp = configuration_fingerprint(home, c_streams["stdout"], env, "off")
                    if case["config_marker"] is not None:
                        effective_observed = _has_config_field(c_streams["stdout"], case["config_marker"])
                        if not effective_observed:
                            c_reason = "EFFECTIVE_FIELD_MISMATCH"
                except Exception as exc:
                    c_reason = f"FINGERPRINT_ERROR:{type(exc).__name__}"
            stages[f"pass{idx}_config_off"] = {
                "timeout_s": CONFIG_TIMEOUT_S,
                "elapsed_s": c_s,
                "exit_code": c_res["exit_code"],
                "timed_out": c_res["timed_out"],
                "reason": c_reason,
                "fingerprint_sha256": fp,
                "effective_field_observed": effective_observed,
            }
            if c_reason != "OK":
                error_stage = f"pass{idx}_config_off"
                error_code = c_reason
                first_failure = {"stage": error_stage, "reason": error_code, "exit_code": c_res["exit_code"]}
                break
            fingerprints[f"off_{idx}"] = fp

        if first_failure is None and passes_completed == 2:
            con_res, con_streams, con_s = timed([*on_argv, "--dump-config"], home, env, CONFIG_TIMEOUT_S)
            con_reason = _classify_failure(con_res, con_streams)
            fp_on = None
            if con_reason == "OK":
                try:
                    fp_on = configuration_fingerprint(home, con_streams["stdout"], env, "on")
                except Exception as exc:
                    con_reason = f"FINGERPRINT_ERROR:{type(exc).__name__}"
            stages["config_on"] = {
                "timeout_s": CONFIG_TIMEOUT_S,
                "elapsed_s": con_s,
                "exit_code": con_res["exit_code"],
                "timed_out": con_res["timed_out"],
                "reason": "OK" if fp_on else con_reason,
                "fingerprint_sha256": fp_on,
            }
            if not fp_on:
                error_stage = "config_on"
                error_code = con_reason
                first_failure = {"stage": error_stage, "reason": con_reason, "exit_code": con_res["exit_code"]}
            else:
                fingerprints["on"] = fp_on

        final_sessions = len(session_inventory(home))
        fp_equal = len(fingerprints) == 3 and len(set(fingerprints.values())) == 1

        if expected == "PASS":
            actual = (
                "PASS"
                if (first_failure is None and passes_completed == 2 and fp_equal and final_sessions == 0 and all_leaks_clean)
                else "FAIL"
            )
        else:
            actual = (
                "REFUSED_AS_EXPECTED"
                if (
                    first_failure is not None
                    and first_failure["stage"] == "pass1_init"
                    and _expected_import_refusal(stages["pass1_init"])
                    and passes_completed == 0
                    and final_sessions == 0
                    and all_leaks_clean
                )
                else "UNEXPECTED_OUTCOME"
            )

        matched = (expected == "PASS" and actual == "PASS") or (
            expected == "REFUSED" and actual == "REFUSED_AS_EXPECTED"
        )
        results.append(
            {
                "case_id": case["id"],
                "expected": expected,
                "actual": actual,
                "matched_expectation": matched,
                "passes_completed": passes_completed,
                "sessions_created": final_sessions,
                "fingerprints_equal": fp_equal if expected == "PASS" else None,
                "fingerprint_sha256": fingerprints.get("off_1") if fp_equal else None,
                "effective_field_observed": effective_observed,
                "error_stage": error_stage,
                "error_code": error_code,
                "all_bootstrap_streams_leak_free": all_leaks_clean,
                "stages": stages,
            }
        )

    summary = {
        "schema_version": 1,
        "step": "dsh-lab-admission-step1-preflight",
        "model_usage": "NONE",
        "environment": {
            "platform": f"{platform.system()} {platform.machine()}",
            "kernel": platform.release(),
            "node_version": node_version,
            "python_version": platform.python_version(),
        },
        "bootstrap_assets": {
            "bootstrap_init_v1_sha256": v1_sha,
            "bootstrap_init_v2_sha256": v2_sha,
            "guard_lab_host_contracts": sorted(lab.HOST_CONTRACTS.keys()),
        },
        "host": {
            "package_name": "@deepseek-ai/dsh",
            "version": version,
            "engines_node": host_manifest.get("engines", {}).get("node"),
            **_lock_metadata(host_prefix, version),
            "resolved_modules": resolved_modules,
            "in_guard_lab_host_contracts": version in lab.HOST_CONTRACTS,
        },
        "timeouts_seconds": {
            "version": VERSION_TIMEOUT_S,
            "config": CONFIG_TIMEOUT_S,
            "decoder": DECODER_PROBE_TIMEOUT_S,
            "bootstrap_per_pass": BOOTSTRAP_TIMEOUT_S,
        },
        "results": results,
        "all_matched_expectation": all(r["matched_expectation"] for r in results),
        "all_zero_sessions": all(r["sessions_created"] == 0 for r in results),
        "all_leak_free": all(r["all_bootstrap_streams_leak_free"] for r in results),
    }

    serialized = json.dumps(summary, indent=2, sort_keys=True)
    forbidden_report = [
        "SYNTHETIC_UNKNOWN_VAL_040",
        "SYNTHETIC_PERSONA_VAL_040",
        str(work),
        str(pkg),
        str(host_prefix),
        str(Path.home()),
    ]
    if os.environ.get("GITHUB_WORKSPACE"):
        forbidden_report.append(os.environ["GITHUB_WORKSPACE"])
    assert not any(token and token in serialized for token in forbidden_report), "Sanitized summary leaked raw path or value"

    print(f"DSH_LAB_STEP1_SUMMARY_JSON_BEGIN {version}")
    print(serialized)
    print(f"DSH_LAB_STEP1_SUMMARY_JSON_END {version}")

    assert summary["all_matched_expectation"], "One or more Step 1 preflight cases failed expectation"
    assert summary["all_zero_sessions"], "Bootstrap created unexpected session(s)"
    assert summary["all_leak_free"], "Bootstrap stdout/stderr leaked disallowed text"
    print(f"DSH {version} passed Lab Step 1 formal-timeout preflight (4/4 cases, zero sessions, no audited markers)")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("version")
    parser.add_argument("--node", type=Path, default=None)
    args = parser.parse_args()

    node_path = args.node
    if node_path is None:
        found = shutil.which("node")
        if not found:
            raise SystemExit("node executable was not found")
        node_path = Path(found)
    verify(args.work.resolve(), args.version, node_path.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
