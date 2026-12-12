#!/usr/bin/env python3
"""Publisher-owned, idempotent tags/releases. Called only after registry verification."""
from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

import release_notes

# Release-please writes no changelog (skip-changelog), so a release's notes list its commits instead.
COMMIT_PAGES = 5


def _version_key(version: str) -> tuple[int, int, int] | None:
    parts = version.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def previous_tag(tags: list[str], tag: str, version: str) -> str | None:
    """The highest tag of the same package below this version, or None."""
    current = _version_key(version)
    if current is None or not tag.endswith(version):
        return None
    prefix = tag[: -len(version)]
    best = None
    for candidate in tags:
        if not candidate.startswith(prefix):
            continue
        key = _version_key(candidate[len(prefix):])
        if key is None or key >= current:
            continue
        if best is None or key > best[0]:
            best = (key, candidate)
    return best[1] if best else None


def _gh_api(*args: str) -> str:
    return subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=60, check=True).stdout


def release_commits(repo: str, tag: str, version: str, sha: str, path: str | None) -> tuple[str | None, list[str] | None]:
    """The previous tag and the commit subjects since it that touch ``path``, newest first, or (None, None)."""
    prefix = tag[: -len(version)] if tag.endswith(version) else None
    if not prefix:
        return None, None
    refs = _gh_api("--paginate", f"repos/{repo}/git/matching-refs/tags/{prefix}", "--jq", ".[].ref").split()
    since = previous_tag([r.removeprefix("refs/tags/") for r in refs], tag, version)
    if since is None:
        return None, None
    since_date = _gh_api(f"repos/{repo}/commits/{since}", "--jq", ".commit.committer.date").strip()
    if not since_date:
        return None, None
    query = f"repos/{repo}/commits?sha={sha}&per_page=100" + (f"&path={path}" if path else "")
    subjects: list[str] = []
    for page in range(1, COMMIT_PAGES + 1):
        rows = _gh_api(f"{query}&page={page}", "--jq",
                       '.[] | [.commit.committer.date, (.commit.message | split("\\n")[0])] | @tsv').splitlines()
        if not rows:
            return since, subjects
        for row in rows:
            date, _, subject = row.partition("\t")
            if date <= since_date:
                return since, subjects
            subjects.append(subject)
    # The previous tag is further back than the pages read: do not present a partial list as complete.
    return None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True)
    parser.add_argument("--dist")
    args = parser.parse_args()
    tag, name, version = (os.environ[k] for k in ("TAG", "NAME", "VERSION"))
    if subprocess.run(["gh", "release", "view", tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        print(f"Release {tag} already exists")
        return
    changelog = Path(os.environ.get("CHANGELOG") or "__no_changelog__")
    text = changelog.read_text() if changelog.is_file() else None
    since = commits = None
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo and (text is None or release_notes.section(text, version) is None):
        package_dir = str(changelog.parent) if os.environ.get("CHANGELOG") else ""
        try:
            since, commits = release_commits(repo, tag, version, os.environ["GITHUB_SHA"],
                                             package_dir if package_dir not in ("", ".") else None)
        except Exception as exc:  # Notes are best effort: a failed lookup must not stop the release.
            print(f"Commit list for {tag} unavailable: {type(exc).__name__}")
            since = commits = None
    notes = release_notes.notes(name, version, changelog_text=text, install=args.install,
                                changelog_path=str(changelog) if changelog.is_file() else None,
                                commits=commits, since=since)
    path = Path(os.environ["RUNNER_TEMP"]) / "release-notes.md"
    path.write_text(notes)
    command = ["gh", "release", "create", tag, "--target", os.environ["GITHUB_SHA"],
               "--title", f"{name} {version}", "--notes-file", str(path), "--latest=false"]
    # An existing registry version need not match this checkout byte-for-byte. Never attach
    # newly built artifacts to its historical release; only new uploads get asset attachments.
    if args.dist and os.environ.get("REGISTRY_PUBLISHED") != "true":
        command += [str(p) for p in sorted(Path(args.dist).glob("*")) if p.is_file()]
    subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
