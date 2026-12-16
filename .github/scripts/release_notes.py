#!/usr/bin/env python3
"""Render source-relative Markdown links for a tagged GitHub Release."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from release_channel import release_channel


ROOT = Path(__file__).resolve().parents[2]
INLINE = re.compile(r"(!?\[[^\]\n]*\]\()(<[^>\n]+>|[^\s)]+)([^\n)]*\))")
REFERENCE = re.compile(r"^(\s*\[[^\]]+\]:\s*)(<[^>\n]+>|\S+)(.*)$")
CODE = re.compile(r"(`+).*?\1(?!`)")
HTML_MEDIA = re.compile(r"<(?:img|source)\b[^>]*>", re.IGNORECASE)
MEDIA_ATTR = re.compile(r"""(\b(?:src|srcset)\s*=\s*)(["'])([^"']+)\2""", re.IGNORECASE)


def render_notes(notes: Path, root: Path, repository: str, version: str) -> str:
    release_channel(version)
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII) is None:
        raise ValueError("repository must be owner/name")
    root, notes = root.resolve(), notes.resolve()
    source = notes.read_text(encoding="utf-8")
    tracked = set(subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=root).decode().split("\0"))

    def destination(token, image=False):
        angled = token.startswith("<")
        target = token[1:-1] if angled else token
        url = urlsplit(target)
        if url.scheme or url.netloc or not url.path:
            return token
        path = unquote(url.path)
        local = ((root / path.lstrip("/")) if path.startswith("/")
                 else (notes.parent / path)).resolve()
        if not local.is_relative_to(root):
            raise ValueError(f"release link leaves the repository: {target}")
        relative = local.relative_to(root).as_posix()
        exists_in_tag = (relative in tracked if local.is_file() else
                         local.is_dir() and any(p.startswith(relative + "/") for p in tracked))
        if not exists_in_tag:
            raise ValueError(f"release link has no tracked target: {target}")
        prefix = (f"https://raw.githubusercontent.com/{repository}/{quote(version, safe='')}/"
                  if image else f"https://github.com/{repository}/blob/{quote(version, safe='')}/")
        rendered = prefix + quote(relative, safe="/")
        rendered = urlunsplit((*urlsplit(rendered)[:3], url.query, url.fragment))
        return "<" + rendered + ">" if angled else rendered

    def rewrite_media_attr(match):
        prefix, quote_char, value = match[1], match[2], match[3]
        if prefix.lower().startswith("srcset"):
            items = []
            for candidate in value.split(","):
                stripped = candidate.strip()
                if not stripped:
                    continue
                parts = stripped.split(None, 1)
                url_part = destination(parts[0], image=True)
                items.append(url_part if len(parts) == 1 else f"{url_part} {parts[1]}")
            return f"{prefix}{quote_char}{', '.join(items)}{quote_char}"
        return f"{prefix}{quote_char}{destination(value, image=True)}{quote_char}"

    def inline(text):
        parts = []
        cursor = 0
        while cursor < len(text):
            candidates = []
            for kind, pattern in (("code", CODE), ("link", INLINE), ("media", HTML_MEDIA)):
                found = pattern.search(text, cursor)
                if found is not None:
                    candidates.append((found.start(), kind, found))
            if not candidates:
                parts.append(text[cursor:])
                break
            _, kind, match = min(candidates, key=lambda item: item[0])
            parts.append(text[cursor:match.start()])
            if kind == "code":
                parts.append(match[0])
            elif kind == "link":
                parts.extend((match[1], destination(match[2], match[1].startswith("!")), match[3]))
            else:
                parts.append(MEDIA_ATTR.sub(rewrite_media_attr, match[0]))
            cursor = match.end()
        return "".join(parts)

    result = []
    fence = None
    for line in source.splitlines(keepends=True):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            result.append(line)
            continue
        if fence is None:
            reference = REFERENCE.match(line.rstrip("\r\n"))
            if reference:
                ending = line[len(line.rstrip("\r\n")):]
                line = reference[1] + destination(reference[2]) + reference[3] + ending
            else:
                line = inline(line)
        result.append(line)
    return "".join(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    notes = args.notes or args.root / "docs/releases" / f"release-notes-{args.version}.md"
    if args.output.resolve() == notes.resolve():
        parser.error("output must differ from the source release notes")
    try:
        rendered = render_notes(notes, args.root, args.repository, args.version)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"release notes: {error}\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(f"Rendered release notes for {args.version}; tracked link targets checked")


if __name__ == "__main__":
    main()
