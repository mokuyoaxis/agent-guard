"""Effect-oriented classifier for potentially destructive operations.

The classifier turns raw input (a shell command string, or an explicit list
of paths handed to the safe_delete tool) into structured *facts*:

  OpSpec    - one destructive operation found in a command line
  PathSpec  - one deletion target with resolved boundary facts

It deliberately does NOT decide what to do - that is policy.py's job.
Design rules:

* Classify by effect, dialect only as a front end. The POSIX vocabulary
  (rm/rmdir/unlink/shred, find -delete, git clean/reset/restore/checkout/
  push) covers the overwhelming majority of real agent accidents on
  Linux/macOS. Native Windows shells express the same effects with other
  programs and other lexical rules; those live in `dialects.py` and are
  dispatched by `classify_command(dialect=...)`. The default lexer is POSIX;
  a separate vocabulary-mismatch floor prevents known destructive commands
  from disappearing merely because a host selected the wrong lexer.
* Fail closed. Unbalanced quotes, shell variables, command substitution,
  unknown flags, stdin-fed target lists, indirect shells (bash -c) - all
  become `undeterminable` facts. The policy layer restricts those.
* Lexical boundary analysis. Workspace containment is decided on the
  lexically normalized path (so deleting a symlink that points outside is
  deleting the *link*, not the target, and stays inside the boundary);
  symlink facts are still recorded for audit and for restore.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from . import AUDIT_NAME, MANIFEST_NAME, STATE_NAME, dialects

# ---------------------------------------------------------------- vocabulary

FS_DELETE_CMDS = {"rm", "rmdir", "unlink", "shred"}
# Windows-native delete verbs. Recognised on EVERY dialect: a harness that
# never configured `AGENT_GUARD_DIALECT` still defaults to posix, and a
# posix-lexed `del /s /q build` must not be treated as an unknown verb.
# See docs/history/development-note-unguarded-deletion.md (lesson: the normalized
# target decides, not the spelling).
WINDOWS_DELETE_CMDS = {"del", "erase", "rd", "rmdir", "ri"}
SHELL_PREFIXES = {
    "sudo", "env", "nice", "nohup", "command", "time", "stdbuf",
    "xargs", "exec", "timeout", "ionice", "setsid",
}
INTERPRETER_CMDS = {"sh", "bash", "zsh", "ksh", "eval", "source", "."}
SEPARATORS = {";", "&", "&&", "|", "||", "\n"}
GLOB_CHARS = ("*", "?", "[")
INDETERMINACY_CHARS = ("$", "`")

# Filesystem roots that must never be a deletion target, whatever the
# workspace setting says. `rm -rf /home` blocks today only because /home
# happens to sit outside the workspace root - an accident of configuration,
# not a policy (see docs/history/development-note-unguarded-deletion.md).
#
# Matching is EXACT: the rule fires when a target *is* one of these roots,
# never when it merely lives under one, so `rm -rf /home/alice/build` stays
# an ordinary (out-of-workspace) target and `rm -rf /tmp/work` is untouched.
PROTECTED_ANCESTOR_ROOTS = frozenset({
    "/", "/home", "/root", "/Users", "/Volumes", "/tmp", "/var", "/usr",
    "/etc", "/opt", "/srv", "/bin", "/sbin", "/lib", "/lib64", "/boot",
    "/proc", "/sys", "/dev", "/mnt", "/media", "/Applications", "/System",
    "/Library", "/private",
})

# Windows drive root (`C:\`, `D:`), which has no POSIX spelling.
_DRIVE_ROOT_RE = re.compile(r"[A-Za-z]:[\\/]?")


def protected_ancestor_root(path: Optional[str]) -> Optional[str]:
    """The protected root this path *is*, or None.

    Exact-match on purpose: `rm -rf /home` is a catastrophe while
    `rm -rf /home/alice/build` is an ordinary target the boundary rules
    already handle. `$HOME` is matched dynamically because it is the one
    root whose location is per-user.
    """
    if not path:
        return None
    try:
        norm = os.path.normpath(path)
    except (TypeError, ValueError):
        return None
    if norm in PROTECTED_ANCESTOR_ROOTS:
        return norm
    try:
        home = os.path.expanduser("~")
    except Exception:  # pragma: no cover - exotic passwd setups
        home = None
    if home and home != "~" and os.path.normpath(home) == norm:
        return norm
    if _DRIVE_ROOT_RE.fullmatch(norm):
        return norm
    return None

_INLINE_DELETE_API_PATTERN = (
    r"\bshutil\s*\.\s*rmtree\b"
    r"|\bos\s*\.\s*(?:remove|unlink|rmdir|removedirs)\b"
    r"|\(\s*os\s*\)\s*\.\s*(?:remove|unlink|rmdir|removedirs)\b"
    r"|\.\s*(?:unlink|rmdir|rmSync|unlinkSync|rmdirSync)\s*\("
    r"|\bfs(?:\s*\.\s*promises)?\s*\.\s*(?:rm|rmSync|unlink|unlinkSync|rmdir|rmdirSync)\b"
    r"|\b(?:require|import)\s*\(\s*['\"`](?:node:)?fs(?:/promises)?['\"`]\s*\)\s*(?:\.\s*promises)?\s*\.\s*(?:rm|rmSync|unlink|unlinkSync|rmdir|rmdirSync)\b"
    r"|\bDeno\.remove(?:Sync)?\b"
    r"|\brimraf\b"
    r"|\bFileUtils\.rm(?:_rf|_r|_f)?\b"
    r"|\bFile\.(?:delete|unlink)\b"
    r"|\brmtree\b"
)

_INLINE_SCRIPT_DELETE_RE = re.compile(
    _INLINE_DELETE_API_PATTERN + r"|\bunlink\s*\("
)
_INLINE_EXEC_SUBPROCESS_RE = re.compile(
    r"\b(?:subprocess|os\.system|os\.popen|execSync|spawnSync|child_process)\b"
)
_PYTHON_CMD_RE = re.compile(r"python(?:3(?:\.[0-9]+)?)?\Z")

_INLINE_PREFILTER_EXTRA = (
    r"|\bfrom\s+os\s+import\b"
    r"|\bimport\s+os\s+as\b"
    r"|\b(?:rmSync|unlinkSync|rmdirSync)\b"
    r"|\b(?:(?:require|import)\s*\(\s*['\"`](?:node:)?fs(?:/promises)?['\"`]\s*\)|from\s+['\"](?:node:)?fs(?:/promises)?['\"])"
)

# Single-source keyword prefilter: harness adapters use it to skip
# non-destructive traffic at regex cost before invoking check.py.
_POSIX_LF_CONT_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")


def _strip_posix_lf_continuations(text: str) -> str:
    """Collapse unescaped POSIX backslash-LF continuations for prefilter/smell checks."""
    if "\\\n" not in text:
        return text
    return _POSIX_LF_CONT_RE.sub(r"\1", text)


# Only presence matters. At the next equivalent command head, restart there
# instead of searching the rest of the same segment once per repeated head.
_GIT_PREFILTER = r"\bgit\b(?:(?!\bgit\b)[^\n|;&]|\\\n)*\b(clean|reset|restore|checkout|push)\b"

DESTRUCTIVE_PREFILTER_RE = re.compile(
    r"\b(rm|rmdir|unlink|shred)\b"
    r"|\bfind\b(?:(?!\bfind\b)[^\n|;&]|\\\n)*-delete\b"
    r"|" + _GIT_PREFILTER + r"|" + _INLINE_DELETE_API_PATTERN + _INLINE_PREFILTER_EXTRA)

# Windows-native prefilter vocabulary. The POSIX regex above never matches
# `ri build -r -fo`/`rd /s /q build`, so a Windows-native harness would hand
# the cheap regex a line it cannot see and skip the guard entirely. The
# shared fast path checks both vocabularies before skipping Core.
DESTRUCTIVE_PREFILTER_RE_WINDOWS = re.compile(
    r"\b(rm|ri|rd|rmdir|del|erase|remove-item)\b"
    r"|-\s?(recurse|force|whatif|literalpath)\b"
    r"|" + _GIT_PREFILTER + r"|" + _INLINE_DELETE_API_PATTERN + _INLINE_PREFILTER_EXTRA,
    re.IGNORECASE)


_BRACE_RANGE_PREFILTER_RE = re.compile(
    r"^(?:-?\d+\.\.-?\d+|[A-Za-z]\.\.[A-Za-z])(?:\.\.-?\d+)?\Z"
)


def _has_unquoted_brace_expansion(text: str) -> bool:
    """True when text contains an unquoted POSIX/Bash brace expansion token."""
    if "{" not in text or "}" not in text:
        return False
    n = len(text)
    i = 0
    ws = " \t\r\n"
    seps = ";&|"
    while i < n:
        if text[i] in ws or text[i] in seps:
            i += 1
            continue
        chars: List[str] = []
        unquoted: List[bool] = []
        while i < n and text[i] not in ws and text[i] not in seps:
            c = text[i]
            if c == "$" and i + 1 < n and text[i + 1] == "'":
                i += 2
                closed = False
                while i < n:
                    if text[i] == "\\" and i + 1 < n:
                        chars.append(text[i + 1])
                        unquoted.append(False)
                        i += 2
                        continue
                    if text[i] == "'":
                        i += 1
                        closed = True
                        break
                    chars.append(text[i])
                    unquoted.append(False)
                    i += 1
                if not closed:
                    return True
                continue
            if c == "'":
                i += 1
                closed = False
                while i < n:
                    if text[i] == "'":
                        i += 1
                        closed = True
                        break
                    chars.append(text[i])
                    unquoted.append(False)
                    i += 1
                if not closed:
                    return True
                continue
            if c == '"':
                i += 1
                closed = False
                while i < n:
                    if text[i] == "\\" and i + 1 < n and text[i + 1] in ('"', "\\"):
                        chars.append(text[i + 1])
                        unquoted.append(False)
                        i += 2
                        continue
                    if text[i] == '"':
                        i += 1
                        closed = True
                        break
                    chars.append(text[i])
                    unquoted.append(False)
                    i += 1
                if not closed:
                    return True
                continue
            if c == "\\":
                if i + 1 < n:
                    chars.append(text[i + 1])
                    unquoted.append(False)
                    i += 2
                    continue
                return True
            chars.append(c)
            unquoted.append(True)
            i += 1
        stack: List[Tuple[int, bool]] = []
        param_depth = 0
        for idx, ch in enumerate(chars):
            if not unquoted[idx]:
                continue
            if ch == "{":
                is_param = idx > 0 and chars[idx - 1] == "$" and unquoted[idx - 1]
                stack.append((idx, is_param))
                if is_param:
                    param_depth += 1
            elif ch == "}" and stack:
                start, is_param = stack.pop()
                if is_param:
                    param_depth -= 1
                    continue
                if param_depth > 0:
                    continue
                inner_chars = chars[start + 1:idx]
                inner_unquoted = unquoted[start + 1:idx]
                depth = 0
                has_top_comma = False
                for ic, uq in zip(inner_chars, inner_unquoted):
                    if uq and ic == "{":
                        depth += 1
                    elif uq and ic == "}":
                        depth = max(0, depth - 1)
                    elif uq and depth == 0 and ic == ",":
                        has_top_comma = True
                        break
                if has_top_comma:
                    return True
                if inner_chars and all(inner_unquoted) and _BRACE_RANGE_PREFILTER_RE.fullmatch(
                    "".join(inner_chars)
                ):
                    return True
    return False


_ANSI_C_SIMPLE_ESCAPES = {
    "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f",
    "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\",
    "'": "'", '"': '"', "?": "?",
}
_ANSI_C_HEX_RE = re.compile(r"^[0-9A-Fa-f]{1,2}")
_ANSI_C_OCT_RE = re.compile(r"^[0-7]{1,3}")
_ANSI_C_UNI4_RE = re.compile(r"^[0-9A-Fa-f]{1,4}")
_ANSI_C_UNI8_RE = re.compile(r"^[0-9A-Fa-f]{1,8}")


def _decode_ansi_c_quote(cmd: str, start: int) -> Tuple[str, int]:
    """Decode Bash `$'...'` byte-accurately starting at the opening `'` index.

    Bash interprets octal (`\\NNN`) and hex (`\\xHH`) escapes as raw bytes
    independently of locale. Accumulate raw UTF-8 bytes so decoded filenames
    match Bash verbatim (`$'\\344\\270\\255'` -> `'中'`). Fail closed
    (`ValueError`) on locale-dependent Unicode escapes (`\\u`/`\\U`), NUL bytes,
    control escapes (`\\cX`), invalid UTF-8 byte sequences, or non-UTF-8
    filesystem encodings when non-ASCII bytes are present.
    """
    n = len(cmd)
    i = start + 1
    buf = bytearray()
    while i < n:
        ch = cmd[i]
        if ch == "'":
            if any(b >= 0x80 for b in buf):
                fs_enc = (sys.getfilesystemencoding() or "").lower().replace("_", "-")
                if fs_enc not in ("utf-8", "utf8"):
                    raise ValueError("ANSI-C non-ASCII bytes require UTF-8 filesystem encoding")
            try:
                return buf.decode("utf-8"), i + 1
            except UnicodeDecodeError as exc:
                raise ValueError("ANSI-C quote contains non-UTF-8 byte sequence") from exc
        if ch == "\\":
            if i + 1 >= n:
                raise ValueError("No closing quotation")
            nxt = cmd[i + 1]
            if nxt in _ANSI_C_SIMPLE_ESCAPES:
                buf.extend(_ANSI_C_SIMPLE_ESCAPES[nxt].encode("utf-8"))
                i += 2
            elif nxt == "c":
                raise ValueError("ANSI-C control escape cannot be safely resolved")
            elif nxt == "x":
                hx = _ANSI_C_HEX_RE.match(cmd[i + 2:i + 4])
                if hx:
                    byte_val = int(hx.group(0), 16)
                    if byte_val == 0:
                        raise ValueError("ANSI-C quote contains NUL byte")
                    buf.append(byte_val)
                    i += 2 + len(hx.group(0))
                else:
                    buf.extend(b"\\x")
                    i += 2
            elif nxt == "u":
                hx = _ANSI_C_UNI4_RE.match(cmd[i + 2:i + 6])
                if hx:
                    raise ValueError("ANSI-C Unicode escape depends on shell locale")
                buf.extend(b"\\u")
                i += 2
            elif nxt == "U":
                hx = _ANSI_C_UNI8_RE.match(cmd[i + 2:i + 10])
                if hx:
                    raise ValueError("ANSI-C Unicode escape depends on shell locale")
                buf.extend(b"\\U")
                i += 2
            elif nxt in "01234567":
                oct_m = _ANSI_C_OCT_RE.match(cmd[i + 1:i + 4])
                byte_val = int(oct_m.group(0), 8) & 0xFF
                if byte_val == 0:
                    raise ValueError("ANSI-C quote contains NUL byte")
                buf.append(byte_val)
                i += 1 + len(oct_m.group(0))
            else:
                buf.extend(b"\\")
                buf.extend(nxt.encode("utf-8"))
                i += 2
            continue
        buf.extend(ch.encode("utf-8"))
        i += 1
    raise ValueError("No closing quotation")


def _dequote_posix_for_prefilter(text: str) -> Optional[str]:
    """Flatten POSIX single, double, ANSI-C, and backslash-escaped words for prefilter screening.

    Matches Core `_posix_lex` word concatenation across mixed quotes (`$'r''m'`,
    `'r'$'m'`, `"r"$'m'`, `r'm'`, `r\\m`, `$'g'"i"'t'`) while preserving word
    boundaries and keeping quoted `$'...'` inside double quotes literal.
    Returns None when quoting/escaping cannot be resolved safely (unclosed
    quote, trailing bare backslash, NUL byte, `\\cX`, locale-dependent
    `\\u`/`\\U`, or invalid UTF-8 bytes) so the prefilter fails closed to Core.
    """
    if "'" not in text and '"' not in text and "\\" not in text:
        return text
    out: List[str] = []
    n = len(text)
    i = 0
    while i < n:
        c = text[i]
        if c == "$" and i + 1 < n and text[i + 1] == "'":
            try:
                decoded, i = _decode_ansi_c_quote(text, i + 1)
            except ValueError:
                return None
            out.append(decoded)
            continue
        if c == "'":
            end = text.find("'", i + 1)
            if end < 0:
                return None
            out.append(text[i + 1:end])
            i = end + 1
            continue
        if c == '"':
            i += 1
            closed = False
            while i < n:
                if text[i] == "\\":
                    if i + 1 < n and text[i + 1] == "\n":
                        i += 2
                        continue
                    if i + 1 < n and text[i + 1] in ('"', "\\"):
                        out.append(text[i + 1])
                        i += 2
                        continue
                    out.append("\\")
                    i += 1
                    continue
                if text[i] == '"':
                    i += 1
                    closed = True
                    break
                out.append(text[i])
                i += 1
            if not closed:
                return None
            continue
        if c == "\\":
            if i + 1 < n:
                if text[i + 1] == "\n":
                    i += 2
                    continue
                out.append(text[i + 1])
                i += 2
                continue
            return None
        out.append(c)
        i += 1
    return "".join(out)


def matches_destructive_prefilter(command: str) -> bool:
    """True when a command should bypass the adapter fast path and enter Core."""
    if (DESTRUCTIVE_PREFILTER_RE.search(command)
            or DESTRUCTIVE_PREFILTER_RE_WINDOWS.search(command)):
        return True
    normalized = _strip_posix_lf_continuations(command)
    if normalized != command and (
        DESTRUCTIVE_PREFILTER_RE.search(normalized)
        or DESTRUCTIVE_PREFILTER_RE_WINDOWS.search(normalized)
    ):
        return True
    if _has_unquoted_brace_expansion(normalized):
        return True
    if "'" in normalized or '"' in normalized or "\\" in normalized:
        dequoted = _dequote_posix_for_prefilter(normalized)
        if dequoted is None:
            return True
        if dequoted != normalized and (
            DESTRUCTIVE_PREFILTER_RE.search(dequoted)
            or DESTRUCTIVE_PREFILTER_RE_WINDOWS.search(dequoted)
        ):
            return True
    return False


# Rough prefilter for "does this opaque string smell destructive at all".
# Only used for indirect execution (bash -c '...'), where the guard cannot
# parse structure and therefore only needs a yes/no smell test.
DESTRUCTIVE_SMELL_RE = re.compile(
    r"\b(rm|rmdir|unlink|shred|del|erase|remove-item)\b|"
    # This looser find rule consumes one operand character. Do not restart
    # if that would consume the '-' of -delete or the backslash of a continued LF.
    r"find\s+\S(?:(?!find\s+(?!-delete|\\\n)\S)[^\n]|\\\n)*-delete|"
    r"git\b(?:(?!git\b)[^\n|;&]|\\\n)*\b(clean|reset|restore|checkout|push)\b|mkfs\b",
    re.IGNORECASE,
)


def _matches_destructive_smell(text: str) -> bool:
    if DESTRUCTIVE_SMELL_RE.search(text):
        return True
    if "\\\n" in text:
        normalized = _strip_posix_lf_continuations(text)
        if normalized != text:
            return bool(DESTRUCTIVE_SMELL_RE.search(normalized))
    return False

# --------------------------------------------------------------------- types

KIND_OTHER = "other"                    # not destructive (or not recognized)
KIND_FS_DELETE = "fs-delete"            # rm family
KIND_GIT_CLEAN = "git-clean"            # git clean -f...
KIND_GIT_RESET_HARD = "git-reset-hard"  # git reset --hard
KIND_GIT_DISCARD = "git-discard"        # git restore <path> / git checkout -- <path>
KIND_GIT_PUSH_FORCE = "git-push-force"  # force / mirror / ref-deletion push
KIND_UNKNOWN = "unknown"                # destructive smell, no parseable shape

# Whole-command-line shape facts (docs/history/friction.md F1/F2).
CREATION_CMDS = {"touch", "mkdir", "cp", "mv", "install", "ln", "tee"}
# cmd builtins with the same shape (F2 is about "created then destroyed",
# which `copy x a.tmp && del a.tmp` expresses just as literally).
CMD_CREATION_CMDS = {"copy", "xcopy", "robocopy", "mkdir", "md", "mklink",
                     "type", "echo", "ren", "rename", "move"}
REDIRECT_CREATE_TOKENS = {">", ">>"}
# Kinds whose compensation depends on enumerating concrete targets; a target
# created earlier in the same line is invisible to pre-execution compensation.
TARGET_DEPENDENT_KINDS = {
    KIND_FS_DELETE, KIND_GIT_CLEAN, KIND_GIT_DISCARD, KIND_GIT_RESET_HARD,
}


@dataclass
class OpSpec:
    """One potentially destructive operation extracted from a command line."""

    op: str                      # program name, e.g. 'rm', 'git'
    kind: str                    # KIND_* constant
    sub: Optional[str] = None    # git subcommand when op == 'git'
    targets: List[str] = field(default_factory=list)   # raw target tokens
    recursive: bool = False
    force: bool = False
    dry_run: bool = False
    extra_flags: List[str] = field(default_factory=list)  # scope letters for git clean
    segment_index: int = 0          # position of this op within the command line
    dialect: str = "posix"          # lexical front end that produced this fact
    wildcard: bool = False       # any target contains glob syntax
    undeterminable: bool = False # effect cannot be determined statically
    shape: Optional[str] = None  # 'F1' | 'F2': compound-command shape facts
    notes: List[str] = field(default_factory=list)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


@dataclass
class PathSpec:
    """One explicit deletion target with resolved boundary facts."""

    raw: str
    resolved: Optional[str] = None      # lexically normalized absolute path
    wildcard: bool = False
    indeterminable: bool = False        # contains $, `, ( in direct API
    exists: bool = False
    is_symlink: bool = False
    is_dir: bool = False
    is_file: bool = False
    link_target: Optional[str] = None   # realpath when is_symlink
    inside_workspace: bool = False
    inside_trash: bool = False
    protected: Optional[str] = None     # None | ancestor-root | workspace-root
                                        # | outside-workspace | git-metadata
                                        # | quarantine-control
    error: Optional[str] = None

# ------------------------------------------------------------- path analysis


def _has_glob(text: str) -> bool:
    return any(c in text for c in GLOB_CHARS)


def _has_indeterminacy(text: str) -> bool:
    return any(c in text for c in INDETERMINACY_CHARS) or "(" in text


def inside_path(path: str, root: str) -> bool:
    """True when path is root or lies under root (both absolute, same form).

    Lexical by design - the caller decides whether the two sides are
    lexical or physical. Comparing a lexical path against a physical root
    (or vice versa) is the F9 macOS bug; see `_physical`.
    """
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # pragma: no cover - mixed abs/rel or exotic roots
        return False


def _physical(path: str) -> str:
    """``realpath``-normalized comparison form of a path (F8/F9).

    Boundary analysis puts BOTH sides through this one function so they can
    never diverge again: realpath resolves symlinks and ``..`` segments (an
    unresolved ``/a/link/../b`` does not even mean what its own prefix
    says), and normpath canonicalizes the result the way the workspace root
    already was.

    `PathSpec.resolved` deliberately stays lexical for every other use
    (relocation, restore, messages).
    """
    return os.path.normpath(os.path.realpath(path))


def _physical_keep_final(path: str) -> str:
    """Physical form of a path whose FINAL component must not be resolved.

    `_physical` resolves every symlink, which is right for boundary
    questions ("does this path live under the workspace?") but wrong for
    LAYOUT reconstruction: a target that IS a symlink would otherwise be
    stored under its link target's position, so `restore` could no longer
    put the link itself back. Resolve the parent chain - that is where the
    macOS spelling divergence lives - and keep the last name verbatim.
    """
    abspath = os.path.normpath(os.path.abspath(path))
    parent, name = os.path.split(abspath)
    if not name:  # filesystem root
        return abspath
    return os.path.join(os.path.realpath(parent), name)


def _quarantine_control_path(absolute: str, physical: str,
                             trash_root: str, trash_physical: str,
                             workspace: str) -> bool:
    """Protect storage access and root metadata, retaining leaf-link location."""
    # A configured final link is also the access path to an external bucket.
    # Deleting its parent would sever that access even if storage is elsewhere.
    if (inside_path(physical, workspace) and
            any(inside_path(storage, physical) for storage in
                (trash_physical, _physical_keep_final(trash_root)))):
        return True
    controls = {MANIFEST_NAME, AUDIT_NAME, STATE_NAME, STATE_NAME + ".tmp",
                "sessions", "admission.json", "admission.json.tmp",
                "admission.lock"}
    for candidate in (physical, _physical_keep_final(absolute)):
        if inside_path(candidate, trash_physical):
            relative = os.path.relpath(candidate, trash_physical)
            if relative.split(os.sep)[0] in controls:
                return True
    return False


def workspace_boundary_root(workspace: str) -> str:
    """Physical form of a workspace root, for callers that compare roots."""
    return _physical(os.path.normpath(os.path.abspath(workspace)))


def discover_workspace(start_dir: str) -> str:
    """Nearest ancestor (or start itself) containing .git; else start_dir.

    AGENT_GUARD_WORKSPACE overrides discovery entirely - harness adapters
    that already know the workspace should set it.

    The result is realpath-resolved (F8): on macOS, /var is a symlink to
    /private/var, so an unresolved root string never matches the physical
    cwd that child processes report - every target would look out of
    bounds. Target paths stay LEXICAL by design; only the boundary root
    gets physicalized.
    """
    resolve = lambda pth: os.path.realpath(os.path.normpath(os.path.abspath(pth)))
    env = os.environ.get("AGENT_GUARD_WORKSPACE")
    if env:
        return resolve(env)
    cur = os.path.normpath(os.path.abspath(start_dir))
    while True:
        marker = os.path.join(cur, ".git")
        if os.path.exists(marker):  # dir (normal repo) or file (worktree)
            return resolve(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            return resolve(start_dir)
        cur = parent


def classify_paths(
    raw_paths: List[str],
    base_dir: str,
    workspace: str,
    trash_root: Optional[str] = None,
) -> List[PathSpec]:
    """Resolve explicit deletion targets into boundary facts (safe_delete path).

    Boundary checks are lexical: `..` escapes are caught, and a symlink is
    judged by the location of the link itself, never by its target - deleting
    a link does not touch what it points to.
    """
    workspace = _physical(os.path.normpath(os.path.abspath(workspace)))
    specs: List[PathSpec] = []
    for raw in raw_paths:
        spec = PathSpec(raw=raw)
        if not raw:
            spec.error = "empty path"
            specs.append(spec)
            continue
        # Preserve significant leading/trailing whitespace in POSIX filenames
        # (`'note.txt '`, `' note.txt'`). Whitespace-only inputs keep the
        # explicit-API "empty path" refusal unless a literal entry with that
        # exact name exists on disk.
        text = raw
        if not text.strip():
            probe_exp = os.path.expanduser(text)
            probe_abs = (
                os.path.normpath(os.path.abspath(probe_exp))
                if os.path.isabs(probe_exp)
                else os.path.normpath(os.path.abspath(os.path.join(base_dir, probe_exp)))
            )
            if not os.path.lexists(probe_abs):
                spec.error = "empty path"
                specs.append(spec)
                continue
        spec.wildcard = _has_glob(text)
        if _is_windows_absolute(text):
            # NOT host-relative and NOT resolvable here: mapping `C:/x` onto
            # the POSIX workspace would invent a containment fact. The
            # dialect layer reports an absolute Windows path as outside the
            # POSIX workspace boundary - fail closed, never a false ALLOW.
            spec.resolved = text
            spec.protected = "outside-workspace"
            specs.append(spec)
            continue
        if _has_indeterminacy(text):
            spec.indeterminable = True
            spec.error = "variables/substitution are not allowed in the direct path API"
            specs.append(spec)
            continue
        expanded = os.path.expanduser(text)
        absolute = (
            os.path.normpath(os.path.abspath(expanded))
            if os.path.isabs(expanded)
            else os.path.normpath(os.path.abspath(os.path.join(base_dir, expanded)))
        )
        spec.resolved = absolute
        spec.exists = os.path.lexists(absolute)
        spec.is_symlink = os.path.islink(absolute)
        if spec.is_symlink:
            spec.link_target = os.path.realpath(absolute)
        elif os.path.isdir(absolute):
            spec.is_dir = True
        elif os.path.isfile(absolute):
            spec.is_file = True
        # Boundary facts are resolved PHYSICALLY on BOTH sides (F9): the
        # target is physicalized for the containment comparison only, while
        # `spec.resolved` keeps the caller's LEXICAL path - compensation
        # budget and error messages depend on the path the caller gave us.
        # Normalizing one side alone is the macOS bug: a fixture that runs
        # under a symlinked directory (/tmp -> /private/tmp, /var/folders
        # -> /private/var/folders) lexically shares no prefix with the
        # physicalized workspace root, so every in-workspace target was
        # reported BLOCK_OUT_OF_WORKSPACE. Symbolic links the target *ends*
        # at are physicalized too, exactly as the workspace root already was
        # (F8): the old comparison was asymmetrically physical anyway.
        physical = _physical(absolute)
        spec.inside_workspace = inside_path(physical, workspace)
        trash_physical = None
        if trash_root:
            trash_physical = _physical(os.path.normpath(trash_root))
            spec.inside_trash = inside_path(physical, trash_physical)
        # Both spellings are checked: the caller's lexical path and the
        # physicalized one. On macOS `/tmp` resolves to `/private/tmp`, so a
        # physical-only test would miss the root the user actually named.
        if (protected_ancestor_root(absolute)
                or protected_ancestor_root(physical)):
            # Before every other boundary rule: a system root is refused
            # because of what it *is*, not because of where the workspace
            # happens to sit. Hard boundary - never askable.
            spec.protected = "ancestor-root"
        elif physical == workspace or physical == trash_physical:
            # Anchored at a boundary root itself: a workspace root and the
            # quarantine centre are both "the root of their tree", never
            # content. `rm -rf .` stays a hard BLOCK. (When no trash_root is
            # given, trash_physical is None and cannot match a real path.)
            spec.protected = "workspace-root"
        elif trash_root and _quarantine_control_path(
                absolute, physical, trash_root, trash_physical, workspace):
            spec.protected = "quarantine-control"
        elif not spec.inside_workspace:
            spec.protected = "outside-workspace"
        else:
            rel = os.path.relpath(physical, workspace)
            if any(part == ".git" for part in rel.split(os.sep)):
                spec.protected = "git-metadata"
        specs.append(spec)
    return specs

# ----------------------------------------------------------- shell parsing


_BRACE_RANGE_INNER_RE = re.compile(
    r"^(?:-?\d+\.\.-?\d+|[A-Za-z]\.\.[A-Za-z])(?:\.\.-?\d+)?\Z"
)
_BRACE_HAZARD_VERBS = (
    FS_DELETE_CMDS | WINDOWS_DELETE_CMDS | {"find", "git"}
    | INTERPRETER_CMDS | SHELL_PREFIXES
)


@dataclass(frozen=True)
class _PosixToken:
    """One POSIX shell token retaining per-character quote provenance."""

    value: str
    is_separator: bool = False
    unquoted_braces: Tuple[str, ...] = ()
    leading_unquoted: bool = False
    trailing_unquoted: bool = False


def _extract_unquoted_braces(chars: List[str], unquoted: List[bool]) -> Tuple[str, ...]:
    """Return active Bash brace-expansion slices within a single POSIX token.

    Quoted braces (`'file{1,2}.txt'`, `file\\{1,2\\}.txt`) are literal text.
    Unquoted `{`, `,` / `..`, `}` expand even when inner items are quoted
    (`{'src','tests'}`). Single-item `{a}` and `{}` are not brace expansions.
    """
    stack: List[int] = []
    hits: List[str] = []
    for idx, ch in enumerate(chars):
        if not unquoted[idx]:
            continue
        if ch == "{":
            stack.append(idx)
        elif ch == "}" and stack:
            start = stack.pop()
            inner_chars = chars[start + 1:idx]
            inner_unquoted = unquoted[start + 1:idx]
            depth = 0
            has_top_comma = False
            for c, uq in zip(inner_chars, inner_unquoted):
                if uq and c == "{":
                    depth += 1
                elif uq and c == "}":
                    depth = max(0, depth - 1)
                elif uq and depth == 0 and c == ",":
                    has_top_comma = True
                    break
            if has_top_comma:
                hits.append("".join(chars[start:idx + 1]))
            elif inner_chars and all(inner_unquoted) and _BRACE_RANGE_INNER_RE.fullmatch(
                "".join(inner_chars)
            ):
                hits.append("".join(chars[start:idx + 1]))
    return tuple(hits)


def _expand_head_brace_candidates(token: _PosixToken, limit: int = 64) -> List[str]:
    """Bounded comma/letter-range expansion of a command-head token with unquoted braces."""
    if not token.unquoted_braces:
        return [token.value]
    results = [token.value]
    for _ in range(4):
        next_results: List[str] = []
        changed = False
        for item in results:
            match = re.search(r"\{([^{}\s]*,[^{}\s]*)\}", item)
            if match:
                changed = True
                prefix, suffix = item[:match.start()], item[match.end():]
                for alt in match.group(1).split(","):
                    next_results.append(prefix + alt + suffix)
                    if len(next_results) >= limit:
                        return next_results
                continue
            rmatch = re.search(r"\{([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?\}", item)
            if rmatch:
                changed = True
                prefix, suffix = item[:rmatch.start()], item[rmatch.end():]
                start_ord = ord(rmatch.group(1))
                end_ord = ord(rmatch.group(2))
                raw_step = int(rmatch.group(3)) if rmatch.group(3) else 1
                step = abs(raw_step) or 1
                if start_ord > end_ord:
                    step = -step
                stop_ord = end_ord + (1 if step > 0 else -1)
                for code in range(start_ord, stop_ord, step):
                    next_results.append(prefix + chr(code) + suffix)
                    if len(next_results) >= limit:
                        return next_results
                continue
            next_results.append(item)
        results = next_results
        if not changed:
            break
    return results


def _split_segments_tokens(tokens: List[_PosixToken]) -> List[List[_PosixToken]]:
    segments: List[List[_PosixToken]] = [[]]
    for tok in tokens:
        if tok.is_separator and tok.value in SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(tok)
    out: List[List[_PosixToken]] = []
    for seg in segments:
        # Subshell/grouping delimiters attach to adjacent words (`(rm -rf x)`).
        # Bash group opener `{` requires whitespace (`{ cmd; }`), so only strip
        # a bare unquoted `{` token; never strip `{` from `{rm,echo}` or `}`
        # from brace-expansion tokens like `{src,tests}`.
        while seg:
            first = seg[0]
            if first.value == "{" and first.leading_unquoted:
                seg.pop(0)
                continue
            if first.value.startswith("(") and first.leading_unquoted:
                rest_val = first.value[1:]
                if not rest_val:
                    seg.pop(0)
                else:
                    seg[0] = _PosixToken(
                        rest_val,
                        unquoted_braces=first.unquoted_braces,
                        leading_unquoted=first.leading_unquoted,
                        trailing_unquoted=first.trailing_unquoted,
                    )
                continue
            break
        while seg:
            last = seg[-1]
            if not last.trailing_unquoted:
                break
            if last.value.endswith(")"):
                rest_val = last.value[:-1]
                if not rest_val:
                    seg.pop()
                else:
                    seg[-1] = _PosixToken(
                        rest_val,
                        unquoted_braces=last.unquoted_braces,
                        leading_unquoted=last.leading_unquoted,
                        trailing_unquoted=last.trailing_unquoted,
                    )
                continue
            if last.value.endswith("}") and "{" not in last.value[:-1]:
                rest_val = last.value[:-1]
                if not rest_val:
                    seg.pop()
                else:
                    seg[-1] = _PosixToken(
                        rest_val,
                        unquoted_braces=last.unquoted_braces,
                        leading_unquoted=last.leading_unquoted,
                        trailing_unquoted=last.trailing_unquoted,
                    )
                continue
            break
        if seg:
            out.append(seg)
    return out


def _split_segments(tokens: List[str]) -> List[List[str]]:
    segments: List[List[str]] = [[]]
    for tok in tokens:
        if tok in SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(tok)
    out: List[List[str]] = []
    for seg in segments:
        while seg and (seg[0] == "{" or seg[0][:1] == "("):
            if seg[0] == "{":
                seg.pop(0)
            else:
                seg[0] = seg[0][1:]
                if not seg[0]:
                    seg.pop(0)
        while seg and seg[-1][-1:] in (")", "}"):
            if seg[-1][-1:] == "}" and "{" in seg[-1][:-1]:
                break
            seg[-1] = seg[-1][:-1]
            if not seg[-1]:
                seg.pop()
        if seg:
            out.append(seg)
    return out


def _basename(path: str) -> str:
    return os.path.basename(path)


_ENV_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*\Z", re.DOTALL)


def _unknown_op(note: str, target: str = "") -> OpSpec:
    """Return a redacted, fail-closed fact for an opaque shell effect."""
    spec = OpSpec(op="<opaque>", kind=KIND_UNKNOWN, undeterminable=True)
    if target:
        spec.targets = [target[:200]]
    spec.note(note)
    return spec


def _has_active_shell_substitution(text: str) -> bool:
    """Detect executable substitution while respecting POSIX quoting."""
    quote = None
    escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
            continue
        if quote == "'":
            if char == "'":
                quote = None
            continue
        if char == "'" and quote is None:
            quote = "'"
            continue
        if char == '"':
            quote = None if quote == '"' else '"'
            continue
        following = text[index + 1:index + 2]
        if char == "`" or (char == "$" and following == "(") or \
                (char in "<>" and following == "("):
            return True
    return False


def _consume_prefix_options(tokens: List[str], no_arg: set,
                            with_arg: set,
                            attached: Tuple[str, ...] = (),
                            long_equals: Tuple[str, ...] = (),
                            assignments: bool = False,
                            stop_options: Tuple[str, ...] = (),
                            ) -> Tuple[List[str], bool, bool]:
    """Consume wrapper options without guessing unknown option arity."""
    rest = list(tokens)
    while rest:
        tok = rest[0]
        if tok == "--":
            return rest[1:], False, False
        if assignments and _ENV_ASSIGNMENT_RE.fullmatch(tok):
            rest.pop(0)
            continue
        if tok in stop_options:
            return [], False, True
        if tok in no_arg:
            rest.pop(0)
            continue
        if tok in with_arg:
            if len(rest) < 2:
                return [], True, False
            rest = rest[2:]
            continue
        if any(tok.startswith(prefix) and len(tok) > len(prefix)
               for prefix in attached):
            rest.pop(0)
            continue
        if any(tok.startswith(prefix + "=") for prefix in long_equals):
            rest.pop(0)
            continue
        if tok.startswith("-") and tok != "-":
            return rest, True, False
        return rest, False, False
    return rest, False, False


def _unwrap_shell_prefixes(segment: List[str]
                           ) -> Tuple[List[str], bool, bool]:
    """Strip supported wrappers; return (command, from_xargs, ambiguous)."""
    seg = list(segment)
    from_xargs = False
    while seg and _ENV_ASSIGNMENT_RE.fullmatch(seg[0]):
        seg.pop(0)

    while seg and _basename(seg[0]) in SHELL_PREFIXES:
        head = _basename(seg.pop(0))
        uncertain = False
        stop_execution = False
        if head == "env":
            if any(tok in ("-S", "--split-string") or
                   tok.startswith("-S") or
                   tok.startswith("--split-string=") for tok in seg):
                return seg, from_xargs, True
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-i", "--ignore-environment", "-0", "--null"},
                {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
                attached=("-u", "-C", "-S"),
                long_equals=("--unset", "--chdir", "--split-string"),
                assignments=True,
                stop_options=("--help", "--version"),
            )
        elif head == "sudo":
            if any(tok in ("-s", "--shell", "-i", "--login")
                   for tok in seg):
                return seg, from_xargs, True
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-A", "-b", "-E", "-H", "-k", "-n",
                 "-P", "-S", "--background", "--non-interactive",
                 "--preserve-env", "--remove-timestamp", "--reset-timestamp",
                 "--stdin"},
                {"-C", "-D", "-g", "-h", "-p", "-R", "-r", "-T", "-t", "-u",
                 "--chdir", "--close-from", "--group", "--host", "--prompt",
                 "--role", "--type", "--user"},
                attached=("-C", "-D", "-g", "-h", "-p", "-R", "-r", "-T", "-t", "-u"),
                long_equals=("--chdir", "--close-from", "--group", "--host",
                             "--prompt", "--role", "--type", "--user"),
                stop_options=("-e", "--edit", "-K", "-V", "-v",
                              "--help", "--validate", "--version"),
            )
        elif head == "nice":
            if seg and re.fullmatch(r"-[0-9]+", seg[0]):
                seg.pop(0)
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg, set(), {"-n", "--adjustment"}, attached=("-n",),
                long_equals=("--adjustment",),
                stop_options=("--help", "--version"))
        elif head == "nohup":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg, set(), set(), stop_options=("--help", "--version"))
        elif head == "command":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg, {"-p"}, set(), stop_options=("-v", "-V"))
        elif head == "time":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-a", "-p", "-v", "--append", "--portability", "--verbose"},
                {"-f", "-o", "--format", "--output"},
                attached=("-f", "-o"), long_equals=("--format", "--output"),
                stop_options=("--help", "--version"))
        elif head == "stdbuf":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg, set(),
                {"-i", "-o", "-e", "--input", "--output", "--error"},
                attached=("-i", "-o", "-e"),
                long_equals=("--input", "--output", "--error"),
                stop_options=("--help", "--version"))
        elif head == "xargs":
            from_xargs = True
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-0", "-p", "-r", "-t", "-x", "--null", "--interactive",
                 "--no-run-if-empty", "--verbose", "--exit"},
                {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s",
                 "--arg-file", "--delimiter", "--eof", "--replace",
                 "--max-lines", "--max-args", "--max-procs", "--max-chars"},
                attached=("-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s"),
                long_equals=("--arg-file", "--delimiter", "--eof", "--replace",
                             "--max-lines", "--max-args", "--max-procs",
                             "--max-chars"),
                stop_options=("--help", "--show-limits", "--version"))
        elif head == "timeout":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-v", "--verbose", "--preserve-status", "--foreground"},
                {"-k", "--kill-after", "-s", "--signal"},
                attached=("-k", "-s"),
                long_equals=("--kill-after", "--signal"),
                stop_options=("--help", "--version"),
            )
            if not uncertain and not stop_execution:
                if not seg:
                    uncertain = True
                else:
                    duration = seg.pop(0)
                    # A lone shell-expanded duration (e.g. `timeout "$VAR"`)
                    # could supply both duration and command after expansion.
                    if not seg and _has_indeterminacy(duration):
                        uncertain = True
        elif head == "ionice":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-t", "--ignore"},
                {"-c", "--class", "-n", "--classdata", "-p", "--pid",
                 "-P", "--pgid", "-u", "--uid"},
                attached=("-c", "-n", "-p", "-P", "-u"),
                long_equals=("--class", "--classdata", "--pid", "--pgid", "--uid"),
                stop_options=("-h", "--help", "-V", "--version"),
            )
        elif head == "setsid":
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg,
                {"-c", "--ctty", "-f", "--fork", "-w", "--wait"},
                set(),
                stop_options=("-h", "--help", "-V", "--version"),
            )
        else:  # exec
            seg, uncertain, stop_execution = _consume_prefix_options(
                seg, {"-c", "-l"}, {"-a"}, attached=("-a",))
        if uncertain:
            return seg, from_xargs, True
        if stop_execution:
            return [], from_xargs, False
        while seg and _ENV_ASSIGNMENT_RE.fullmatch(seg[0]):
            seg.pop(0)
    return seg, from_xargs, False


# Windows path shapes, meaningful to the dialect layer on ANY host (a
# Linux CI run must still reason about `C:/Windows` and `/etc`-style
# targets arriving in a cmd line).
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WIN_UNC_RE = re.compile(r"^(?:\\\\|//)[^/\\]+[/\\][^/\\]+")


def _is_windows_absolute(target: str) -> bool:
    """True for `C:/x`, `C:\\x`, UNC `\\\\server\\share\\x`, `//server/share`."""
    return bool(_WIN_DRIVE_RE.match(target) or _WIN_UNC_RE.match(target))


def _scan_targets(spec: OpSpec) -> None:
    for target in spec.targets:
        if _has_glob(target):
            spec.wildcard = True
        if _has_indeterminacy(target):
            spec.undeterminable = True
            spec.note(f"target '{target}' contains variable/substitution")


def _parse_fs_delete(
    head: str,
    segment: List[str],
    from_xargs: bool,
    braced_indices: Optional[set] = None,
) -> OpSpec:
    spec = OpSpec(op=head, kind=KIND_FS_DELETE)
    # Only allow standalone help/version queries with no target operands and no
    # stdin-fed targets; `rm -rf build --help` stays conservative (under
    # POSIXLY_CORRECT=1 GNU rm treats trailing --help as a filename).
    if not from_xargs and len(segment) == 2 and segment[1] in ("--help", "--version"):
        spec.dry_run = True
        return spec
    after_dd = False
    for idx, tok in enumerate(segment[1:], start=1):
        if not after_dd and tok == "--":
            after_dd = True
            continue
        if not after_dd and tok.startswith("-") and len(tok) > 1:
            if tok.startswith("--"):
                name = tok[2:]
                if name == "recursive":
                    spec.recursive = True
                elif name == "force":
                    spec.force = True
                elif name in ("interactive", "verbose", "one-file-system",
                              "preserve-root", "prompt"):
                    pass  # semantics-neutral for classification
                elif name == "no-preserve-root":
                    spec.note("no-preserve-root requested")
                else:
                    spec.undeterminable = True
                    spec.note(f"unknown flag --{name}")
            else:
                for ch in tok[1:]:
                    if ch in "rR":
                        spec.recursive = True
                    elif ch == "f":
                        spec.force = True
                    elif ch in "vidI":
                        pass
                    else:
                        spec.undeterminable = True
                        spec.note(f"unknown flag -{ch}")
            continue
        spec.targets.append(tok)
        if braced_indices and idx in braced_indices:
            spec.undeterminable = True
            spec.note("target uses unquoted brace expansion")
    if from_xargs:
        spec.undeterminable = True
        spec.note("target list arrives via stdin (xargs)")
    _scan_targets(spec)
    return spec


def _parse_windows_delete(head: str, segment: List[str]) -> OpSpec:
    """A Windows delete verb seen on a non-Windows dialect.

    `del /s /q build` lexed by the POSIX lexer yields `/s` and `/q` as
    ordinary words; treating them as filenames would relocate two files
    that do not exist and let `build` through unguarded. cmd spells its
    switches with `/`, so they are recognised here, and `rd`/`rmdir`
    remove a tree the way `rm -r` does.

    This exists because the default dialect is posix: a harness that never
    set AGENT_GUARD_DIALECT would otherwise hand every `del`/`rd`/`erase`
    through untouched - no verdict, no audit record.
    """
    spec = OpSpec(op=head, kind=KIND_FS_DELETE)
    for tok in segment[1:]:
        low = tok.lower()
        if low in ("/s", "/q", "/f", "/a", "/p"):
            if low == "/s":
                spec.recursive = True
            elif low == "/q":
                spec.force = True
            continue
        if tok == "--":
            continue
        if tok.startswith("-") and len(tok) > 1:
            for ch in tok[1:]:
                if ch in "rR":
                    spec.recursive = True
                elif ch == "f":
                    spec.force = True
                else:
                    spec.undeterminable = True
                    spec.note(f"unknown flag -{ch}")
            continue
        spec.targets.append(tok)
    if head in ("rd", "rmdir", "ri"):
        # `rd`/`rmdir` only ever remove directories; on cmd a bare
        # `rd build` is already a tree removal. `ri` is the PowerShell
        # alias for Remove-Item.
        spec.recursive = True
    spec.note("windows delete verb on %s dialect" % (spec.dialect or "posix"))
    _scan_targets(spec)
    return spec


def _normalize_windows_separators(cmd: str) -> str:
    r"""Turn a backslash into a slash so `del build\o.js` survives POSIX.

    `shlex.split(..., posix=True)` treats `\` as an escape and silently
    yields `buildo.js` - one wrong filename instead of a path. The caller
    invokes this only for a standalone Windows delete verb, so normal POSIX
    escapes are untouched. Lexical facts must not depend on the OS running
    the classifier: Windows accepts `/` as a path separator too.
    """
    return cmd.replace("\\", "/")


_FIND_DELETE_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_HAZARD_TOOLS = FS_DELETE_CMDS | INTERPRETER_CMDS | {"xargs"}


def _parse_find(segment: List[str]) -> OpSpec:
    rest = segment[1:]
    spec = OpSpec(op="find", kind=KIND_OTHER, targets=rest[:1])
    for i, tok in enumerate(rest):
        if tok == "-delete":
            spec.kind = KIND_FS_DELETE
            spec.recursive = True
            spec.undeterminable = True
            spec.note("find -delete: matched set depends on predicates")
            break
        if tok in _FIND_DELETE_ACTIONS:
            sub: List[str] = []
            for elem in rest[i + 1:]:
                if elem in (";", "+"):
                    break
                sub.append(elem)
            if not sub:
                continue
            inner, _, prefix_uncertain = _unwrap_shell_prefixes(sub)
            nested_head = _basename(inner[0]).lower() if inner else ""
            opaque = " ".join(sub)
            hazardous = (
                nested_head in _FIND_HAZARD_TOOLS
                or (prefix_uncertain and bool(DESTRUCTIVE_PREFILTER_RE.search(opaque)))
                or (bool(inner) and _inline_script_spec(inner) is not None)
            )
            if hazardous:
                label = nested_head or _basename(sub[0])
                spec.kind = KIND_FS_DELETE
                spec.recursive = True
                spec.undeterminable = True
                spec.note(f"find {tok} {label}: matched set depends on predicates")
                break
    return spec


def _parse_git(segment: List[str]) -> OpSpec:
    tokens = segment[1:]
    global_uncertainty: List[str] = []
    while tokens and tokens[0].startswith("-"):
        tok = tokens.pop(0)
        if tok in ("--no-pager", "--paginate", "-P"):
            continue
        if tok in ("-C", "-c", "--git-dir", "--work-tree", "--namespace",
                   "--config-env", "--exec-path"):
            if tokens:
                tokens.pop(0)
            global_uncertainty.append(tok)
            continue
        if (tok.startswith("-C") and tok != "-C") or \
                (tok.startswith("-c") and tok != "-c"):
            global_uncertainty.append(tok[:2])
            continue
        if any(tok.startswith(name + "=") for name in
               ("--git-dir", "--work-tree", "--namespace", "--config-env",
                "--exec-path")):
            global_uncertainty.append(tok.split("=", 1)[0])
            continue
        global_uncertainty.append("unknown global option")
        break
    destructive_subcommands = {"clean", "reset", "restore", "checkout", "push"}
    if global_uncertainty and (not tokens or
                               tokens[0] not in destructive_subcommands):
        for offset, token in enumerate(tokens):
            if token in destructive_subcommands:
                tokens = tokens[offset:]
                break
    sub = tokens[0] if tokens else ""
    rest = tokens[1:]
    spec = OpSpec(op="git", kind=KIND_OTHER, sub=sub)

    def apply_global_uncertainty() -> None:
        if global_uncertainty:
            spec.undeterminable = True
            spec.note("git global options may change repository context: " +
                      ", ".join(global_uncertainty[:4]))

    if sub == "clean":
        spec.kind = KIND_GIT_CLEAN
        dry = False
        force = False
        force_count = 0
        after_dd = False
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            idx += 1
            if not after_dd and tok == "--":
                after_dd = True
                continue
            if not after_dd and tok.startswith("--"):
                name = tok[2:].split("=")[0]
                if name == "force":
                    force = True
                    force_count += 1
                elif name == "dry-run":
                    dry = True
                elif name == "directory":
                    spec.extra_flags.append("-d")
                elif name == "ignored":
                    spec.extra_flags.append("-x")
                elif name == "quiet":
                    pass
                elif name == "exclude":
                    spec.undeterminable = True
                    spec.note("git clean exclude patterns are not safely mirrored")
                    if "=" not in tok:
                        idx += 1  # --exclude <pattern> consumes an argument
                else:
                    spec.undeterminable = True
                    spec.note(f"unknown git clean flag --{name}")
                continue
            if not after_dd and tok.startswith("-") and len(tok) > 1:
                for ch in tok[1:]:
                    if ch == "n":
                        dry = True
                    elif ch == "f":
                        force = True
                        force_count += 1
                    elif ch == "d":
                        spec.extra_flags.append("-d")
                    elif ch == "x":
                        spec.extra_flags.append("-x")
                    elif ch == "X":
                        spec.extra_flags.append("-X")
                    elif ch == "q":
                        pass
                    elif ch == "i":
                        spec.undeterminable = True
                        spec.note("interactive git clean selection")
                    elif ch == "e":
                        spec.undeterminable = True
                        spec.note("git clean exclude patterns are not safely mirrored")
                    else:
                        spec.undeterminable = True
                        spec.note(f"unknown git clean flag -{ch}")
                continue
            spec.targets.append(tok)
        spec.dry_run = dry
        spec.force = force and not dry
        if force_count > 1:
            spec.undeterminable = True
            spec.note("double-force git clean may remove nested repositories")
        if not spec.targets and not spec.force and not dry:
            spec.dry_run = True  # git clean without -f is a dry run anyway
        _scan_targets(spec)
        apply_global_uncertainty()
        return spec

    if sub == "reset":
        if "--hard" in rest:
            spec.kind = KIND_GIT_RESET_HARD
            spec.force = True
            for tok in rest:
                if tok in ("--hard", "-q", "--quiet"):
                    continue
                if tok.startswith("-"):
                    spec.undeterminable = True
                    spec.note("unsupported hard reset option or path limit")
                    continue
                spec.targets.append(tok)
            if len(spec.targets) > 1:
                spec.undeterminable = True
                spec.note("hard reset requires a single target commit")
            _scan_targets(spec)
            if spec.wildcard:
                spec.undeterminable = True
                spec.note("hard reset target contains shell glob syntax")
            if not spec.targets:
                spec.note("whole-tree reset (no path limit)")
        apply_global_uncertainty()
        return spec

    if sub == "restore":
        staged_only = ("--staged" in rest or "-S" in rest) and (
            "--worktree" not in rest and "-W" not in rest
        )
        if staged_only:
            spec.note("staged-only restore does not touch working tree files")
            apply_global_uncertainty()
            return spec  # kind stays OTHER
        if "-p" in rest or "--patch" in rest:
            spec.kind = KIND_GIT_DISCARD
            spec.undeterminable = True
            spec.note("interactive patch selection")
            apply_global_uncertainty()
            return spec
        spec.kind = KIND_GIT_DISCARD
        spec.targets = [t for t in rest if not t.startswith("-") or t == "--"]
        spec.targets = [t for t in spec.targets if t != "--"]
        _scan_targets(spec)
        apply_global_uncertainty()
        return spec

    if sub == "checkout":
        if "--" in rest:
            spec.kind = KIND_GIT_DISCARD
            spec.targets = rest[rest.index("--") + 1:]
            _scan_targets(spec)
        elif "-p" in rest or "--patch" in rest:
            spec.kind = KIND_GIT_DISCARD
            spec.undeterminable = True
            spec.note("interactive patch selection")
        apply_global_uncertainty()
        return spec

    if sub == "push":
        destructive: List[str] = []
        after_dd = False
        value_opts = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            if not after_dd and tok == "--":
                after_dd = True
                idx += 1
                continue
            if not after_dd and tok in value_opts:
                idx += 2
                continue
            if after_dd or not tok.startswith("-"):
                if tok.startswith(":"):
                    destructive.append(f"ref-deletion {tok}")
                elif tok.startswith("+") and len(tok) > 1:
                    destructive.append(f"force-refspec {tok}")
            elif tok in ("--force", "--mirror", "--delete") or \
                    tok.startswith("--force-with-lease"):
                destructive.append(tok.split("=", 1)[0])
            elif tok.startswith("-") and not tok.startswith("--"):
                # Short option clusters like -uf / -fu / -ff / -du carry the
                # same -f/-d force/delete semantics. Stop at `-o` because its
                # attached argument (`-ofoo`) is a push-option value, not flags.
                for ch in tok[1:]:
                    if ch == "o":
                        break
                    if ch == "f":
                        destructive.append("-f")
                    elif ch == "d":
                        destructive.append("-d")
            idx += 1
        if destructive:
            spec.kind = KIND_GIT_PUSH_FORCE
            spec.force = True
            spec.note("remote mutation: " + ", ".join(destructive[:4]))
        apply_global_uncertainty()
        return spec

    return spec  # other git subcommands are out of V1 scope


HEREDOC_OP_RE = re.compile(r"<<-?\s*([\"']?)([A-Za-z_][A-Za-z0-9_-]*)\1")


def strip_heredocs(cmd: str) -> str:
    """Remove heredoc bodies before classification (F5/F6).

    A redirection like cat-over-heredoc writes a FILE; its body is payload
    text, not executable syntax. Two rules keep this safe and terminating:

    * the operator token is REPLACED (not retained) so the scan can never
      re-match the same heredoc;
    * an unterminated heredoc removes only its own operator line - later
      command lines survive intact (the old truncating fallback once cut a
      sed line mid-quote and manufactured the very danger it guarded
      against).
    """
    out = cmd
    while True:
        m = HEREDOC_OP_RE.search(out)
        if not m:
            return out
        tag = m.group(2)
        start = m.start()          # cut from the operator itself
        after = m.end()
        nl = out.find("\n", after)
        if nl == -1:
            out = out[:start] + " " + out[after:]
            continue               # operator gone: no re-match possible
        terminator = re.compile(r"^\s*" + re.escape(tag) + r"\s*$",
                                re.MULTILINE)
        end_m = terminator.search(out, nl + 1)
        if end_m:
            # end_m was searched from nl+1, so end_m.end() is ALREADY an
            # absolute index in out. Adding nl+1 again double-offsets the
            # cut deep into the following command (friction F7).
            out = out[:start] + " " + out[end_m.end():]
        else:
            out = out[:start] + " " + out[nl + 1:]


def _has_create_redirect(segment: List[str]) -> bool:
    return any(tok in REDIRECT_CREATE_TOKENS for tok in segment)


def _apply_shape_rules(specs: List[OpSpec], cd_positions: List[int],
                       creation_positions: List[int],
                       segment_count: int = 1) -> None:
    """Whole-command-line restrictions (docs/history/friction.md F1/F2).

    F1: a destructive op preceded by cd resolves against the wrong working
        directory - compensation would enumerate/snapshot the wrong tree.
        Applies to every destructive kind.
    F2: a target created earlier in the same line does not exist yet at
        interception time, so target-dependent compensation cannot cover it.
        Force-push, which is blocked anyway, is exempt. Hard reset also
        needs a preflight of untracked content against its target tree.
    Shapes are DECISION-CLASS facts, not effect-uncertainty: the operation
    itself is well understood, only its safe automatic compensation is not.
    Policy maps them to ASK (single-execution authorization), keeping true
    effect-undeterminable cases on the BLOCK path.
    """
    for spec in specs:
        if spec.kind in (KIND_OTHER, KIND_UNKNOWN):
            continue
        idx = spec.segment_index
        if spec.kind == KIND_GIT_RESET_HARD and segment_count != 1:
            spec.undeterminable = True
            spec.note("hard reset must be a standalone command; other "
                      "segments may change its target or collisions")
        if any(pos < idx for pos in cd_positions):
            spec.shape = "F1"
            spec.note(
                "destructive operation follows 'cd' within the same "
                "command line; targets cannot be resolved against the "
                "declared working directory")
        if spec.kind in TARGET_DEPENDENT_KINDS and any(
                pos < idx for pos in creation_positions):
            spec.shape = "F2"
            spec.note(
                "this command line creates files before destroying "
                "them; pre-execution compensation cannot see targets that "
                "do not exist yet")


def _parse_error_spec(exc: str,
                      dialect: str = dialects.DIALECT_POSIX) -> OpSpec:
    """One undeterminable UNKNOWN spec for an unparseable command line."""
    spec = OpSpec(op="<unparseable>", kind=KIND_UNKNOWN, undeterminable=True,
                  dialect=dialect)
    spec.note(f"shell parse error: {exc}")
    return spec


_KNOWN_DELETE_HEADS = frozenset(
    FS_DELETE_CMDS | WINDOWS_DELETE_CMDS | {"remove-item"})


def _portable_command_name(token: str, casefold: bool = True) -> str:
    """Command basename for safety probes, independent of the host OS."""
    cleaned = token.strip().strip("&").strip("'\"")
    base = os.path.basename(cleaned.replace("\\", "/"))
    if casefold:
        base = base.lower()
    return base[:-4] if casefold and base.endswith(".exe") else base


def _known_destructive_segment(segment: List[str], dialect: str) -> bool:
    """Whether one selected-dialect command segment has a known hazard.

    This deliberately examines the command head/shape produced by the
    *selected* tokenizer. Re-parsing the raw line as another shell would
    manufacture semantics (for example cmd treats ``$(rm ...)`` as text).
    The result is only a mismatch signal; callers must not derive targets or
    a compensation plan from it.
    """
    if not segment:
        return False
    windows_syntax = dialect != dialects.DIALECT_POSIX
    head = _portable_command_name(segment[0], casefold=windows_syntax)
    if head in _KNOWN_DELETE_HEADS:
        return True
    if not windows_syntax and head.lower() in (
            WINDOWS_DELETE_CMDS | {"remove-item"}):
        # A foreign Windows verb may arrive in any case even though the
        # selected POSIX shell is case-sensitive. Do not case-fold POSIX's
        # own command vocabulary (`RM` may be an unrelated executable).
        return True
    if head == "find":
        probe = _parse_find(["find", *segment[1:]])
        return probe.kind != KIND_OTHER
    if head == "git":
        probe = _parse_git(["git", *segment[1:]])
        return probe.kind != KIND_OTHER
    return False


def _append_dialect_mismatches(specs: List[OpSpec],
                               segments: List[List[str]],
                               dialect: str) -> None:
    """Fail closed when known destructive vocabulary vanished in parsing.

    One operation in an earlier segment must not mask a missed later one.
    ``segment_index`` is therefore the coverage key. The appended UNKNOWN
    fact carries no raw command or target bytes and can only BLOCK; it can
    never authorize compensation under a grammar the caller did not select.
    """
    covered = {spec.segment_index for spec in specs}
    for index, segment in enumerate(segments):
        if index in covered or not _known_destructive_segment(
                segment, dialect):
            continue
        spec = _unknown_op(
            "known destructive vocabulary is incompatible with the "
            "selected dialect")
        spec.segment_index = index
        spec.dialect = dialect
        specs.append(spec)
    specs.sort(key=lambda spec: spec.segment_index)


_WINDOWS_PREFIX_RE = "|".join(sorted(SHELL_PREFIXES - {"xargs"}))
_WINDOWS_COMMAND_RE = re.compile(
    r"(^|[;&|\n])\s*(?:(?:" + _WINDOWS_PREFIX_RE + r")\s+)*"
    r"(?:del|erase|rd|ri)\b", re.IGNORECASE)


def _posix_lex(cmd: str) -> List[_PosixToken]:
    """Quote-aware POSIX word lexer preserving unquoted separators and braces.

    Matches POSIX single/double quoting and backslash escaping, raising
    ValueError on unterminated quotes (fail-closed) while retaining per-token
    quote provenance so unquoted brace expansions are detected per segment
    without tainting quoted literal filenames or sibling command segments.
    """
    tokens: List[_PosixToken] = []
    n = len(cmd)
    i = 0
    ws = " \t\r"
    while i < n:
        ch = cmd[i]
        if ch in ws:
            i += 1
            continue
        if ch == "\\" and i + 1 < n and cmd[i + 1] == "\n":
            # POSIX unquoted backslash-LF line continuation removes both bytes
            # without starting a token. Raw CRLF (`\\\r\n`) is intentionally
            # not folded here so Linux Bash escaping of `\r` stays exact.
            i += 2
            continue
        if ch in ";\n":
            tokens.append(_PosixToken(ch, is_separator=True,
                                      leading_unquoted=True, trailing_unquoted=True))
            i += 1
            continue
        if ch in "&|":
            if i + 1 < n and cmd[i + 1] == ch:
                tokens.append(_PosixToken(ch + ch, is_separator=True,
                                          leading_unquoted=True, trailing_unquoted=True))
                i += 2
            else:
                tokens.append(_PosixToken(ch, is_separator=True,
                                          leading_unquoted=True, trailing_unquoted=True))
                i += 1
            continue
        chars: List[str] = []
        unquoted: List[bool] = []
        saw_quote = False
        while i < n:
            c = cmd[i]
            if c in ws or c in ";&|\n":
                break
            if c == "$" and i + 1 < n and cmd[i + 1] == "'":
                saw_quote = True
                decoded, i = _decode_ansi_c_quote(cmd, i + 1)
                for dc in decoded:
                    chars.append(dc)
                    unquoted.append(False)
                continue
            if c == "'":
                saw_quote = True
                i += 1
                closed = False
                while i < n:
                    if cmd[i] == "'":
                        i += 1
                        closed = True
                        break
                    chars.append(cmd[i])
                    unquoted.append(False)
                    i += 1
                if not closed:
                    raise ValueError("No closing quotation")
                continue
            if c == '"':
                saw_quote = True
                i += 1
                closed = False
                while i < n:
                    if cmd[i] == "\\":
                        if i + 1 < n and cmd[i + 1] == "\n":
                            # POSIX double-quoted backslash-LF line continuation.
                            i += 2
                            continue
                        if i + 1 < n and cmd[i + 1] in ('"', "\\"):
                            chars.append(cmd[i + 1])
                            unquoted.append(False)
                            i += 2
                            continue
                        chars.append("\\")
                        unquoted.append(False)
                        i += 1
                        continue
                    if cmd[i] == '"':
                        i += 1
                        closed = True
                        break
                    chars.append(cmd[i])
                    unquoted.append(False)
                    i += 1
                if not closed:
                    raise ValueError("No closing quotation")
                continue
            if c == "\\":
                if i + 1 < n:
                    if cmd[i + 1] == "\n":
                        i += 2
                        continue
                    chars.append(cmd[i + 1])
                    unquoted.append(False)
                    i += 2
                else:
                    raise ValueError("No escaped character")
                continue
            chars.append(c)
            unquoted.append(True)
            i += 1
        if not chars and not saw_quote:
            continue
        tokens.append(_PosixToken(
            value="".join(chars),
            is_separator=False,
            unquoted_braces=_extract_unquoted_braces(chars, unquoted),
            leading_unquoted=bool(unquoted and unquoted[0]),
            trailing_unquoted=bool(unquoted and unquoted[-1]),
        ))
    return tokens


def _posix_tokens(cmd: str) -> List[str]:
    """Preserve unquoted command separators, including attached ones.

    `shlex.split` treats newlines as whitespace and `x;rm` as one word,
    although Bash executes a second command. Punctuation-aware lexing keeps
    quoted punctuation in filenames while exposing actual operators.
    """
    return [tok.value for tok in _posix_lex(cmd)]


_INLINE_EVAL_RE = re.compile(r"\b(?:eval|exec)\s*\(")
_KEEP_MODULE_STRINGS = frozenset({"fs", "node:fs", "fs/promises", "node:fs/promises"})
_NODE_VALUE_OPTS = frozenset({
    "-r", "--require", "--import", "-C", "--conditions", "--env-file",
    "--env-file-if-exists", "--loader", "--experimental-loader", "--input-type",
    "--title", "--redirect-warnings", "--diagnostic-dir", "--heapsnapshot-signal",
    "--max-http-header-size", "--openssl-config", "--icu-data-dir",
})
_DENO_VALUE_OPTS = frozenset({
    "-c", "--config", "--ext", "--import-map", "--lock", "--log-level",
    "--v8-flags", "--cert", "--seed", "--location", "--preload",
})


def _mask_code_strings(code: str) -> str:
    """Replace static string-literal interiors while keeping executable code intact.

    Handles single/double quotes, Python triple quotes, backslash escapes, and
    JS template interpolations (`...${expr}...`). Unterminated quotes are kept
    unmasked (fail-closed) so malformed quoting cannot hide deletion calls.
    """
    out: List[str] = []
    n = len(code)
    i = 0
    while i < n:
        ch = code[i]
        if ch in ("'", '"'):
            delim = code[i:i + 3] if code[i:i + 3] == ch * 3 else ch
            j = i + len(delim)
            closed = False
            while j < n:
                if code[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if code.startswith(delim, j):
                    j += len(delim)
                    closed = True
                    break
                j += 1
            if not closed:
                out.append(code[i:])
                break
            inner = code[i + len(delim):j - len(delim)]
            if inner in _KEEP_MODULE_STRINGS:
                out.append(code[i:j])
            else:
                out.append(delim + delim)
            i = j
            continue
        if ch == "`":
            j = i + 1
            buf = ["`"]
            closed = False
            saw_interp = False
            while j < n:
                if code[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if code[j] == "`":
                    buf.append("`")
                    j += 1
                    closed = True
                    break
                if code[j:j + 2] == "${":
                    saw_interp = True
                    depth = 1
                    expr_start = j + 2
                    k = expr_start
                    while k < n and depth > 0:
                        if code[k] == "{":
                            depth += 1
                        elif code[k] == "}":
                            depth -= 1
                        elif code[k] in ("'", '"'):
                            q = code[k]
                            k += 1
                            while k < n:
                                if code[k] == "\\" and k + 1 < n:
                                    k += 2
                                    continue
                                if code[k] == q:
                                    break
                                k += 1
                        k += 1
                    if depth == 0:
                        buf.append("${")
                        buf.append(_mask_code_strings(code[expr_start:k - 1]))
                        buf.append("}")
                        j = k
                        continue
                    break
                j += 1
            if not closed:
                out.append(code[i:])
                break
            inner = code[i + 1:j - 1]
            if not saw_interp and inner in _KEEP_MODULE_STRINGS:
                out.append(code[i:j])
            else:
                out.append("".join(buf))
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _script_interpreter_kind(token: str) -> Optional[str]:
    name = _portable_command_name(token, casefold=True)
    if _PYTHON_CMD_RE.fullmatch(name) or name == "py":
        return "python"
    if name in ("node", "nodejs", "bun"):
        return "node"
    if name == "deno":
        return "deno"
    if name in ("ruby", "perl"):
        return "eval_e"
    return None


_PERL_BARE_DELETE_RE = re.compile(
    r"(?<![\w.])(?:unlink|rmdir)(?:\s*\(|\s*['\"]|\s+(?:[$@%]|q[qwx]?\W))"
)
# All openings before the first '}' share the same suffix. Consume that
# whole candidate even if the suffix fails, keeping the original first
# opening (including nested text) for the alias parser.
_NODE_DESTRUCTURING_RE = re.compile(r"\{([^}]*)")
_NODE_NAMED_IMPORT_RE = re.compile(r"\bimport\s+\{([^}]*)")
_NODE_FS_ASSIGNMENT_RE = re.compile(
    r"\}\s*=\s*(?:await\s+)?(?:require|import)\s*\(\s*['\"`](?:node:)?fs(?:/promises)?['\"`]\s*\)(?:\s*\.\s*promises)?")
_NODE_FS_FROM_RE = re.compile(
    r"\}\s+from\s+['\"](?:node:)?fs(?:/promises)?['\"]")
_NODE_FS_DELETE_NAMES = frozenset({
    "rm", "rmSync", "unlink", "unlinkSync", "rmdir", "rmdirSync",
})


def _callable_expr_re(name: str, *, allow_dollar: bool = False) -> str:
    """Match `name(`, `(name)(`, or `((name))(` without matching `.name(`."""
    esc = re.escape(name)
    neg = r"(?<![\w.$])" if allow_dollar else r"(?<![\w.])"
    return (
        neg
        + r"(?:\(\s*\(\s*" + esc + r"\s*\)\s*\)|\(\s*" + esc + r"\s*\)|" + esc + r")"
        + r"\s*\("
    )


def _from_import_bindings(code: str, module: str) -> List[Tuple[str, str]]:
    """Return (local_name, source_name) pairs from `from module import ...`."""
    bindings: List[Tuple[str, str]] = []
    pattern = re.compile(
        r"\bfrom\s+" + re.escape(module) + r"\s+import\s*(?:\(([^)]*)\)|([^#\n;]*))",
        re.DOTALL,
    )
    for match in pattern.finditer(code):
        raw = match.group(1) if match.group(1) is not None else match.group(2)
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            if " as " in part:
                src, alias = [piece.strip() for piece in part.split(" as ", 1)]
            else:
                src = part.split()[0]
                alias = src
            if re.fullmatch(r"[A-Za-z_]\w*", src) and re.fullmatch(r"[A-Za-z_]\w*", alias):
                bindings.append((alias, src))
    return bindings


def _python_imported_delete(code: str, masked: str) -> bool:
    """Catch imported, aliased, parenthesized, spaced, and star-imported os deletes."""
    delete_names = {"remove", "unlink", "rmdir", "removedirs"}
    bound_aliases: List[str] = [
        alias for alias, src in _from_import_bindings(code, "os")
        if src in delete_names
    ]
    if re.search(r"\bfrom\s+os\s+import\s+\*", code):
        bound_aliases.extend(sorted(delete_names))
    for alias in bound_aliases:
        if re.search(_callable_expr_re(alias), masked):
            return True
    for match in re.finditer(r"(?:\bimport\s+[^#\n;]*?\b|,\s*)os\s+as\s+([A-Za-z_]\w*)", code):
        alias = match.group(1)
        esc = re.escape(alias)
        if re.search(
            r"(?<![\w.])(?:\(\s*" + esc + r"\s*\)|" + esc + r")"
            r"\s*\.\s*(?:remove|unlink|rmdir|removedirs)\s*\(",
            masked,
        ):
            return True
    return False


def _node_imported_fs_delete(code: str, masked: str) -> bool:
    """Catch CommonJS destructured and ESM imported fs deletion calls."""
    bindings: List[Tuple[str, str]] = []
    for match in _NODE_DESTRUCTURING_RE.finditer(code):
        if not _NODE_FS_ASSIGNMENT_RE.match(code, match.end()):
            continue
        for part in match.group(1).split(","):
            part = part.strip()
            if not part:
                continue
            if ":" in part:
                src, alias = [piece.strip() for piece in part.split(":", 1)]
                alias = alias.split("=", 1)[0].strip()
            else:
                src = part.split("=", 1)[0].strip()
                alias = src
            if re.fullmatch(r"[A-Za-z_$][\w$]*", src) and re.fullmatch(r"[A-Za-z_$][\w$]*", alias):
                bindings.append((alias, src))
    for match in _NODE_NAMED_IMPORT_RE.finditer(code):
        if not _NODE_FS_FROM_RE.match(code, match.end()):
            continue
        for part in match.group(1).split(","):
            part = part.strip()
            if not part:
                continue
            if " as " in part:
                src, alias = [piece.strip() for piece in part.split(" as ", 1)]
            else:
                src = part
                alias = src
            if re.fullmatch(r"[A-Za-z_$][\w$]*", src) and re.fullmatch(r"[A-Za-z_$][\w$]*", alias):
                bindings.append((alias, src))
    for alias, src in bindings:
        if src in _NODE_FS_DELETE_NAMES:
            if re.search(_callable_expr_re(alias, allow_dollar=True), masked):
                return True
    if re.search(r"""(?:require|import)\s*\(\s*['"`](?:node:)?fs(?:/promises)?['"`]\s*\)""", code):
        if re.search(r"(?<![\w.$])(?:\(\s*)?(?:rmSync|unlinkSync|rmdirSync)(?:\s*\))?\s*\(", masked):
            return True
    return False


def _inline_script_smell(code: str, kind: Optional[str] = None) -> bool:
    if not code:
        return False
    masked = _mask_code_strings(code)
    if _INLINE_SCRIPT_DELETE_RE.search(masked):
        return True
    if _INLINE_EVAL_RE.search(masked) and (
            _INLINE_SCRIPT_DELETE_RE.search(code) or DESTRUCTIVE_SMELL_RE.search(code)):
        return True
    if _INLINE_EXEC_SUBPROCESS_RE.search(masked) and DESTRUCTIVE_SMELL_RE.search(code):
        return True
    if kind in (None, "python") and _python_imported_delete(code, masked):
        return True
    if kind in (None, "node") and _node_imported_fs_delete(code, masked):
        return True
    if kind in (None, "eval_e") and _PERL_BARE_DELETE_RE.search(masked):
        return True
    return False


def _inline_script_payload(kind: str, rest: List[str]) -> Optional[str]:
    """Extract only executed inline code argument(s), never script files or data args."""
    if kind == "python":
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "--" or tok == "-" or not tok.startswith("-"):
                return None
            if tok == "-c":
                return rest[i + 1] if i + 1 < len(rest) else ""
            if tok.startswith("-c") and len(tok) > 2:
                return tok[2:]
            if tok == "-m" or tok.startswith("-m"):
                return None
            if tok in ("-W", "-X"):
                i += 2
                continue
            i += 1
        return None
    if kind == "node":
        chunks: List[str] = []
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "--" or not tok.startswith("-"):
                break
            if tok in ("-e", "--eval", "-p", "--print"):
                if i + 1 < len(rest):
                    chunks.append(rest[i + 1])
                i += 2
                continue
            if tok.startswith(("--eval=", "--print=")):
                chunks.append(tok.split("=", 1)[1])
                i += 1
                continue
            if tok in _NODE_VALUE_OPTS:
                i += 2
                continue
            i += 1
        return "\n".join(chunks) if chunks else None
    if kind == "deno":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 1
        if i >= len(rest) or rest[i] != "eval":
            return None
        # `deno eval [OPTIONS] <CODE_ARG> [-- <SCRIPT_ARGS>...]` executes ONLY
        # the first positional <CODE_ARG>; later tokens are data in Deno.args.
        j = i + 1
        after_dd = False
        while j < len(rest):
            tok = rest[j]
            if not after_dd and tok == "--":
                after_dd = True
                j += 1
                continue
            if not after_dd and tok.startswith("-"):
                if tok in _DENO_VALUE_OPTS:
                    j += 2
                else:
                    j += 1
                continue
            return tok if tok != "-" else None
        return None
    if kind == "eval_e":
        chunks = []
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "--" or not tok.startswith("-"):
                break
            if tok in ("-e", "-E"):
                if i + 1 < len(rest):
                    chunks.append(rest[i + 1])
                i += 2
                continue
            if tok.startswith(("-e", "-E")) and len(tok) > 2:
                chunks.append(tok[2:])
            i += 1
        return "\n".join(chunks) if chunks else None
    return None


def _reads_stdin_as_code(kind: str, rest: List[str]) -> bool:
    """True when an interpreter segment executes code arriving on stdin."""
    if kind == "python":
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "-":
                return True
            if tok == "--" or not tok.startswith("-"):
                return False
            if tok in ("-c", "-m") or tok.startswith(("-c", "-m")):
                return False
            if tok in ("-W", "-X"):
                i += 2
                continue
            i += 1
        return True
    if kind == "node":
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "-":
                return True
            if tok == "--" or not tok.startswith("-"):
                return False
            if tok in ("-e", "--eval", "-p", "--print") or tok.startswith(("--eval=", "--print=")):
                return False
            if tok in _NODE_VALUE_OPTS:
                i += 2
                continue
            i += 1
        return True
    if kind == "deno":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 1
        if i >= len(rest) or rest[i] != "eval":
            return False
        j = i + 1
        after_dd = False
        while j < len(rest):
            tok = rest[j]
            if not after_dd and tok == "--":
                after_dd = True
                j += 1
                continue
            if not after_dd and tok.startswith("-"):
                j += 2 if tok in _DENO_VALUE_OPTS else 1
                continue
            return tok == "-"
        return True
    if kind == "eval_e":
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "-":
                return True
            if tok == "--" or not tok.startswith("-"):
                return False
            if tok in ("-e", "-E") or tok.startswith(("-e", "-E")):
                return False
            i += 1
        return True
    return False


def _piped_inline_script_spec(tokens: List[str]) -> Optional[OpSpec]:
    """Check pipelines feeding program text into an interpreter reading code from stdin."""
    segments: List[List[str]] = []
    seps: List[str] = []
    cur: List[str] = []
    for tok in tokens:
        if tok in SEPARATORS:
            segments.append(cur)
            seps.append(tok)
            cur = []
        else:
            cur.append(tok)
    segments.append(cur)
    for idx, sep in enumerate(seps):
        if sep != "|":
            continue
        up_raw = segments[idx]
        down_raw = segments[idx + 1] if idx + 1 < len(segments) else []
        up, _, _ = _unwrap_shell_prefixes(up_raw)
        down, _, _ = _unwrap_shell_prefixes(down_raw)
        if not up or not down:
            continue
        kind = _script_interpreter_kind(down[0])
        if kind is None or not _reads_stdin_as_code(kind, down[1:]):
            continue
        up_head = _portable_command_name(up[0], casefold=True)
        payload = " ".join(up[1:]) if up_head in ("echo", "printf") else " ".join(up)
        if _inline_script_smell(payload, kind=kind):
            return _unknown_op("inline script with destructive file-deletion API arrives via stdin")
    return None


def _inline_script_spec(segment: List[str]) -> Optional[OpSpec]:
    if not segment:
        return None
    kind = _script_interpreter_kind(segment[0])
    if kind is None:
        return None
    payload = _inline_script_payload(kind, segment[1:])
    if payload is None or not _inline_script_smell(payload, kind=kind):
        return None
    head = _portable_command_name(segment[0], casefold=True)
    spec = OpSpec(op=head, kind=KIND_UNKNOWN, undeterminable=True,
                  targets=[payload[:200]])
    spec.note("inline script execution with destructive file-deletion API; "
              "use safe_delete or Cleanup Copilot instead")
    return spec


def _heredoc_interpreter_specs(cmd: str) -> List[OpSpec]:
    """Inspect heredoc bodies fed directly to an executing interpreter (not cat/tee)."""
    specs: List[OpSpec] = []
    cursor = 0
    while True:
        match = HEREDOC_OP_RE.search(cmd, cursor)
        if not match:
            return specs
        tag = match.group(2)
        nl = cmd.find("\n", match.end())
        if nl == -1:
            cursor = match.end()
            continue
        terminator = re.compile(r"^\s*" + re.escape(tag) + r"\s*$", re.MULTILINE)
        end_m = terminator.search(cmd, nl + 1)
        body = cmd[nl + 1:end_m.start()] if end_m else cmd[nl + 1:]
        cursor = end_m.end() if end_m else len(cmd)

        line_start = cmd.rfind("\n", 0, match.start()) + 1
        prefix = cmd[line_start:match.start()]
        for sep in ("&&", "||", ";", "|"):
            pos = prefix.rfind(sep)
            if pos != -1:
                prefix = prefix[pos + len(sep):]
        try:
            words = shlex.split(prefix)
        except ValueError:
            words = prefix.split()
        words, _, _ = _unwrap_shell_prefixes(words)
        if not words:
            continue
        head = _portable_command_name(words[0], casefold=True)
        if head in INTERPRETER_CMDS and _matches_destructive_smell(body):
            spec = OpSpec(op=head, kind=KIND_UNKNOWN, undeterminable=True)
            spec.note("heredoc shell execution with destructive smell")
            specs.append(spec)
        elif _script_interpreter_kind(words[0]) is not None and _inline_script_smell(
            body, kind=_script_interpreter_kind(words[0])
        ):
            spec = OpSpec(op=head, kind=KIND_UNKNOWN, undeterminable=True)
            spec.note("heredoc inline script with destructive file-deletion API; "
                      "use safe_delete or Cleanup Copilot instead")
            specs.append(spec)


def _classify_posix(cmd: str) -> Tuple[List[OpSpec], Optional[str]]:
    """POSIX lexer with explicit shell command boundaries."""
    heredoc_specs = _heredoc_interpreter_specs(cmd)
    text = strip_heredocs(cmd)
    if "\\" in text and _WINDOWS_COMMAND_RE.search(text):
        # The cmd-style backslash rewrite is safe only for a standalone
        # Windows verb. Rewriting a compound line changes POSIX `rm a\ b`
        # into a different target. Refuse mixed syntax rather than inspect
        # bytes different from those the host shell will execute.
        if re.search(r"[;&|\n]", text):
            reason = "mixed Windows delete and POSIX command separators"
            return [_parse_error_spec(reason)], reason
        text = _normalize_windows_separators(text)
    try:
        lex_tokens = _posix_lex(text)
    except ValueError as exc:
        return [_parse_error_spec(str(exc))], str(exc)
    if not lex_tokens:
        return [], None
    tokens = [tok.value for tok in lex_tokens]

    # The lexer deliberately does not execute nested shell programs. A
    # destructive command hidden in substitution, or piped as program text
    # to an interpreter, has no safely enumerable target set.
    if (_has_active_shell_substitution(text)
            and _matches_destructive_smell(text)):
        return [_unknown_op(
            "destructive command inside shell substitution")], None
    if (re.search(r"\|\s*(?:/[^\s|;&]+/)?(?:sh|bash|zsh|ksh)\b", text)
            and _matches_destructive_smell(text)):
        return [_unknown_op("shell program arrives via stdin")], None
    piped_inline = _piped_inline_script_spec(tokens)
    if piped_inline is not None:
        return [piped_inline], None

    specs: List[OpSpec] = list(heredoc_specs)
    cd_positions: List[int] = []
    creation_positions: List[int] = []

    def emit(spec: OpSpec, index: int) -> None:
        spec.segment_index = index
        specs.append(spec)

    raw_token_segments = _split_segments_tokens(lex_tokens)
    raw_segments = [[t.value for t in seg_toks] for seg_toks in raw_token_segments]
    command_segments: List[List[str]] = [[] for _ in raw_segments]
    for index, (segment, seg_tokens) in enumerate(zip(raw_segments, raw_token_segments)):
        seg, from_xargs, prefix_uncertain = _unwrap_shell_prefixes(segment)
        if prefix_uncertain:
            opaque = " ".join(segment)
            if (DESTRUCTIVE_PREFILTER_RE.search(opaque) or
                    DESTRUCTIVE_PREFILTER_RE_WINDOWS.search(opaque)):
                emit(_unknown_op(
                    "command wrapper options have ambiguous arity"), index)
            continue
        if not seg:
            continue
        # Preserve per-token brace provenance aligned to the unwrapped tail of
        # this segment only (never leaking across sibling segments or quotes).
        offset = len(segment) - len(seg)
        cmd_tokens = seg_tokens[offset:]
        braced_indices = {
            pos for pos, tok in enumerate(cmd_tokens) if tok.unquoted_braces
        }
        command_segments[index] = seg
        head = _basename(seg[0])

        if cmd_tokens and cmd_tokens[0].unquoted_braces:
            candidates = _expand_head_brace_candidates(cmd_tokens[0])
            if any(_basename(cand).lower() in _BRACE_HAZARD_VERBS for cand in candidates):
                emit(_unknown_op(
                    "unquoted brace expansion can select a destructive command"), index)
                continue

        if head == "cd":
            cd_positions.append(index)
        elif head in CREATION_CMDS or _has_create_redirect(seg):
            creation_positions.append(index)

        if head in INTERPRETER_CMDS:
            inner = " ".join(seg[1:])
            if _matches_destructive_smell(inner):
                spec = OpSpec(op=head, kind=KIND_UNKNOWN, undeterminable=True,
                              targets=[inner[:200]])
                spec.note("indirect shell execution with destructive smell")
                emit(spec, index)
            continue

        inline_spec = _inline_script_spec(seg)
        if inline_spec is not None:
            emit(inline_spec, index)
            continue

        if head in FS_DELETE_CMDS:
            emit(_parse_fs_delete(head, seg, from_xargs, braced_indices=braced_indices), index)
        elif head in WINDOWS_DELETE_CMDS:
            spec = _parse_windows_delete(head, seg)
            if any(pos in braced_indices for pos in range(1, len(seg))):
                spec.undeterminable = True
                spec.note("target uses unquoted brace expansion")
            emit(spec, index)
        elif head == "find":
            emit(_parse_find(seg), index)
        elif head == "git":
            spec = _parse_git(seg)
            if spec.kind == KIND_GIT_RESET_HARD and len(seg) != len(segment):
                spec.undeterminable = True
                spec.note("hard reset wrappers may change its Git context")
            if spec.kind != KIND_OTHER and any(
                pos in braced_indices for pos in range(1, len(seg))
            ):
                spec.undeterminable = True
                spec.note("target uses unquoted brace expansion")
            emit(spec, index)
        # anything else: kind OTHER, intentionally ignored by policy

    for spec in specs:
        spec.dialect = dialects.DIALECT_POSIX
    _append_dialect_mismatches(
        specs, command_segments, dialects.DIALECT_POSIX)
    _apply_shape_rules(specs, cd_positions, creation_positions,
                       len(raw_segments))
    return [s for s in specs if s.kind != KIND_OTHER], None


def _attribute_targets(spec: OpSpec) -> None:
    """Per-target facts (wildcard / interpolation) for a dialect op.

    The POSIX path did this inside `_parse_fs_delete`; dialect classifiers
    only enumerate targets, so the shared attribution lives here. A target
    like `%BUILD_DIR%/x` or `$env:TEMP` is not a path the guard may
    resolve, and a target like `*.log` is a set the *tool* expands - both
    must reach policy as uncertainty, never as a filename.
    """
    for target in spec.targets:
        if _has_glob(target):
            spec.wildcard = True
        if dialects.has_interpolation(target):
            spec.undeterminable = True
            spec.note(f"target '{target}' contains variable/substitution")


def _classify_windows_dialect(cmd: str, dialect: str
                              ) -> Tuple[List[OpSpec], Optional[str]]:
    """Native Windows dialects: lex, map effects, then shared annotations.

    Rewriting target separators after tokenization gives the shared
    boundary/glob machinery one host-independent representation. Windows
    accepts `/`, while leaving `\\` in the fact makes Linux and Windows CI
    disagree about the same command.

    Shape rules (docs/history/friction.md F1/F2) apply to Windows lines too: `cd`
    and the interpreter prefix set are shared shell concepts, so F1 means
    the same thing in cmd and PowerShell.
    """
    stream = dialects.tokenize(cmd, dialect)
    if not stream.ok:
        return [_parse_error_spec(stream.error or "parse error", dialect)], \
            stream.error
    specs = dialects.classify_stream(stream)
    cd_positions: List[int] = []
    creation_positions: List[int] = []
    for index, segment in enumerate(stream.segments):
        head = _basename(segment[0]).lower()
        if head in ("cd", "chdir", "set-location", "sl", "pushd", "popd"):
            cd_positions.append(index)
        elif (head.lower() in CREATION_CMDS
              or head.lower() in CMD_CREATION_CMDS
              or _has_create_redirect(segment)):
            creation_positions.append(index)
        inline_spec = _inline_script_spec(segment)
        if inline_spec is not None:
            inline_spec.segment_index = index
            specs.append(inline_spec)
    for spec in specs:
        spec.dialect = dialect
        spec.targets = [t.replace("\\", "/") for t in spec.targets]
        _attribute_targets(spec)
    _append_dialect_mismatches(specs, stream.segments, dialect)
    _apply_shape_rules(specs, cd_positions, creation_positions,
                       len(stream.segments))
    return [s for s in specs if s.kind != KIND_OTHER], None


def classify_command(cmd: str, dialect: str = dialects.DEFAULT_DIALECT
                     ) -> Tuple[List[OpSpec], Optional[str]]:
    """Parse one shell command line into destructive OpSpecs.

    `dialect` selects the lexical front end: `posix` (default), `cmd`, or
    `powershell`. Native POSIX command semantics remain stable, while the
    shared vocabulary floor may newly refuse a known destructive command
    that the selected grammar could not classify. Unknown dialect names
    raise ValueError rather than silently falling back to POSIX - parsing a
    Windows command line with the POSIX lexer is the exact failure the
    dialect layer exists to prevent.

    Heredoc bodies are stripped before POSIX parsing (they are written
    payload, not commands - see docs/history/friction.md F5).

    Returns (specs, parse_error). Segments that are not destructive are
    returned as kind=OTHER and ignored by policy. A parse_error (unbalanced
    quoting) yields one undeterminable UNKNOWN spec - fail closed.
    """
    resolved = dialects.normalize_dialect(dialect)
    if resolved == dialects.DIALECT_POSIX:
        return _classify_posix(cmd)
    return _classify_windows_dialect(cmd, resolved)
