"""Static and isolated-workspace regressions for POSIX line-continuation hardening.

Separately exercises:
1. POSIX LF continuations (`\\` + `\\n`) across unquoted, double-quoted,
   single-quoted, escaped-backslash, mid-word, trailing, and nested shell forms.
2. Host-normalized input (CRLF normalized to LF before reaching the guard).
3. Raw CRLF (`\\` + `\\r\\n`), verified against local GNU Bash behavior when
   available rather than conflating CRLF with LF continuation.
4. Prefilter and Claude/Kimi adapter parity, including real quarantine target
   relocation for multiline `rm` commands.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Optional
import unittest

from core import classifier, exfil_bash, policy, redaction
from tests.helpers import RepoFixture, git_available


ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = ROOT / "skills/delete-guard/scripts/check.py"
CLAUDE_HOOK = ROOT / "adapters/claude/pre_tool_use.py"
KIMI_HOOK = ROOT / "adapters/kimi-code/pre_tool_use.py"


def _bash_version() -> Optional[tuple[int, int]]:
    if os.name != "posix" or not shutil.which("bash"):
        return None
    proc = subprocess.run(
        ["bash", "-c", 'printf "%s.%s" "${BASH_VERSINFO[0]}" "${BASH_VERSINFO[1]}"'],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return None
    parts = proc.stdout.strip().split(".")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    return (int(parts[0]), int(parts[1]))


def _detect_utf8_locale() -> Optional[str]:
    if os.name != "posix" or not shutil.which("locale"):
        return None
    candidates: list[str] = ["C.UTF-8", "en_US.UTF-8"]
    for key in ("LC_ALL", "LC_CTYPE", "LANG"):
        val = os.environ.get(key, "").strip()
        if val and val not in candidates:
            candidates.append(val)
    for cand in candidates:
        proc = subprocess.run(
            ["locale", "charmap"],
            env=dict(os.environ, LC_ALL=cand),
            capture_output=True,
            text=True,
            timeout=15,
        )
        if (
            proc.returncode == 0
            and not proc.stderr.strip()
            and proc.stdout.strip().upper() in ("UTF-8", "UTF8")
        ):
            return cand
    return None


def decide_delete(cmd: str, workspace: str) -> tuple[list[classifier.OpSpec], policy.Verdict]:
    ctx = policy.PolicyContext(
        workspace=workspace,
        trash_root=os.path.join(workspace, ".agent-trash"),
        base_dir=workspace,
    )
    ops, err = classifier.classify_command(cmd, dialect="posix")
    if err:
        return ops, policy.Verdict(
            policy.DECISION_BLOCK,
            policy.CODE_BLOCK_UNDETERMINABLE_EFFECT,
            reasons=[err],
        )
    if not ops:
        return ops, policy.Verdict(policy.DECISION_ALLOW, policy.CODE_ALLOW_NOOP)
    return ops, policy.worst(policy.decide_ops(ops, ctx))


class PosixLineContinuationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ag-lf-cont-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        (self.ws / "build").mkdir()
        (self.ws / "build" / "artifact.txt").write_text("payload\n", encoding="utf-8")
        (self.ws / "target.txt").write_text("sample\n", encoding="utf-8")

    def test_lf_continuations_match_posix_shell_for_force_push_and_delete_targets(self) -> None:
        # 1. Multiline git push force forms
        for cmd in (
            "git \\\npush -uf origin main",
            "git push \\\n-uf origin main",
            "git \\\n  push \\\n  -uf origin main",
            "gi\\\nt push -uf origin main",
            "git pu\\\nsh -uf origin main",
        ):
            with self.subTest(force_push=cmd):
                self.assertTrue(classifier.matches_destructive_prefilter(cmd), cmd)
                _ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_BLOCK)
                self.assertEqual(verdict.code, policy.CODE_BLOCK_FORCE_PUSH)

        # Direct regex check for subcommand separated by LF continuation
        self.assertIsNotNone(
            classifier.DESTRUCTIVE_PREFILTER_RE.search("git \\\npush -uf origin main")
        )
        self.assertIsNotNone(
            classifier.DESTRUCTIVE_PREFILTER_RE.search("find . \\\n-delete")
        )

        # 2. Multiline rm resolves exact real target (no leading newline or empty token)
        for cmd in (
            "rm -rf \\\nbuild",
            "rm -rf \\\n   build",
            "rm -rf bu\\\nild",
            "r\\\nm -rf build",
            'rm -rf "bu\\\nild"',
            "rm -rf build \\\n",
            "rm -rf build \\\n; echo done",
            "\\\nrm -rf build",
            "echo ok\\\\\nrm -rf build",
        ):
            with self.subTest(rm_cmd=cmd):
                self.assertTrue(classifier.matches_destructive_prefilter(cmd), cmd)
                ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_RELOCATE, cmd)
                self.assertEqual(len(ops), 1, ops)
                self.assertEqual(ops[0].targets, ["build"], cmd)

        # 3. Single quotes keep backslash-LF literal (no continuation)
        sq_ops, sq_verdict = decide_delete("rm -rf 'bu\\\nild'", str(self.ws))
        self.assertEqual(sq_ops[0].targets, ["bu\\\nild"])
        self.assertEqual(sq_verdict.decision, policy.DECISION_ALLOW)
        self.assertEqual(sq_verdict.code, policy.CODE_ALLOW_NOOP)

        # 4. Double-quoted escaped backslash before LF keeps literal backslash + LF
        dq_esc_ops, _ = decide_delete('rm -rf "a\\\\\nb"', str(self.ws))
        self.assertEqual(dq_esc_ops[0].targets, ["a\\\nb"])

        # 5. Indirect shell execution, substitution, and find -delete with LF continuation
        for cmd in (
            "find . \\\n-delete",
            "bash -c 'git \\\npush -uf origin main'",
            'bash -c "r\\\nm -rf build"',
            "echo $(git \\\npush -uf origin main)",
            "printf 'r\\\nm -rf build' | sh",
        ):
            with self.subTest(indirect=cmd):
                self.assertTrue(classifier.matches_destructive_prefilter(cmd), cmd)
                _ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_BLOCK)
                self.assertEqual(verdict.code, policy.CODE_BLOCK_UNDETERMINABLE_EFFECT)

        # 6. Trailing bare backslash at EOF still fails closed
        for bad in ("rm target.txt\\", "rm -rf build \\\n\\", 'rm -rf "target.txt"\\'):
            with self.subTest(trailing_escape=bad):
                with self.assertRaises(ValueError):
                    classifier._posix_lex(bad)
                _ops, verdict = decide_delete(bad, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_BLOCK)
                self.assertEqual(verdict.code, policy.CODE_BLOCK_UNDETERMINABLE_EFFECT)

        # 7. Benign multiline commands remain fast-path ALLOW_NOOP
        for benign in (
            "echo hello \\\nworld",
            "git status \\\n--short",
            "pytest \\\n-q",
            "git status\necho push",
        ):
            with self.subTest(benign=benign):
                self.assertFalse(classifier.matches_destructive_prefilter(benign), benign)
                _ops, verdict = decide_delete(benign, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_ALLOW)
                self.assertEqual(verdict.code, policy.CODE_ALLOW_NOOP)

    def test_host_normalized_crlf_matches_lf_continuation_semantics(self) -> None:
        # Hosts that normalize CRLF -> LF before invoking the guard and Bash
        # produce LF continuations; track this denominator separately from raw CRLF.
        raw_git = "git \\\r\npush -uf origin main"
        norm_git = raw_git.replace("\r\n", "\n")
        self.assertTrue(classifier.matches_destructive_prefilter(norm_git))
        _ops, v_git = decide_delete(norm_git, str(self.ws))
        self.assertEqual((v_git.decision, v_git.code), (policy.DECISION_BLOCK, policy.CODE_BLOCK_FORCE_PUSH))

        raw_rm = "rm -rf \\\r\nbuild"
        norm_rm = raw_rm.replace("\r\n", "\n")
        self.assertTrue(classifier.matches_destructive_prefilter(norm_rm))
        ops_rm, v_rm = decide_delete(norm_rm, str(self.ws))
        self.assertEqual(v_rm.decision, policy.DECISION_RELOCATE)
        self.assertEqual(ops_rm[0].targets, ["build"])

    def test_raw_crlf_matches_posix_bash_escaping_without_merging_lines(self) -> None:
        # In POSIX/GNU Bash on Linux, raw `\` + `\r\n` escapes `\r` and leaves `\n`
        # as a command separator when unquoted, and preserves `\\\r\n` literally in
        # quotes. Keep raw CRLF distinct from LF continuation.
        unquoted = classifier._posix_tokens("git \\\r\npush -uf origin main")
        self.assertEqual(unquoted, ["git", "\r", "\n", "push", "-uf", "origin", "main"])

        mid_word = classifier._posix_tokens("rm -rf bu\\\r\nild")
        self.assertEqual(mid_word, ["rm", "-rf", "bu\r", "\n", "ild"])

        dq = classifier._posix_tokens('rm -rf "bu\\\r\nild"')
        self.assertEqual(dq, ["rm", "-rf", "bu\\\r\nild"])

        sq = classifier._posix_tokens("rm -rf 'bu\\\r\nild'")
        self.assertEqual(sq, ["rm", "-rf", "bu\\\r\nild"])

        # Cross-check against local GNU Bash on POSIX when available (inert printf only).
        if os.name == "posix" and shutil.which("bash"):
            probe = (
                'f() { printf "<%s>" "$@"; printf "|"; }\n'
                'f a \\\nb\n'
                'f "bu\\\nild"\n'
                'f "bu\\\r\nild"\n'
            )
            proc = subprocess.run(
                ["bash"], input=probe.encode("utf-8"), capture_output=True, timeout=15
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                proc.stdout.decode("utf-8"),
                "<a><b>|<build>|<bu\\\r\nild>|",
            )


@unittest.skipUnless(git_available(), "git required")
class LineContinuationAdapterAndEnforceTests(RepoFixture):
    def _hook(self, hook_path: Path, command: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_GUARD_")}
        env["AGENT_GUARD_WORKSPACE"] = self.root
        payload = json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "cwd": self.root,
            "tool_input": {"command": command},
        })
        return subprocess.run(
            [sys.executable, "-B", str(hook_path)],
            cwd=self.root,
            input=payload,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_claude_and_kimi_hooks_block_multiline_force_push_and_relocate_real_target(self) -> None:
        for hook in (CLAUDE_HOOK, KIMI_HOOK):
            for cmd in (
                "git \\\npush -uf origin main",
                "gi\\\nt push -uf origin main",
                "rm -rf target.txt\\",
            ):
                with self.subTest(hook=hook.parent.name, cmd=cmd):
                    proc = self._hook(hook, cmd)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

            # Multiline `rm` via real hook enforces quarantine on the actual file
            sample = Path(self.write("multi_target.txt", "synthetic payload"))
            relocate = self._hook(hook, "rm -f \\\n  multi_target.txt")
            self.assertEqual(relocate.returncode, 0, relocate.stdout + relocate.stderr)
            self.assertIn("RELOCATE_PATHS", relocate.stdout)
            self.assertFalse(sample.exists())
            trash_files = list(Path(self.root, ".agent-trash").rglob("multi_target.txt"))
            self.assertTrue(trash_files, "expected relocated copy in quarantine")
            self.assertEqual(trash_files[0].read_text(encoding="utf-8"), "synthetic payload")

            # Split-verb `r\\\nm` also reaches Core and relocates the real file
            split_sample = Path(self.write("split_target.txt", "split payload"))
            split_rel = self._hook(hook, "r\\\nm -f split_target.txt")
            self.assertEqual(split_rel.returncode, 0, split_rel.stdout + split_rel.stderr)
            self.assertIn("RELOCATE_PATHS", split_rel.stdout)
            self.assertFalse(split_sample.exists())

            # Benign multiline command stays silent fast-path allow
            benign = self._hook(hook, "echo hello \\\nworld")
            self.assertEqual((benign.returncode, benign.stdout, benign.stderr), (0, "", ""))

    def test_command_head_brace_expansions_reach_core_and_block_on_claude_and_kimi(self) -> None:
        head_brace_cases = (
            "{r,l}m -rf build",
            "r{m,mdir} build",
            "{fi,fi}nd . -name '*.log' -delete",
            "gi{t,t} push -uf origin main",
            "r{m..n} -rf build",
        )
        for cmd in head_brace_cases:
            with self.subTest(prefilter=cmd):
                self.assertTrue(classifier.matches_destructive_prefilter(cmd), cmd)
                _ops, verdict = decide_delete(cmd, self.root)
                self.assertEqual(verdict.decision, policy.DECISION_BLOCK, cmd)
                self.assertEqual(verdict.code, policy.CODE_BLOCK_UNDETERMINABLE_EFFECT, cmd)

        # Unquoted argument brace expansion enters Core and stays ALLOW_NOOP.
        self.assertTrue(classifier.matches_destructive_prefilter("echo {1,2}"))
        self.assertTrue(classifier.matches_destructive_prefilter("echo {1..9}"))
        _ops, echo_verdict = decide_delete("echo {1,2}", self.root)
        self.assertEqual((echo_verdict.decision, echo_verdict.code), (policy.DECISION_ALLOW, policy.CODE_ALLOW_NOOP))

        # Quoted, escaped, parameter-expansion, and group-command braces stay on fast path.
        for fast_path_cmd in (
            "echo '{1,2}'",
            'echo "{1,2}"',
            "echo $'build{1,2}'",
            r"echo \{1,2\}",
            "echo ${FOO:-a,b}",
            "{ echo a; echo b; }",
        ):
            with self.subTest(fast_path=fast_path_cmd):
                self.assertFalse(classifier.matches_destructive_prefilter(fast_path_cmd), fast_path_cmd)

        for hook in (CLAUDE_HOOK, KIMI_HOOK):
            for cmd in head_brace_cases:
                with self.subTest(hook=hook.parent.name, cmd=cmd):
                    proc = self._hook(hook, cmd)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                    self.assertIn("BLOCK_UNDETERMINABLE_EFFECT", proc.stderr)
            benign_brace = self._hook(hook, "echo {1,2}")
            self.assertEqual((benign_brace.returncode, benign_brace.stdout, benign_brace.stderr), (0, "", ""))

    def test_ansi_c_literal_brace_relocates_and_concat_dotenv_template_parity_on_hooks(self) -> None:
        dotenv = "." + "env"
        for hook in (CLAUDE_HOOK, KIMI_HOOK):
            literal = Path(self.write("build{1,2}/item.txt", "literal-payload")).parent
            rel = self._hook(hook, "rm -rf $'build{1,2}'")
            self.assertEqual(rel.returncode, 0, rel.stdout + rel.stderr)
            self.assertIn("RELOCATE_TREE", rel.stdout)
            self.assertFalse(literal.exists())

            utf8_path = Path(self.write("中.txt", "utf8-hook-payload"))
            utf8_rel = self._hook(hook, r"rm -f $'\344\270\255.txt'")
            self.assertEqual(utf8_rel.returncode, 0, utf8_rel.stdout + utf8_rel.stderr)
            self.assertIn("RELOCATE_PATHS", utf8_rel.stdout)
            self.assertFalse(utf8_path.exists())
            utf8_copies = list(Path(self.root, ".agent-trash").rglob("中.txt"))
            self.assertTrue(utf8_copies, "expected relocated UTF-8 file in quarantine")
            self.assertEqual(utf8_copies[0].read_text(encoding="utf-8"), "utf8-hook-payload")

            bad_ansi = self._hook(hook, r"rm -f $'\377'")
            self.assertEqual(bad_ansi.returncode, 2, bad_ansi.stdout + bad_ansi.stderr)
            self.assertIn("BLOCK_UNDETERMINABLE_EFFECT", bad_ansi.stderr)

            # Locale-dependent Unicode escapes fail closed under both UTF-8 and C locales.
            utf8_loc = _detect_utf8_locale()
            hook_locales = (utf8_loc, "C") if utf8_loc else ("C.UTF-8", "C")
            for loc in hook_locales:
                for uni_cmd in (r"rm -f $'\u4e2d.txt'", r"rm -f $'\U00004e2d.txt'"):
                    with self.subTest(hook=hook.parent.name, locale=loc, cmd=uni_cmd):
                        env_loc = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_GUARD_")}
                        env_loc["AGENT_GUARD_WORKSPACE"] = self.root
                        env_loc["LC_ALL"] = loc
                        payload = json.dumps({
                            "hook_event_name": "PreToolUse",
                            "tool_name": "Bash",
                            "cwd": self.root,
                            "tool_input": {"command": uni_cmd},
                        })
                        proc = subprocess.run(
                            [sys.executable, "-B", str(hook)],
                            cwd=self.root,
                            input=payload,
                            env=env_loc,
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                        self.assertIn("BLOCK_UNDETERMINABLE_EFFECT", proc.stderr)

            # Significant trailing/leading spaces must quarantine the exact file
            # bytes and leave sibling similarly named files completely untouched.
            sibling = Path(self.write("note.txt", "keep-sibling"))
            trailing = Path(self.write("note.txt ", "trailing-space-body"))
            rel_tr = self._hook(hook, "rm -f $'note.txt '")
            self.assertEqual(rel_tr.returncode, 0, rel_tr.stdout + rel_tr.stderr)
            self.assertIn("RELOCATE_PATHS", rel_tr.stdout)
            self.assertFalse(trailing.exists())
            self.assertTrue(sibling.exists())
            self.assertEqual(sibling.read_text(encoding="utf-8"), "keep-sibling")
            tr_copies = list(Path(self.root, ".agent-trash").rglob("note.txt "))
            self.assertTrue(tr_copies, "expected exact trailing-space copy in quarantine")
            self.assertEqual(tr_copies[0].read_text(encoding="utf-8"), "trailing-space-body")

            leading = Path(self.write(" note.txt", "leading-space-body"))
            rel_ld = self._hook(hook, "rm -f ' note.txt'")
            self.assertEqual(rel_ld.returncode, 0, rel_ld.stdout + rel_ld.stderr)
            self.assertIn("RELOCATE_PATHS", rel_ld.stdout)
            self.assertFalse(leading.exists())
            self.assertTrue(sibling.exists())
            self.assertEqual(sibling.read_text(encoding="utf-8"), "keep-sibling")

            # ANSI-C and mixed-quote encoded command verbs must reach Core through Python prefilter.
            for verb_cmd, target_name in (
                ("r$'m' -f ansi_verb_a.txt", "ansi_verb_a.txt"),
                (r"$'\x72\x6d' -f ansi_verb_b.txt", "ansi_verb_b.txt"),
                (r"$'\162\155' -f ansi_verb_c.txt", "ansi_verb_c.txt"),
                ("$'r''m' -f mixed_verb_a.txt", "mixed_verb_a.txt"),
                ("'r'$'m' -f mixed_verb_b.txt", "mixed_verb_b.txt"),
                ('"r"$\'m\' -f mixed_verb_c.txt', "mixed_verb_c.txt"),
                ("r'm' -f mixed_verb_d.txt", "mixed_verb_d.txt"),
                (r"r\m -f mixed_verb_e.txt", "mixed_verb_e.txt"),
            ):
                sample = Path(self.write(target_name, "ansi-verb-payload"))
                res = self._hook(hook, verb_cmd)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("RELOCATE_PATHS", res.stdout)
                self.assertFalse(sample.exists())
            for blocked_ansi_cmd in (
                "$'gi't $'pu'sh -uf origin main",
                "$'g'\"i\"'t' $'pu'\"sh\" -uf origin main",
                "$'fi'nd . $'-delete'",
                "$'fi'\"n\"'d' . $'-del'\"ete\"",
                r"cmd $'\u4e2d'",
                r"cmd $'\377'",
            ):
                with self.subTest(hook=hook.parent.name, ansi_block=blocked_ansi_cmd):
                    res = self._hook(hook, blocked_ansi_cmd)
                    self.assertEqual(res.returncode, 2, res.stdout + res.stderr)

            # Exfil Bash hook parity for shell-concatenated dotenv template vs real store.
            env_exfil = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_GUARD_")}
            env_exfil["AGENT_GUARD_WORKSPACE"] = self.root
            env_exfil["AGENT_GUARD_EXFIL_BASH"] = "1"
            for cmd, expected_rc in (
                (f"cat {dotenv}''.example", 0),
                (f"cat {dotenv}''.local", 2),
                ("env -u PATH", 2),
                ("timeout 5 printenv", 2),
                ("env -u PATH pytest -q", 0),
                ("timeout 10 pytest -q", 0),
            ):
                with self.subTest(hook=hook.parent.name, exfil_cmd=cmd):
                    payload = json.dumps({
                        "hook_event_name": "PreToolUse",
                        "tool_name": "Bash",
                        "cwd": self.root,
                        "tool_input": {"command": cmd},
                    })
                    proc = subprocess.run(
                        [sys.executable, "-B", str(hook)],
                        cwd=self.root,
                        input=payload,
                        env=env_exfil,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, expected_rc, proc.stdout + proc.stderr)
                    if expected_rc == 2:
                        self.assertIn("BLOCK_SECRET_SOURCE_DUMP", proc.stderr)


class WholeEnvAndWrapperExfilTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ag-env-exfil-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()

    def test_unwrapped_env_and_wrapper_prefixed_env_dumps_block_without_echoing_values(self) -> None:
        canary = "synthetic_env_value_never_echo_9182"
        old = os.environ.get("SYNTHETIC_EXFIL_CHECK_VAR")
        os.environ["SYNTHETIC_EXFIL_CHECK_VAR"] = canary
        try:
            blocked_cmds = (
                "env -u PATH",
                "env --unset PATH",
                "env --unset=PATH",
                "env -u PATH -0",
                "env -0u PATH",
                "env -u PATH --",
                "env -- FOO=bar",
                "env -u PATH -- FOO=bar",
                "env -- FOO=bar BAR=baz",
                "env -- -x=1",
                "env -0 -- FOO=bar",
                "env -- FOO=bar printenv",
                "env -u PATH -- printenv",
                "env -u PATH > out.txt",
                "env -u PATH | head",
                "env FOO=bar",
                "en\\\nv -u PATH",
                "pri\\\nntenv",
                "timeout 5 pri\\\nntenv",
                "cat /proc/self/envi\\\nron",
                "timeout 5 printenv",
                "timeout -k 2 5 env -u PATH",
                "ionice -c 3 printenv",
                "sudo printenv",
                "sudo -u root env",
                "nice printenv",
                "nice -n 5 env -0",
                "stdbuf -oL printenv",
                "stdbuf -oL env -u PATH",
                "sudo nice -n 5 timeout 5 printenv -0",
                "bash -c 'timeout 5 printenv'",
            )
            for cmd in blocked_cmds:
                with self.subTest(blocked=cmd):
                    res = exfil_bash.assess(cmd, str(self.ws), audit=False)
                    self.assertEqual(res["decision"], policy.DECISION_BLOCK, cmd)
                    self.assertEqual(res["code"], policy.CODE_BLOCK_SECRET_SOURCE_DUMP, cmd)
                    self.assertEqual(res["rule_ids"], [redaction.RULE_SECRET_SOURCE], cmd)
                    msg = exfil_bash.refusal_message(res)
                    self.assertIn("BLOCK_SECRET_SOURCE_DUMP", msg)
                    self.assertNotIn(canary, json.dumps(res))
                    self.assertNotIn(canary, msg)

            allowed_cmds = (
                "env -u PATH pytest -q",
                "env --unset=PATH pytest -q",
                "env -- FOO=bar pytest -q",
                "env -u PATH -- FOO=bar pytest -q",
                "env -i -- FOO=bar",
                "env -- -u",
                "timeout 10 pytest -q",
                "ionice -c 3 pytest -q",
                "sudo pytest -q",
                "nice -n 5 pytest -q",
                "stdbuf -oL pytest -q",
                "timeout 5 printenv PATH",
                "sudo printenv HOME",
                "env -i",
                "env --help",
                "timeout --help",
                "command -v printenv",
            )
            for cmd in allowed_cmds:
                with self.subTest(allowed=cmd):
                    res = exfil_bash.assess(cmd, str(self.ws), audit=False)
                    self.assertEqual(res["decision"], policy.DECISION_ALLOW, cmd)
                    self.assertEqual(res["code"], policy.CODE_ALLOW_NOOP, cmd)
        finally:
            if old is None:
                os.environ.pop("SYNTHETIC_EXFIL_CHECK_VAR", None)
            else:
                os.environ["SYNTHETIC_EXFIL_CHECK_VAR"] = old

    def test_exfil_distinguishes_plain_data_heredocs_from_executed_shell_heredocs(self) -> None:
        # Plain operational instructions printed via heredoc (including fixed-script
        # shell wrappers that only read stdin as data) are data, not shell commands.
        plain_heredocs = (
            "cat <<'EOF'\nUsage notes:\nenv\nenv -u PATH\nprintenv\ntimeout 5 printenv\nset\nexport -p\nEOF",
            "tee README.local <<'EOF'\nDo not run printenv or env -u PATH in CI.\nprintenv\nEOF",
            "cat <<'EOF'\n$(printenv)\nEOF",
            "cat <<'EOF' | grep env\nenv -u PATH\nEOF",
            "bash -c 'cat' <<'EOF'\nUsage notes:\nenv -u PATH\nprintenv\nEOF",
            "bash -c 'cat\n' <<'EOF'\nUsage notes:\nenv -u PATH\nprintenv\nEOF",
            "sh -c 'grep env' <<'EOF'\nenv -u PATH\nEOF",
            "cat 'header\nline2' <<'EOF'\nUsage notes:\nenv -u PATH\nEOF",
            "cat <<'EOF' | bash -c 'cat'\nUsage notes:\nprintenv\nEOF",
            "bash script.sh <<'EOF'\nenv -u PATH\nEOF",
        )
        for cmd in plain_heredocs:
            with self.subTest(plain_heredoc=cmd):
                res = exfil_bash.assess(cmd, str(self.ws), audit=False)
                self.assertEqual(res["decision"], policy.DECISION_ALLOW, cmd)
                self.assertEqual(res["code"], policy.CODE_ALLOW_NOOP, cmd)

        # Synthetic token values in plain or fixed-script heredocs must still block.
        synth_token = "npm_" + "m2X0a8S9v6k31wqu4ZbLJ7cN5tHk52s7aE0r"
        for secret_heredoc in (
            f"cat <<'EOF'\nToken: {synth_token}\nEOF",
            f"bash -c 'cat' <<'EOF'\nToken: {synth_token}\nEOF",
        ):
            with self.subTest(secret_heredoc=secret_heredoc):
                secret_res = exfil_bash.assess(secret_heredoc, str(self.ws), audit=False)
                self.assertEqual(secret_res["decision"], policy.DECISION_BLOCK)
                self.assertEqual(secret_res["code"], policy.CODE_BLOCK_SECRET_EMISSION)
                self.assertNotIn(synth_token, json.dumps(secret_res))

        # Executed shell heredocs (including multi-line quoted command headers,
        # multi-stage pipelines, trailing pipes, and source /dev/stdin), -c
        # scripts that execute stdin, unquoted heredoc substitutions, multi-line
        # strings containing literal `<<EOF`, and unterminated heredocs all block.
        exec_heredocs = (
            "bash <<'EOF'\nenv -u PATH\nEOF",
            "bash -e <<'EOF'\nprintenv\nEOF",
            "bash -s 'arg1' <<'EOF'\nprintenv\nEOF",
            "bash -s 'arg1\nline2' <<'EOF'\nprintenv\nEOF",
            'bash -s "arg1\nline2" <<\'EOF\'\nenv -u PATH\nEOF',
            "bash -s $'arg1\\nline2' <<'EOF'\nprintenv\nEOF",
            "bash -s $'arg1\nline2' <<'EOF'\nprintenv\nEOF",
            'bash <<\'EOF\' -s "arg1\nline2"\nenv -u PATH\nEOF',
            "cat <<'EOF' | bash -s 'arg1\nline2'\nenv -u PATH\nEOF",
            "cat <<'EOF' | cat | bash\nenv -u PATH\nEOF",
            "cat <<'EOF' | { bash; }\nenv -u PATH\nEOF",
            "cat <<'EOF' |\nenv -u PATH\nEOF\nbash",
            "source /dev/stdin <<'EOF'\nenv -u PATH\nEOF",
            "bash /dev/stdin <<'EOF'\nenv -u PATH\nEOF",
            "bash -c 'sh' <<'EOF'\nenv -u PATH\nEOF",
            "bash -c 'echo ok\nsh' <<'EOF'\nenv -u PATH\nEOF",
            "bash -c 'eval \"$(cat)\"' <<'EOF'\nprintenv\nEOF",
            "bash -c 'printenv' <<'EOF'\nhello\nEOF",
            "sh <<EOF\ntimeout 5 printenv\nEOF",
            "sudo bash <<'EOF'\nprintenv\nEOF",
            "<<'EOF' bash\nprintenv\nEOF",
            "cat <<'EOF' | bash\nenv -u PATH\nEOF",
            "cat <<EOF\n$(printenv)\nEOF",
            "cat <<EOF\n`env -u PATH`\nEOF",
            "cat <<'EOF' && printenv\nhello\nEOF",
            "cat <<'EOF' \\\n  && printenv\nhello\nEOF",
            "cat <<'EOF'\nhello\nEOF\ntimeout 5 printenv",
            # Multi-line quote containing literal `<<EOF` must NEVER swallow trailing command.
            "printf '%s\\n' 'line 1\n<<EOF\nline 3'\nprintenv",
            'printf "%s\\n" "line 1\n<<EOF\nline 3"\nprintenv',
            # Real heredoc followed by multi-line quote with `<<FAKE` and trailing command.
            "cat <<'EOF'\nenv\nEOF\nprintf '%s\\n' 'a\n<<FAKE\nb'\nprintenv",
            # Unterminated heredoc (unconfirmed end delimiter) must NOT mask trailing text.
            "cat <<'EOF'\nhello\nprintenv",
        )
        for cmd in exec_heredocs:
            with self.subTest(exec_heredoc=cmd):
                res = exfil_bash.assess(cmd, str(self.ws), audit=False)
                self.assertEqual(res["decision"], policy.DECISION_BLOCK, cmd)
                self.assertEqual(res["code"], policy.CODE_BLOCK_SECRET_SOURCE_DUMP, cmd)

        # Single-line vs multi-line quoted header parity with inert Bash script:
        # both execute stdin in Bash and both are marked feeds_shell=True by partitioner.
        single_hdr = "bash -s 'arg1' <<'EOF'\nprintf 'FIXED_OK\\n'\nEOF\n"
        multi_hdr = "bash -s 'arg1\nline2' <<'EOF'\nprintf 'FIXED_OK\\n'\nEOF\n"
        after_hdr = "bash <<'EOF' -s 'arg1\nline2'\nprintf 'FIXED_OK\\n'\nEOF\n"
        for label, script in (
            ("single_line_arg", single_hdr),
            ("multi_line_arg_before_op", multi_hdr),
            ("multi_line_arg_after_op", after_hdr),
        ):
            with self.subTest(heredoc_header_parity=label):
                _stripped, hbodies = redaction._partition_bash_heredocs(script)
                self.assertEqual(len(hbodies), 1, label)
                self.assertTrue(hbodies[0][3], f"expected feeds_shell=True for {label}")
                if os.name == "posix" and shutil.which("bash"):
                    proc = subprocess.run(
                        ["bash"], input=script, text=True, capture_output=True, timeout=15
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stdout, "FIXED_OK\n", label)

        # Direct partition invariant + inert Bash cross-check: multi-line quoted `<<EOF`
        # preserves the trailing command verbatim in both Bash execution and Exfil input.
        quoted_script = "printf '%s\\n' 'line 1\n<<EOF\nline 3'\nprintf 'TAIL_OK\\n'\n"
        stripped, bodies = redaction._partition_bash_heredocs(quoted_script)
        self.assertEqual(bodies, [])
        self.assertIn("printf 'TAIL_OK\\n'", stripped)
        if os.name == "posix" and shutil.which("bash"):
            proc = subprocess.run(
                ["bash"], input=quoted_script, text=True, capture_output=True, timeout=15
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(proc.stdout.endswith("TAIL_OK\n"), proc.stdout)


class InlineInterpreterHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ag-inline-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()

    def test_supported_inline_interpreter_variants_block_and_controls_allow(self) -> None:
        blocked_cmds = (
            'python3 -c \'from os import remove as f; (f)("target.txt")\'',
            'python3 -c \'from os import remove as f; ((f))("target.txt")\'',
            'python3 -c \'import os as o; (o).remove("target.txt")\'',
            'python3 -c \'import os as o; o .remove("target.txt")\'',
            'python3 -c \'import os; (os).remove("target.txt")\'',
            'python3 -c \'import os; os .remove("target.txt")\'',
            'python3 -c \'from os import *; remove("target.txt")\'',
            'python3 -c \'from os import *; (remove)("target.txt")\'',
            'perl -e \'unlink"target.txt"\'',
            'perl -e \'rmdir "tmp"\'',
            'perl -e \'rmdir"tmp"\'',
            # Valid CommonJS template literal + chained require
            'node -e \'const {rmSync}=require(`fs`); rmSync("target.txt")\'',
            'node -e \'const {rm}=require(`fs`); rm("target.txt", () => {})\'',
            'node -e \'require(`fs`).rmSync("target.txt")\'',
            # Valid static ESM string literal + aliased parenthesized call
            'node --input-type=module -e \'import {rmSync} from "node:fs"; rmSync("target.txt")\'',
            'node --input-type=module -e \'import {rm} from "node:fs"; rm("target.txt", () => {})\'',
            'node --input-type=module -e \'import {rmSync as del} from "node:fs"; (del)("target.txt")\'',
            # Valid dynamic ESM import() with template literal
            'node --input-type=module -e \'const {rm}=await import(`node:fs/promises`); await rm("target.txt")\'',
            'node --input-type=module -e \'const {rmSync}=await import(`node:fs`); rmSync("target.txt")\'',
        )
        for cmd in blocked_cmds:
            with self.subTest(blocked=cmd):
                self.assertTrue(classifier.matches_destructive_prefilter(cmd), cmd)
                _ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_BLOCK, cmd)
                self.assertEqual(verdict.code, policy.CODE_BLOCK_UNDETERMINABLE_EFFECT, cmd)

        # Cross-check with Node `--check` (inert standard-library syntax only) that
        # static ESM template literals are invalid JS syntax and are not counted as
        # valid ESM forms, while CommonJS require(`...`), static ESM "...", and
        # dynamic import(`...`) are all valid Node syntax.
        if shutil.which("node"):
            syntax_checks = (
                (["node", "--check"], 'const {join}=require(`path`); join("a","b");', 0),
                (["node", "--input-type=module", "--check"], 'import {join} from "node:path"; join("a","b");', 0),
                (["node", "--input-type=module", "--check"], 'const {join}=await import(`node:path`); join("a","b");', 0),
                (["node", "--input-type=module", "--check"], 'import {join} from `node:path`; join("a","b");', 1),
            )
            for argv, src, expected_rc in syntax_checks:
                with self.subTest(node_syntax=src):
                    proc = subprocess.run(argv, input=src, text=True, capture_output=True, timeout=15)
                    self.assertEqual(proc.returncode, expected_rc, proc.stderr)

        allowed_cmds = (
            "python3 -c 'items=[1]; items.remove(1)'",
            "python3 -c 'from os import path; items=[1]; items.remove(1); print(path.join(\"a\", \"b\"))'",
            "python3 -c 'from os import *; items=[1]; items.remove(1)'",
            "python3 -c 'from os import remove as f; print(f)'",
            "python3 --help",
            "node --help",
            "perl -h",
            "perl -e 'print \"unlink target\\n\"'",
            "perl -e 'print \"rmdir tmp\\n\"'",
            "node -e 'console.log(`fs`)'",
        )
        for cmd in allowed_cmds:
            with self.subTest(allowed=cmd):
                _ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_ALLOW, cmd)
                self.assertEqual(verdict.code, policy.CODE_ALLOW_NOOP, cmd)


class TruncatedPemHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ag-pem-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()

    def test_cumulative_base64_shapes_and_partial_end_sanitize_cleanly(self) -> None:
        hdr = "-----BEGIN " + "PRIVATE KEY-----"
        hdr_dbl = "-----BEGIN  " + "PRIVATE KEY-----"
        b16 = "MIIEvgIBADANBgkq"
        b32 = "hkiG9w0BAQEFAASCBKYwggSiAgEAAoIB"
        b10a = "MIIEvgIBAD"
        b10b = "ANBgkqhkiG"
        b10c = "9w0BAQEFAA"
        short_tail = "Q1=="

        cases = (
            ("short_first_line_16_plus_32", f"{hdr}\n{b16}\n{b32}", (b16, b32)),
            ("three_short_lines_30", f"{hdr}\n{b10a}\n{b10b}\n{b10c}\n{short_tail}", (b10a, b10b, b10c, short_tail)),
            ("same_line_header_and_body", f"{hdr} {b16}{b32}", (b16, b32)),
            ("two_blank_lines_before_body", f"{hdr}\n\n\n{b32}\n{short_tail}", (b32, short_tail)),
            ("double_space_header", f"{hdr_dbl}\n{b32}\n{short_tail}", (b32, short_tail)),
            ("partial_end_en", f"{hdr}\n{b16}\n{b32}\n-----EN", (b16, b32, "-----EN")),
            ("partial_end_e_in_json", f'{{"k": "{hdr}\\n{b32}\\n-----E"}}'.replace("\\n", "\n"), (b32, "-----E")),
        )
        for label, payload, forbidden in cases:
            with self.subTest(case=label):
                scan = redaction.scan_text(payload, channel="file-write", workspace=str(self.ws))
                self.assertTrue(scan.scanned)
                self.assertEqual([s.rule_id for s in scan.spans], [redaction.RULE_PRIVATE_KEY_BLOCK])
                verdict = policy.worst(
                    policy.decide_spans(
                        scan.spans,
                        channel=policy.get_channel("file-write"),
                        workspace=str(self.ws),
                    )
                )
                self.assertEqual(verdict.decision, policy.DECISION_SANITIZE)
                plan = [redaction.plan_for_span(s) for s in scan.spans]
                sanitized = redaction.apply_plan(payload, plan)
                for fragment in forbidden:
                    self.assertNotIn(fragment, sanitized)
                self.assertNotIn(hdr, sanitized)
                self.assertNotIn(hdr_dbl, sanitized)
                rescan = redaction.scan_text(sanitized, channel="file-write", workspace=str(self.ws))
                self.assertEqual(rescan.spans, [], f"residue remained for {label}: {sanitized!r}")
                # Audit/safe representation never echoes raw key fragments.
                safe_dump = json.dumps([s.safe() for s in scan.spans])
                for fragment in forbidden:
                    self.assertNotIn(fragment, safe_dump)

        # Verify CLI check_span + sanitize + audit JSONL never echo any body fragment or partial END.
        check_span_script = ROOT / "skills/exfil-guard/scripts/check_span.py"
        sanitize_script = ROOT / "skills/exfil-guard/scripts/sanitize.py"
        cli_sample = f"{hdr_dbl}\n\n\n{b16}\n{b32}\n{short_tail}\n-----EN\n"
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_GUARD_")}
        env["AGENT_GUARD_WORKSPACE"] = str(self.ws)
        checked = subprocess.run(
            [sys.executable, "-B", str(check_span_script), "--channel", "file-write", "--audit", "--json"],
            input=cli_sample,
            cwd=str(self.ws),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        checked_json = json.loads(checked.stdout)
        self.assertEqual(checked_json["decision"], policy.DECISION_SANITIZE)
        self.assertEqual(checked_json["code"], policy.CODE_SANITIZE_SECRET_REDACT)
        for frag in (hdr_dbl, b16, b32, short_tail, "-----EN"):
            self.assertNotIn(frag, checked.stdout + checked.stderr)

        proc = subprocess.run(
            [sys.executable, "-B", str(sanitize_script), "--channel", "file-write", "--json"],
            input=cli_sample,
            cwd=str(self.ws),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["decision"], policy.DECISION_SANITIZE)
        sanitized_cli = report["text"]
        for frag in (hdr_dbl, b16, b32, short_tail, "-----EN"):
            self.assertNotIn(frag, sanitized_cli)
            self.assertNotIn(frag, proc.stdout)
            self.assertNotIn(frag, proc.stderr)
        rescan_cli = redaction.scan_text(sanitized_cli, channel="file-write", workspace=str(self.ws))
        self.assertEqual(rescan_cli.spans, [])
        audit_file = self.ws / ".agent-trash" / "audit.jsonl"
        self.assertTrue(audit_file.exists())
        audit_text = audit_file.read_text(encoding="utf-8")
        for frag in (hdr_dbl, b16, b32, short_tail, "-----EN"):
            self.assertNotIn(frag, audit_text)

        # Linear-time stress check: thousands of short Base64 lines must scan cleanly
        # without quadratic tail copying, leaving zero residue on rescan.
        many_short = f"{hdr}\n" + ("ABCD\n" * 4000) + f"{short_tail}\n-----EN"
        scan_many = redaction.scan_text(many_short, channel="file-write", workspace=str(self.ws))
        self.assertTrue(scan_many.scanned)
        self.assertEqual([s.rule_id for s in scan_many.spans], [redaction.RULE_PRIVATE_KEY_BLOCK])
        redacted_many = redaction.apply_plan(many_short, [redaction.plan_for_span(s) for s in scan_many.spans])
        self.assertEqual(redacted_many, redaction.REDACTED)
        self.assertEqual(redaction.scan_text(redacted_many, channel="file-write", workspace=str(self.ws)).spans, [])

        # Controls: header-only docs, <24-char snippet, and plain prose remain clean.
        controls = (
            f"PEM keys start with `{hdr}` and end with a matching trailer.",
            f"{hdr}\nThis is documentation prose explaining PEM format.",
            f"{hdr}\nSHORTBASE64",
            f"{hdr_dbl}\n",
            "Regular Base64 text without any private key header: " + b32,
        )
        for text in controls:
            with self.subTest(control=text):
                scan = redaction.scan_text(text, channel="file-write", workspace=str(self.ws))
                self.assertEqual(scan.spans, [], text)


class FalsePositiveControls037Tests(unittest.TestCase):
    """Separate denominator for the two known false-positive fixes and their protected controls."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ag-fp-ctrl-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()

    def test_ansi_c_quoted_literal_brace_path_relocates_while_unquoted_brace_blocks(self) -> None:
        literal_dir = self.ws / "build{1,2}"
        literal_dir.mkdir()
        (literal_dir / "item.txt").write_text("synthetic\n", encoding="utf-8")

        # ANSI-C $'...' matches ordinary single quotes as a literal path.
        for cmd in ("rm -rf $'build{1,2}'", "rm -rf 'build{1,2}'"):
            with self.subTest(literal=cmd):
                ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_RELOCATE, cmd)
                self.assertEqual(verdict.code, policy.CODE_RELOCATE_TREE, cmd)
                self.assertEqual(ops[0].targets, ["build{1,2}"], cmd)

        # Protected controls: unquoted braces, malformed ANSI-C quotes, and
        # locale-dependent Unicode escapes (\u / \U) all fail closed.
        for blocked in (
            "rm -rf build{1,2}",
            "rm -rf $'build'{1,2}",
            "rm -rf $'build{1,2}",
            "rm -rf $'\\377'",
            "rm -rf $'\\xff'",
            "rm -rf $'build\\x00x'",
            "rm -rf $'build\\0x'",
            "rm -rf $'build\\cM'",
            r"rm -f $'\u4e2d.txt'",
            r"rm -f $'\U00004e2d.txt'",
            r"rm -f $'\u0041.txt'",
        ):
            with self.subTest(control_block=blocked):
                _ops, verdict = decide_delete(blocked, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_BLOCK, blocked)
                self.assertEqual(verdict.code, policy.CODE_BLOCK_UNDETERMINABLE_EFFECT, blocked)

        # Prefilter parity for ANSI-C and mixed-quote encoded command heads vs benign fast path.
        for must_screen in (
            "r$'m' -rf build",
            r"$'\x72\x6d' -rf build",
            r"$'\162\155' -rf build",
            "$'r''m' -rf build",
            "'r'$'m' -rf build",
            '"r"$\'m\' -rf build',
            "r'm' -rf build",
            'r"m" -rf build',
            r"r\m -rf build",
            "$'gi't $'pu'sh -uf origin main",
            "$'g'\"i\"'t' $'pu'\"sh\" -uf origin main",
            "$'fi'nd . $'-delete'",
            "$'fi'\"n\"'d' . $'-del'\"ete\"",
            r"cmd $'\u4e2d'",
            r"cmd $'\377'",
        ):
            with self.subTest(ansi_prefilter_true=must_screen):
                self.assertTrue(classifier.matches_destructive_prefilter(must_screen), must_screen)
        for fast_path_ansi in (
            "echo $'hello world'",
            "echo $'hello' 'world'",
            'echo "don\'t break"',
            "echo 'it'\\''s ok'",
            "echo $'build{1,2}'",
            'echo "$\'\\x72\\x6d\'"',
        ):
            with self.subTest(ansi_prefilter_false=fast_path_ansi):
                self.assertFalse(classifier.matches_destructive_prefilter(fast_path_ansi), fast_path_ansi)

        # Preserve significant trailing/leading spaces in classify_paths while
        # retaining the explicit-API "empty path" refusal for absent blank inputs.
        (self.ws / "note.txt").write_text("plain\n", encoding="utf-8")
        (self.ws / "note.txt ").write_text("trailing\n", encoding="utf-8")
        (self.ws / " note.txt").write_text("leading\n", encoding="utf-8")
        tr_spec = classifier.classify_paths(["note.txt "], str(self.ws), str(self.ws), None)[0]
        ld_spec = classifier.classify_paths([" note.txt"], str(self.ws), str(self.ws), None)[0]
        self.assertEqual(tr_spec.resolved, os.path.join(str(self.ws), "note.txt "))
        self.assertEqual(ld_spec.resolved, os.path.join(str(self.ws), " note.txt"))
        self.assertTrue(tr_spec.exists)
        self.assertTrue(ld_spec.exists)
        empty_specs = classifier.classify_paths(["", "   "], str(self.ws), str(self.ws), None)
        self.assertEqual([s.error for s in empty_specs], ["empty path", "empty path"])

        # UTF-8 octal and hex ANSI-C escapes are locale-independent and match
        # exact Bash path bytes under both LC_ALL=C.UTF-8 and LC_ALL=C.
        utf8_file = self.ws / "中.txt"
        utf8_file.write_text("utf8-sample\n", encoding="utf-8")
        for cmd in (
            r"rm -f $'\344\270\255.txt'",
            r"rm -f $'\xe4\xb8\xad.txt'",
        ):
            with self.subTest(utf8_ansi_c=cmd):
                ops, verdict = decide_delete(cmd, str(self.ws))
                self.assertEqual(verdict.decision, policy.DECISION_RELOCATE, cmd)
                self.assertEqual(verdict.code, policy.CODE_RELOCATE_PATHS, cmd)
                self.assertEqual(ops[0].targets, ["中.txt"], cmd)
        if os.name == "posix" and shutil.which("bash"):
            utf8_loc = _detect_utf8_locale()
            bash_locales = (utf8_loc, "C") if utf8_loc else ("C",)
            for loc in bash_locales:
                env_loc = dict(os.environ, LC_ALL=loc)
                for expr, expected_bytes in (
                    (r"""printf '%s' $'\344\270\255.txt'""", "中.txt".encode("utf-8")),
                    (r"""printf '%s' $'\xe4\xb8\xad.txt'""", "中.txt".encode("utf-8")),
                    (r"""printf '%s' $'note.txt '""", b"note.txt "),
                ):
                    proc = subprocess.run(
                        ["bash", "-c", expr], env=env_loc, capture_output=True, timeout=15
                    )
                    self.assertEqual(proc.returncode, 0)
                    self.assertEqual(proc.stdout, expected_bytes, f"{loc}: {expr}")
            # Confirm Bash does not consistently decode \u4e2d to UTF-8 across
            # locales and Bash versions (e.g., LC_ALL=C or macOS Bash 3.2),
            # which is why Core fails closed on \u/\U escapes.
            p_c = subprocess.run(
                ["bash", "-c", r"""printf '%s' $'\u4e2d.txt'"""],
                env=dict(os.environ, LC_ALL="C"),
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(p_c.returncode, 0)
            self.assertNotEqual(p_c.stdout, "中.txt".encode("utf-8"))
            bash_ver = _bash_version()
            if bash_ver is not None and bash_ver >= (4, 2) and utf8_loc:
                p_utf8 = subprocess.run(
                    ["bash", "-c", r"""printf '%s' $'\u4e2d.txt'"""],
                    env=dict(os.environ, LC_ALL=utf8_loc),
                    capture_output=True,
                    timeout=15,
                )
                self.assertEqual(p_utf8.returncode, 0)
                self.assertEqual(p_utf8.stdout, "中.txt".encode("utf-8"))
                self.assertNotEqual(p_utf8.stdout, p_c.stdout)

    def test_shell_concatenated_exact_dotenv_template_allows_while_secret_variants_block(self) -> None:
        dotenv = "." + "env"
        ssh_key = "_".join(("id", "rsa"))
        pem_file = ".".join(("server", "pem"))
        for allowed in (
            f"cat {dotenv}''.example",
            f'cat {dotenv}"".sample',
            f"cat dir/{dotenv}''.template",
            f"cat $'{dotenv}.dist'",
        ):
            with self.subTest(template_allow=allowed):
                res = exfil_bash.assess(allowed, str(self.ws), audit=False)
                self.assertEqual(res["decision"], policy.DECISION_ALLOW, allowed)
                self.assertEqual(res["code"], policy.CODE_ALLOW_NOOP, allowed)

        for blocked in (
            f"cat {dotenv}''.local",
            f"cat {dotenv}''",
            f"cat {dotenv}''.example.local",
            f"cat {dotenv}''.example && cat {dotenv}",
            f"cat {dotenv}''.example && cat {ssh_key}",
            f"cat {dotenv}''.example && cat {pem_file}",
            f"cat '{dotenv}.example",
        ):
            with self.subTest(protected_block=blocked):
                res = exfil_bash.assess(blocked, str(self.ws), audit=False)
                self.assertEqual(res["decision"], policy.DECISION_BLOCK, blocked)
                self.assertEqual(res["code"], policy.CODE_BLOCK_SECRET_SOURCE_DUMP, blocked)


if __name__ == "__main__":
    unittest.main()
