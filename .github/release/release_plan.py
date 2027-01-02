#!/usr/bin/env python3
"""Read-only release inventory and registry plan for all six SDK ecosystems.

--check validates Python and npm runtime versions and release-please coverage without network.
--offline inventories publishable packages without registry calls. --only NAME ...
limits the plan (ECOSYSTEM:NAME selects one registry when a name exists in more than one). --root allows a separate source tree. No command publishes anything.
The release publisher, not release-please, owns tags and GitHub releases.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).resolve().parent / "config.json"
PYTHON_CORE = {"fi-instrumentation-otel"}
TS_CORE = {"@traceai/fi-core", "@traceai/fi-semantic-conventions"}
ECOSYSTEMS = ("python", "typescript", "java", "go", "nuget", "ruby")
VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.M)
# npm packages that report their own version at runtime keep it in a VERSION or
# INSTRUMENTATION_VERSION constant somewhere under src/ (tests excluded).
TS_VERSION_RE = re.compile(r'^\s*(?:export\s+)?const\s+(?:VERSION|INSTRUMENTATION_VERSION)\s*=\s*["\']([^"\']+)["\']', re.M)
MAVEN_NS = {"m": "http://maven.apache.org/POM/4.0.0"}
# A version a pom outside the reactor pins with a release-please marker, e.g. the Spring AI consumer.
JAVA_MARKED_RE = re.compile(r">([^<>\s]+)</[\w.:-]+>\s*<!--\s*x-release-please-version\s*-->")


def pypi_normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def import_name(pyproject_text: str, pkg_dir: Path) -> str | None:
    """Find a module without executing package code."""
    data = tomllib.loads(pyproject_text)
    poetry = data.get("tool", {}).get("poetry", {})
    candidates = [p["include"] for p in poetry.get("packages", []) if "include" in p]
    hatch = data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {})
    candidates += [p.split("/")[-1] for p in hatch.get("packages", [])]
    for candidate in candidates:
        if (pkg_dir / candidate).is_dir() or (pkg_dir / "src" / candidate).is_dir():
            return candidate
    return None


def declared_versions(pkg_dir: Path, module: str | None) -> dict[str, str]:
    out = {}
    if module:
        for base in (pkg_dir / module, pkg_dir / "src" / module):
            for f in sorted(set(base.rglob("version.py")) | set(base.rglob("__init__.py"))):
                if f.is_file() and (match := VERSION_RE.search(f.read_text())):
                    out[str(f.relative_to(pkg_dir))] = match.group(1)
    return out


def declared_ts_versions(pkg_dir: Path) -> dict[str, str]:
    out = {}
    for f in sorted((pkg_dir / "src").rglob("*.ts")):
        rel = f.relative_to(pkg_dir)
        if "__tests__" in rel.parts or f.name.endswith((".test.ts", ".spec.ts", ".d.ts")):
            continue
        if match := TS_VERSION_RE.search(f.read_text()):
            out[str(rel)] = match.group(1)
    return out


def declared_java_versions(java: Path) -> dict[str, str]:
    out = {}
    for f in sorted(java.rglob("pom.xml")):
        rel = f.relative_to(java)
        if "target" in rel.parts:
            continue
        if match := JAVA_MARKED_RE.search(f.read_text()):
            out[str(rel)] = match.group(1)
    return out


def python_packages(root: Path = REPO_ROOT) -> list[dict]:
    out = []
    for f in sorted((root / "python").rglob("pyproject.toml")):
        d = f.parent
        text = f.read_text()
        data = tomllib.loads(text)
        pkg = data.get("project", data.get("tool", {}).get("poetry", {}))
        name, version = pkg.get("name"), pkg.get("version")
        if not name or not version:
            continue
        module = import_name(text, d)
        out.append({
            "ecosystem": "python", "name": name, "version": version,
            "dir": str(d.relative_to(root)), "import_name": module,
            # Core uses the non-recursive simple strategy with explicit updaters.
            # The python/ root catches manifest-only dependency/security fixes too.
            "release_path": str(d.relative_to(root)),
            "tag": f"{pypi_normalize(name)}-v{version}", "core": name in PYTHON_CORE,
            "changelog": str((d / "CHANGELOG.md").relative_to(root)) if (d / "CHANGELOG.md").is_file() else None,
            "declared": declared_versions(d, module),
        })
    return out


def typescript_packages(root: Path = REPO_ROOT) -> list[dict]:
    out = []
    files = sorted((root / "typescript" / "packages").glob("*/package.json"))
    names = {json.loads(f.read_text()).get("name") for f in files}
    for f in files:
        pkg = json.loads(f.read_text())
        if pkg.get("private") or not pkg.get("name") or not pkg.get("version"):
            continue
        name, d = pkg["name"], f.parent
        out.append({
            "ecosystem": "typescript", "name": name, "version": pkg["version"],
            "dir": str(d.relative_to(root)),
            "tag": f"npm-{name.lstrip('@').replace('/', '-')}-v{pkg['version']}",
            # Include internal edges even when declared with an ordinary semver
            # range, not only workspace:*. Dev-only edges do not affect delivery.
            "workspace_dependencies": sorted({dep for section in ("dependencies", "optionalDependencies", "peerDependencies")
                                               for dep in pkg.get(section, {}) if dep in names}),
            "core": name in TS_CORE,
            "changelog": str((d / "CHANGELOG.md").relative_to(root)) if (d / "CHANGELOG.md").is_file() else None,
            "declared": declared_ts_versions(d),
        })
    return out


GO_REPO_PREFIX = "github.com/future-agi/traceAI/go/"
GO_FLOORS = ".github/release/go_module_floors.json"


def go_modules(root: Path) -> list[Path]:
    """The go.mod files that are published: one per go/<module>, and any deeper module
    named in release-please-config.json. Unpublished test modules (go/auto/sdkcompat) are not."""
    found = {f for f in (root / "go").glob("*/go.mod")}
    config = root / "release-please-config.json"
    if config.is_file():
        for path in json.loads(config.read_text()).get("packages", {}):
            if path.startswith("go/") and (root / path / "go.mod").is_file():
                found.add(root / path / "go.mod")
    return sorted(found)


def _go_directives(text: str, keyword: str) -> list[list[str]]:
    """The fields of every `keyword ...` line of a go.mod, in single-line and block form."""
    rows, block = [], False
    for raw in text.splitlines():
        line = raw.split("//")[0].strip()
        if not line:
            continue
        if block:
            if line == ")":
                block = False
            else:
                rows.append(line.split())
        elif line == keyword + " (":
            block = True
        elif line.startswith(keyword + " "):
            rows.append(line[len(keyword):].split())
    return rows


def _version_tuple(version: str) -> tuple[int, int, int]:
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", version)
    return tuple(int(x) for x in match.groups()) if match else (0, 0, 0)


def go_release_blockers(root: Path, package: dict) -> list[str]:
    """Reasons a Go module must not be tagged: a replace directive that points into the working tree,
    or a requirement on another module of this repository that is not newer than the floor in
    go_module_floors.json (the last release without the APIs this module uses). Consumers ignore
    the replace directives of the modules they depend on, so such a tag would not build for them."""
    mod = root / package["dir"] / "go.mod"
    if not mod.is_file():
        return []
    text = mod.read_text()
    blockers = []
    for fields in _go_directives(text, "replace"):
        if "=>" in fields and len(fields[fields.index("=>") + 1:]) < 2:  # no version after the target: a path
            blockers.append(f"{package['dir']}/go.mod: replace {' '.join(fields)} points into the working tree and is not releasable")
    floors_file = root / GO_FLOORS
    floors = json.loads(floors_file.read_text()).get(package["dir"], {}) if floors_file.is_file() else {}
    for fields in _go_directives(text, "require"):
        if len(fields) >= 2 and fields[0] in floors and not _version_tuple(fields[1]) > _version_tuple(floors[fields[0]]):
            blockers.append(f"{package['dir']}/go.mod: requires {fields[0]} {fields[1]}, which lacks the APIs this module uses; "
                            f"it needs a release newer than {floors[fields[0]]}")
    return blockers


def pending_go_problems(root: Path) -> list[str]:
    """Checks for Go modules that are not yet releasable, and for Go modules that claim to be.

    A module listed in go_module_floors.json is known to be pending: it stays out of
    release-please-config.json and the manifest (so no release PR bumps a module that cannot be
    tagged, which would leave the merged PR pending and stop every later release PR), and it must
    leave the list in the same change that adds it to the config. A Go module in the config must
    be taggable, for the same reason."""
    floors_file = root / GO_FLOORS
    floors = {k: v for k, v in json.loads(floors_file.read_text()).items() if not k.startswith("_")} if floors_file.is_file() else {}
    config_file = root / "release-please-config.json"
    config = json.loads(config_file.read_text()).get("packages", {}) if config_file.is_file() else {}
    problems = []
    for path in sorted(floors):
        if not (root / path / "go.mod").is_file():
            problems.append(f"{path}: listed in {GO_FLOORS} but has no go.mod")
        elif path in config:
            problems.append(f"{path}: is in the release config while {GO_FLOORS} lists it as not yet releasable; keep it in one place")
        elif not go_release_blockers(root, {"dir": path}):
            problems.append(f"{path}: is releasable now; remove it from {GO_FLOORS} and add it to release-please-config.json and the manifest (initial version 0.1.0)")
    for path in sorted(p for p in config if p.startswith("go/") and p not in floors and (root / p / "go.mod").is_file()):
        blockers = go_release_blockers(root, {"dir": path})
        if blockers:
            problems.append(f"{path}: is in the release config but cannot be tagged ({blockers[0]}); its merged release PR would stay pending and stop later release PRs")
    return problems


def other_packages(root: Path = REPO_ROOT) -> list[dict]:
    out = []
    pom = root / "java/pom.xml"
    if pom.is_file():
        p = ET.fromstring(pom.read_text())
        version = p.findtext("m:version", namespaces=MAVEN_NS)
        group = p.findtext("m:groupId", namespaces=MAVEN_NS)
        artifact = p.findtext("m:artifactId", namespaces=MAVEN_NS)
        artifacts = [artifact]
        for module in p.findall("m:modules/m:module", MAVEN_NS):
            child = ET.parse(root / "java" / module.text / "pom.xml").getroot()
            artifacts.append(child.findtext("m:artifactId", namespaces=MAVEN_NS))
        out.append({"ecosystem": "java", "name": f"{group}:{artifact}", "version": version,
                    "dir": "java", "tag": f"java-v{version}", "core": False,
                    "group": group, "artifacts": artifacts, "changelog": "java/CHANGELOG.md",
                    "declared": declared_java_versions(root / "java")})
    manifest_path = root / ".release-please-manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    for f in go_modules(root):
        module = re.search(r"^module\s+(\S+)", f.read_text(), re.M).group(1)
        path = str(f.parent.relative_to(root))
        version = manifest.get(path, "0.1.0")
        out.append({"ecosystem": "go", "name": module, "version": version,
                    "dir": path, "tag": f"{path}/v{version}", "core": False,
                    "changelog": f"{path}/CHANGELOG.md" if (f.parent / "CHANGELOG.md").is_file() else None})
    # The startup hook's own folder also holds its private runtime and SDK projects; only the
    # project in the folder's top level is a package.
    for folder in ("csharp/src/FIInstrumentation", "csharp/src/TraceAI.AutoInstrumentation"):
        for f in sorted((root / folder).glob("*.csproj")):
            p = ET.fromstring(f.read_text())
            name, version = p.findtext(".//PackageId"), p.findtext(".//Version")
            out.append({"ecosystem": "nuget", "name": name, "version": version,
                        "dir": str(f.parent.relative_to(root)), "project": str(f.relative_to(root)),
                        "tag": f"nuget-{name}-v{version}", "core": False,
                        "changelog": str(f.parent.relative_to(root)) + "/CHANGELOG.md"})
    # Read version declarations without evaluating gemspecs or Ruby package code.
    ruby_gemspec = root / "ruby/traceai-auto.gemspec"
    if ruby_gemspec.is_file():
        match = re.search(r'^\s*s\.version\s*=\s*["\']([^"\']+)["\']', ruby_gemspec.read_text(), re.M)
        if not match:
            raise ValueError(f"{ruby_gemspec}: missing Ruby gem version")
        version = match.group(1)
        out.append({"ecosystem": "ruby", "name": "traceai-auto", "version": version,
                    "dir": "ruby", "tag": f"ruby-traceai-auto-v{version}",
                    "core": False, "changelog": None})
    ruby_version = root / "ruby/roast/lib/traceai/roast/version.rb"
    if ruby_version.is_file():
        match = re.search(r'^\s*VERSION\s*=\s*["\']([^"\']+)["\']', ruby_version.read_text(), re.M)
        if not match:
            raise ValueError(f"{ruby_version}: missing Ruby gem VERSION")
        version = match.group(1)
        out.append({"ecosystem": "ruby", "name": "traceai-roast", "version": version,
                    "dir": "ruby/roast", "tag": f"ruby-traceai-roast-v{version}",
                    "core": False, "changelog": None})
    ruby_openai_gemspec = root / "ruby/traceai-openai/traceai-openai.gemspec"
    if ruby_openai_gemspec.is_file():
        text = ruby_openai_gemspec.read_text()
        name_match = re.search(r"^\s*spec\.name\s*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        version_match = re.search(r"^\s*spec\.version\s*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        if not name_match or not version_match:
            raise ValueError(f"{ruby_openai_gemspec}: missing Ruby gem name or version")
        name, version = name_match.group(1), version_match.group(1)
        declared = {ruby_openai_gemspec.name: version}
        source = ruby_openai_gemspec.parent / "lib/traceai/openai.rb"
        if source.is_file():
            runtime = re.search(r"^\s*VERSION\s*=\s*['\"]([^'\"]+)['\"]", source.read_text(), re.M)
            if runtime:
                declared[str(source.relative_to(ruby_openai_gemspec.parent))] = runtime.group(1)
        out.append({"ecosystem": "ruby", "name": name, "version": version,
                    "dir": "ruby/traceai-openai", "tag": f"ruby-{name}-v{version}",
                    "core": False, "changelog": "ruby/traceai-openai/CHANGELOG.md", "declared": declared})
    return out


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text()) if path.is_file() else {"skip": {}}


def skip_reason(skip: dict, package: dict) -> str | None:
    """The configured reason a package is not published: an "<ecosystem>:<name>" entry for that registry alone (one name
    can be a package in two ecosystems), else a plain name entry for every ecosystem."""
    return skip.get(f"{package['ecosystem']}:{package['name']}", skip.get(package["name"]))


def consistency_problems(packages: list[dict]) -> list[str]:
    problems, seen, tags = [], {}, {}
    for p in packages:
        key = f"{p['ecosystem']}:{pypi_normalize(p['name']) if p['ecosystem'] == 'python' else p['name']}"
        if key in seen:
            problems.append(f"{p['dir']}: name {p['name']} is also used by {seen[key]}")
        seen[key] = p["dir"]
        # The tag also names the build artifact and the GitHub release, so it must be unique across ecosystems.
        if p["tag"] in tags:
            problems.append(f"{p['dir']}: tag {p['tag']} is also used by {tags[p['tag']]}")
        tags[p["tag"]] = p["dir"]
        for rel, v in p.get("declared", {}).items():
            if v != p["version"]:
                symbol, manifest = {"typescript": ("VERSION", "package.json"), "java": ("the marked traceAI version", "java/pom.xml")}.get(
                    p["ecosystem"], ("__version__", "pyproject.toml"))
                problems.append(f"{p['dir']}/{rel}: {symbol} is {v} but {manifest} says {p['version']}")
    return problems


def coverage_problems(root: Path, packages: list[dict]) -> list[str]:
    config_file = root / "release-please-config.json"
    if not config_file.is_file():
        return []  # Small unit-test fixtures and dev trees before bootstrap.
    cfg = json.loads(config_file.read_text())["packages"]
    versions = json.loads((root / ".release-please-manifest.json").read_text())
    problems = []
    for p in packages:
        path = p.get("release_path", p["dir"])
        if path not in cfg or path not in versions:
            problems.append(f"{path}: missing release-please config or manifest entry")
        for rel in p.get("declared", {}):
            f = root / p["dir"] / rel
            scoped_rel = str(f.relative_to(root / path))
            if "x-release-please-version" not in f.read_text():
                problems.append(f"{f.relative_to(root)}: missing release-please version marker")
            extra_files = {e if isinstance(e, str) else e.get("path") for e in cfg.get(path, {}).get("extra-files", [])}
            if scoped_rel not in extra_files:
                problems.append(f"{p['dir']}/{rel}: missing release-please extra-file")
    return problems + pending_go_problems(root)


ASK_ATTEMPTS = 4
ASK_PAUSE = 5  # seconds, times the number of the attempt


def _ask(req, read):
    """``read(response)`` for ``req``, or None for 404.

    The plan asks about 200 questions, so one time-out or server error is asked again. Any other
    answer, and the last failure, is raised: authentication failures, rate limits and server
    errors must never mean 'not published'.
    """
    for attempt in range(1, ASK_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return read(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code < 500 or attempt == ASK_ATTEMPTS:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == ASK_ATTEMPTS:
                raise
        time.sleep(ASK_PAUSE * attempt)


def _get_json(url: str) -> dict | list[dict] | None:
    return _ask(urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "traceAI-release-plan"}), json.load)


def published_versions(p: dict, *, strict: bool = True) -> set[str] | None:
    eco = p["ecosystem"]
    if eco == "python":
        d = _get_json(f"https://pypi.org/pypi/{p['name']}/json")
        return {version for version, files in d["releases"].items() if files} if d else None
    if eco == "typescript":
        d = _get_json("https://registry.npmjs.org/" + p["name"].replace("/", "%2F"))
        return set(d.get("versions", {})) if d else None
    if eco == "nuget":
        d = _get_json(f"https://api.nuget.org/v3-flatcontainer/{p['name'].lower()}/index.json")
        return set(d["versions"]) if d else None
    if eco == "ruby":
        d = _get_json(f"https://rubygems.org/api/v1/versions/{p['name']}.json")
        return {entry["number"] for entry in d} if d is not None else None
    if eco == "go":
        # Go proxy escaping: every uppercase letter becomes ! plus lowercase.
        module = re.sub(r"[A-Z]", lambda m: "!" + m.group().lower(), p["name"])
        d = _get_json(f"https://proxy.golang.org/{module}/@v/v{p['version']}.info")
        return {p["version"]} if d else None
    if eco == "java":
        # Query canonical repository files rather than the eventually consistent search index.
        # Verification (strict) needs every reactor artifact served. The plan's skip decision
        # (strict=False) needs only the parent: the reactor is one Central deployment, Central never
        # accepts a second upload of a published version, and a module added later ships with the
        # next reactor version.
        def on_central(artifact):
            url = f"https://repo.maven.apache.org/maven2/{p['group'].replace('.', '/')}/{artifact}/{p['version']}/{artifact}-{p['version']}.pom"
            return _ask(url, lambda r: True) is True
        parent, *modules = p["artifacts"]  # other_packages lists the reactor parent first
        if not on_central(parent):
            return None
        if not strict:
            return {p["version"]}
        if any(not on_central(a) for a in modules):
            return None
        return {p["version"]}
    raise ValueError(f"Unknown ecosystem: {eco}")


def selected(only: set[str], package: dict) -> bool:
    """Whether --only names this package, by NAME or by ECOSYSTEM:NAME."""
    return package["name"] in only or f"{package['ecosystem']}:{package['name']}" in only


def selection_problems(packages: list[dict], only: set[str] | None) -> list[str]:
    """A plain NAME in --only must not select one name in two registries (for example PyPI and NuGet)."""
    ecosystems: dict[str, set[str]] = {}
    for p in packages:
        if only and p["name"] in only:
            ecosystems.setdefault(p["name"], set()).add(p["ecosystem"])
    return [f"--only {name} matches packages in {', '.join(sorted(ecos))}; select one with "
            + " or ".join(f"{eco}:{name}" for eco in sorted(ecos))
            for name, ecos in sorted(ecosystems.items()) if len(ecos) > 1]


def plan(packages: list[dict], config: dict, *, offline: bool = False, only: set[str] | None = None, include_published: bool = False, root: Path = REPO_ROOT) -> dict:
    problems = selection_problems(packages, only)
    if problems:
        raise ValueError("; ".join(problems))
    out = {eco: [] for eco in ECOSYSTEMS}
    out["skipped"] = []
    skip = config.get("skip", {})
    for p in packages:
        if only and not selected(only, p):
            continue
        reason = skip_reason(skip, p)
        if reason is not None:
            out["skipped"].append({"name": p["name"], "reason": reason})
            continue
        if p["ecosystem"] == "go":
            blockers = go_release_blockers(root, p)
            if blockers:
                out["skipped"].append({"name": p["name"], "reason": "not tagged: " + "; ".join(blockers)})
                continue
        if p["ecosystem"] == "java" and (p["group"] != "com.futureagi" or "SNAPSHOT" in p["version"]):
            out["skipped"].append({"name": p["name"], "reason": "Central requires com.futureagi release coordinates; merge the Java release-profile PR first"})
            continue
        if p["ecosystem"] == "java":
            # A held module is built and tested with the reactor but not deployed (its release profile
            # sets skipPublishing), so the Central checks must not wait for it.
            hold = config.get("hold_artifacts", {})
            names = {a: f"{p['group']}:{a}" for a in p.get("artifacts", [])}
            held = [a for a, name in names.items() if name in hold]
            p = {**p, "artifacts": [a for a in names if a not in held], "held_artifacts": held}
            out["skipped"].extend({"name": names[a], "reason": hold[names[a]]} for a in held)
        if not offline:
            have = published_versions(p, strict=False)
            published = have is not None and p["version"] in have
            if published and not include_published:
                out["skipped"].append({"name": p["name"], "reason": f"{p['version']} is already published"})
                continue
            p = {**p, "first_release": have is None, "registry_published": published}
            if p["ecosystem"] == "python":
                p["pypi_bootstrap"] = p["name"] in set(config.get("pypi_bootstrap_token", []))
        out[p["ecosystem"]].append({k: v for k, v in p.items() if k not in ("declared", "ecosystem")})
    for eco in ECOSYSTEMS:
        out[eco].sort(key=lambda e: (not e["core"], e["name"].lower()))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--include-published", action="store_true", help="include existing registry versions for tag/release reconciliation")
    ap.add_argument("--only", nargs="*", metavar="NAME", help="NAME, or ECOSYSTEM:NAME when a name exists in more than one ecosystem")
    ap.add_argument("--go-gate", metavar="DIR", help="exit 1 unless the Go module in DIR can be tagged")
    ap.add_argument("--root", default=str(REPO_ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root)
    if args.go_gate:
        package = {"dir": args.go_gate.rstrip("/")}
        blockers = go_release_blockers(root, package)
        for blocker in blockers:
            print(f"release: {blocker}", file=sys.stderr)
        return 1 if blockers else 0
    packages = python_packages(root) + typescript_packages(root) + other_packages(root)
    problems = consistency_problems(packages) + coverage_problems(root, packages)
    if problems:
        for problem in problems:
            print(f"release: {problem}", file=sys.stderr)
        return 1
    if args.check:
        print(f"release: {len(packages)} packages, versions and coverage consistent", file=sys.stderr)
        return 0
    only = set(args.only or []) or None
    problems = selection_problems(packages, only)
    if problems:
        for problem in problems:
            print(f"release: {problem}", file=sys.stderr)
        return 2
    result = plan(packages, load_config(), offline=args.offline, only=only, include_published=args.include_published, root=root)
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
