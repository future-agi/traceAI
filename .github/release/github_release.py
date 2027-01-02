#!/usr/bin/env python3
"""Publisher-owned, idempotent tags/releases. Called only after registry verification."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import release_notes

# Release-please writes no changelog (skip-changelog), so a release's notes list its commits instead.
COMMIT_PAGES = 5
CREATE_ATTEMPTS = 5
CREATE_PAUSE = 15  # seconds, times the number of the attempt: 2.5 minutes in all
# gh's words for a server error or a broken connection. A refusal (4xx) is not tried again.
GITHUB_FAILED = re.compile(r"HTTP 5\d\d|error connecting|connection (?:reset|refused)|timeout|\bEOF\b", re.I)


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


def _iso_minus_one_second(timestamp: str) -> str:
    dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(timezone.utc)
    return (dt - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def release_commits(repo: str, tag: str, version: str, sha: str, path: str | None) -> tuple[str | None, list[str] | None]:
    """The previous tag and the commit subjects since it that touch ``path``, newest first, or (None, None)."""
    prefix = tag[: -len(version)] if tag.endswith(version) else None
    if not prefix:
        return None, None
    refs = _gh_api("--paginate", f"repos/{repo}/git/matching-refs/tags/{prefix}", "--jq", ".[].ref").split()
    since = previous_tag([r.removeprefix("refs/tags/") for r in refs], tag, version)
    if since is None:
        return None, None

    # Use GitHub's compare range (since...sha) so commits merged after the previous tag
    # are included regardless of their committer date.
    compared: list[tuple[str, str, str]] = []
    total_commits: int | None = None
    for page in range(1, COMMIT_PAGES + 1):
        raw = _gh_api(
            f"repos/{repo}/compare/{since}...{sha}?per_page=100&page={page}",
            "--jq",
            '{status: .status, total_commits: .total_commits, commits: [.commits[] | [.sha, .commit.committer.date, (.commit.message | split("\\n")[0])]]}',
        )
        data = json.loads(raw)
        if data.get("status") not in ("ahead", "identical"):
            return None, None
        total_commits = int(data.get("total_commits", 0))
        if total_commits == 0:
            return since, []
        if total_commits > COMMIT_PAGES * 100:
            # The pages cannot hold them all, so there is no list: do not spend the other requests.
            return None, None
        batch = data.get("commits") or []
        for item in batch:
            compared.append((item[0], item[1], item[2]))
        if len(compared) >= total_commits or not batch:
            break
    if total_commits is None or len(compared) < total_commits:
        # GitHub compare truncates above 250 commits or pages were exhausted: do not present a partial list.
        return None, None

    if not path:
        return since, [subject for _, _, subject in reversed(compared)]

    oldest_date = min(c_date for _, c_date, _ in compared)
    since_param = _iso_minus_one_second(oldest_date)
    query = f"repos/{repo}/commits?sha={sha}&path={path}&since={since_param}&per_page=100"
    path_shas: set[str] = set()
    completed = False
    for page in range(1, COMMIT_PAGES + 1):
        rows = _gh_api(f"{query}&page={page}", "--jq", ".[].sha").splitlines()
        if not rows:
            completed = True
            break
        path_shas.update(rows)
        if len(rows) < 100:
            completed = True
            break
    if not completed:
        return None, None
    return since, [subject for c_sha, _, subject in reversed(compared) if c_sha in path_shas]


def release_state(tag: str) -> str | None:
    """"public", "draft", or None when GitHub shows no release for ``tag``."""
    shown = subprocess.run(["gh", "release", "view", tag, "--json", "isDraft", "--jq", ".isDraft"],
                           capture_output=True, text=True)
    if shown.returncode != 0:
        return None
    return "draft" if shown.stdout == "true\n" else "public"


def create_release(tag: str, command: list[str]) -> None:
    """Run ``gh release create``, again after a pause when GitHub itself failed.

    One package's server error must not stop the packages after it. gh makes a draft, uploads the
    files and then publishes the draft, so an attempt can leave a draft, or a finished release
    although the answer was an error.
    """
    for attempt in range(1, CREATE_ATTEMPTS + 1):
        created = subprocess.run(command, stderr=subprocess.PIPE, text=True)
        if created.returncode == 0:
            return
        print(created.stderr, file=sys.stderr, flush=True)
        if attempt == CREATE_ATTEMPTS or not GITHUB_FAILED.search(created.stderr):
            # Another writer, or an answer that got lost: a public release is what was wanted.
            if release_state(tag) == "public":
                print(f"Release {tag} is there")
                return
            raise SystemExit(f"GitHub did not create the release {tag}")
        time.sleep(CREATE_PAUSE * attempt)
        state = release_state(tag)
        if state == "public":
            print(f"Release {tag} is there")
            return
        if state == "draft":
            subprocess.run(["gh", "release", "delete", tag, "--yes"], check=False)  # keeps the tag
        print(f"Creating the release {tag} again ({attempt + 1}/{CREATE_ATTEMPTS})", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True)
    parser.add_argument("--dist")
    args = parser.parse_args()
    tag, name, version = (os.environ[k] for k in ("TAG", "NAME", "VERSION"))
    state = release_state(tag)
    if state == "public":
        print(f"Release {tag} already exists")
        return
    if state == "draft":
        # Left by a run that was stopped before it could publish the draft.
        subprocess.run(["gh", "release", "delete", tag, "--yes"], check=True)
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
    create_release(tag, command)


if __name__ == "__main__":
    main()
