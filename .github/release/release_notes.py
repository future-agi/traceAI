#!/usr/bin/env python3
"""The GitHub release notes of one package version: its CHANGELOG section, plus the install line.

    python3 .github/release/release_notes.py NAME VERSION [--changelog PATH] [--install "pip install ..."]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HEADING = re.compile(r"^##\s+\[?v?(?P<version>[0-9][^\]\s]*)\]?.*$", re.M)


def section(text: str, version: str) -> str | None:
    """The body under ``## [version]`` (Keep a Changelog) or ``## version ...``, or None."""
    heads = list(HEADING.finditer(text))
    for i, h in enumerate(heads):
        if h.group("version") == version:
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            return text[h.end():end].strip() or None
    return None


MAX_COMMITS = 50

# An @handle in a commit subject; not one inside an email address or code span.
MENTION = re.compile(r"(?<![\w`])@([A-Za-z0-9][\w-]*)")


def quiet_mentions(subject: str) -> str:
    """``subject`` with each @handle shown as inline code, so the published
    release notes do not notify that account."""
    return MENTION.sub(r"`@\1`", subject)


def commit_list(commits: list[str], since: str) -> str:
    """The commit subjects of a release as a Markdown list, newest first."""
    if not commits:
        return f"_No commits to this package since `{since}`._"
    shown = [f"- {quiet_mentions(subject)}" for subject in commits[:MAX_COMMITS]]
    if len(commits) > MAX_COMMITS:
        shown.append(f"- … and {len(commits) - MAX_COMMITS} more")
    return f"Changes since `{since}`:\n\n" + "\n".join(shown)


def notes(name: str, version: str, *, changelog_text: str | None, install: str, changelog_path: str | None = None,
          commits: list[str] | None = None, since: str | None = None) -> str:
    """The CHANGELOG section for the version; without one, the commits since ``since`` when they are known."""
    body = section(changelog_text, version) if changelog_text else None
    where = f" (`{changelog_path}`)" if changelog_path else ""
    if body is None and commits is not None and since:
        body = commit_list(commits, since)
    if body is None:
        body = f"_This version has no CHANGELOG entry{where}; see the commits since the previous tag._"
    return f"{body}\n\n**Install:** `{install}`\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("version")
    ap.add_argument("--changelog", help="the package's CHANGELOG.md")
    ap.add_argument("--install", required=True, help="the install command to print")
    args = ap.parse_args(argv)
    text = Path(args.changelog).read_text() if args.changelog and Path(args.changelog).is_file() else None
    sys.stdout.write(notes(args.name, args.version, changelog_text=text, install=args.install, changelog_path=args.changelog if text else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
