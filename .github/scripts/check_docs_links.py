#!/usr/bin/env python3
"""Verify Markdown links and heading anchors in README.md and CONTRIBUTING.md."""

from __future__ import annotations

import argparse
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterable, List, Tuple

LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
HTML_ANCHOR_RE = re.compile(r"""<a\s+[^>]*(?:id|name)=["']([^"']+)["']""", re.I)

BANNED_URL_PATTERNS = (
    (re.compile(r"discord\.gg/futureagi\b", re.I), "expired Discord invite"),
    (re.compile(r"github\.com/future-agi/[^/\s]+/discussions\b", re.I), "repo-scoped /discussions link (use org discussions or issues)"),
)

SKIP_HTTP_HOSTS = (
    "img.shields.io",
    "localhost",
    "127.0.0.1",
    "app.futureagi.com",  # Authenticated SPA behind WAF; probes time out on headless runners
)

SKIP_HTTP_SUBSTRINGS = (
    "YOUR_USERNAME",
    "example.com",
    "your-org",
)


def slugify_github_heading(text: str) -> str:
    """Compute a GitHub-compatible Markdown heading anchor slug."""
    cleaned = re.sub(r"`([^`]*)`", r"\1", text)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = cleaned.strip().lower()
    cleaned = re.sub(r"[^\w\s-]", "", cleaned)
    cleaned = cleaned.replace(" ", "-")
    return cleaned


def extract_anchors(markdown: str) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in markdown.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for am in HTML_ANCHOR_RE.finditer(line):
            anchors.add(am.group(1).strip().lower())
        m = HEADING_RE.match(line)
        if not m:
            continue
        base = slugify_github_heading(m.group(2))
        if not base:
            continue
        seen = counts.get(base, 0)
        counts[base] = seen + 1
        anchors.add(base if seen == 0 else f"{base}-{seen}")
    return anchors


def extract_links(markdown: str) -> List[Tuple[int, str]]:
    links: List[Tuple[int, str]] = []
    in_fence = False
    for lineno, line in enumerate(markdown.splitlines(), 1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in LINK_RE.finditer(line):
            links.append((lineno, match.group(1)))
    return links


def check_http_url(url: str, timeout: float = 15.0) -> Tuple[bool, str]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; traceai-docs-link-check/1.0)"}
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status < 400:
                    return True, str(resp.status)
                if method == "HEAD":
                    continue
                return False, f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 405, 429) and method == "HEAD":
                continue
            if exc.code in (403, 429):
                return True, f"HTTP {exc.code} (bot-protected)"
            return False, f"HTTP {exc.code}"
        except Exception as exc:
            if method == "HEAD":
                continue
            return False, str(exc)
    return False, "unreachable" 


def check_file(path: Path, repo_root: Path, check_http: bool = False) -> List[str]:
    errors: List[str] = []
    text = path.read_text(encoding="utf-8")
    anchors = extract_anchors(text)
    checked_http: dict[str, Tuple[bool, str]] = {}

    for lineno, target in extract_links(text):
        if target.startswith(("mailto:", "tel:")):
            continue
        for pattern, reason in BANNED_URL_PATTERNS:
            if pattern.search(target):
                errors.append(f"{path}:{lineno}: banned link ({reason}): {target}")
        if target.startswith("#"):
            anchor = target[1:].lower()
            if anchor and anchor not in anchors:
                errors.append(f"{path}:{lineno}: missing local anchor #{anchor}")
            continue
        if target.startswith(("http://", "https://")):
            if not check_http:
                continue
            if any(h in target for h in SKIP_HTTP_HOSTS) or any(s in target for s in SKIP_HTTP_SUBSTRINGS):
                continue
            if target not in checked_http:
                checked_http[target] = check_http_url(target)
            ok, detail = checked_http[target]
            if not ok:
                errors.append(f"{path}:{lineno}: dead external URL ({detail}): {target}")
            continue

        rel_part, _, frag = target.partition("#")
        resolved = (path.parent / rel_part).resolve()
        if not resolved.exists():
            errors.append(f"{path}:{lineno}: missing relative path: {target}")
            continue
        if frag and resolved.is_file() and resolved.suffix.lower() == ".md":
            target_anchors = extract_anchors(resolved.read_text(encoding="utf-8"))
            if frag.lower() not in target_anchors:
                errors.append(f"{path}:{lineno}: missing anchor #{frag} in {rel_part}")
    return errors


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check Markdown links in docs files.")
    parser.add_argument("files", nargs="+", help="Markdown files to check")
    parser.add_argument("--check-http", action="store_true", help="Also verify external HTTP/HTTPS URLs")
    args = parser.parse_args(list(argv) if argv is not None else None)

    repo_root = Path.cwd().resolve()
    all_errors: List[str] = []
    for raw in args.files:
        p = Path(raw)
        if not p.exists():
            all_errors.append(f"Missing file: {raw}")
            continue
        all_errors.extend(check_file(p, repo_root, check_http=args.check_http))

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"DOCS_LINKS_OK ({len(args.files)} files checked)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
