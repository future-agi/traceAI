"""``fi-instrument``: run a program with Future AGI tracing, and inspect or set up an environment.

    fi-instrument python app.py          run a program with the agent loaded (also: fi-instrument run ...)
    fi-instrument doctor                 configuration, integrations and collector check
    fi-instrument bootstrap [--install]  find libraries without their traceAI package and install them
    fi-instrument init-config            write a futureagi.toml template
    fi-instrument validate               check the configuration and keys; exit 1 on a problem
"""

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from fi_instrumentation.auto import _manager
from fi_instrumentation.auto._config import CONFIG_TEMPLATE, DEFAULT_CONFIG_FILE, AutoConfig, ConfigError, resolve
from fi_instrumentation.auto._omega import validate_omega_settings

SITECUSTOMIZE_DIR = Path(__file__).resolve().parent / "_sitecustomize"
# Windows has no exec: os.execve starts a new process and ends this one, so the shell would
# return at once and lose the program's exit code.
_WINDOWS = os.name == "nt"
COMMANDS = ("run", "doctor", "bootstrap", "init-config", "validate")
NOT_TRACED_HINT = ("Libraries marked missing_instrumentor are not traced yet: this version traces a library only "
                   "through its traceAI package. Run `fi-instrument bootstrap --install`, then restart the app.")
# What each destination needs, what to check when it refuses the keys, and where its address comes from.
_DESTINATION_VARIABLES = {
    "futureagi": ("FI_API_KEY and FI_SECRET_KEY", "FI_API_KEY/FI_SECRET_KEY and FI_BASE_URL/FI_TRACES_URL", "FI_TRACES_URL / FI_BASE_URL"),
    "omega": ("OMEGA_OTLP_ENDPOINT and OMEGA_OTLP_TOKEN", "OMEGA_OTLP_TOKEN and OMEGA_OTLP_ENDPOINT", "OMEGA_OTLP_ENDPOINT"),
}


def _destination(settings: AutoConfig) -> Tuple[str, dict]:
    """The address and the headers of the selected destination, checked without a request.

    Raises:
        ConfigError: the address cannot be read or is not allowed, or a header cannot be sent.
    """
    endpoint = settings.export_endpoint()
    if settings.destination != "omega":
        return endpoint, {}
    headers = validate_omega_settings(settings)[1]
    try:
        "".join(headers.values()).encode("latin-1")
    except UnicodeEncodeError:
        raise ConfigError("omega_token / OMEGA_OTLP_TOKEN has a character that a request header cannot carry") from None
    return endpoint, headers


_BARE_PYTHON_NAMES = frozenset({"python", "python.exe", "python3", "python3.exe"})


def _resolve_program(name: str, env: dict) -> str:
    """Resolve the program to launch, preferring the active venv interpreter for bare ``python``."""
    has_sep = "/" in name or "\\" in name
    if not has_sep and name.lower() in _BARE_PYTHON_NAMES:
        venv = env.get("VIRTUAL_ENV")
        if venv:
            candidates = (
                [Path(venv) / "Scripts" / "python.exe"]
                if _WINDOWS
                else [Path(venv) / "bin" / name, Path(venv) / "bin" / "python"]
            )
            for candidate in candidates:
                if candidate.is_file():
                    return str(candidate)
        if sys.executable and (sys.prefix != sys.base_prefix or (Path(sys.prefix) / "pyvenv.cfg").is_file()):
            if Path(sys.executable).is_file():
                return sys.executable
    return shutil.which(name, path=env.get("PATH")) or name


def _run(argv: Sequence[str]) -> int:
    if not argv:
        print("fi-instrument: give the program to run, e.g. fi-instrument python app.py", file=sys.stderr)
        return 2
    env = dict(os.environ)
    # Python processes started with this environment (the program and its children) load
    # the agent at interpreter start, then the application's own sitecustomize.
    paths = [str(SITECUSTOMIZE_DIR)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["FI_AUTO_INSTRUMENT"] = "true"
    program = _resolve_program(argv[0], env)
    try:
        if _WINDOWS:
            return _wait_for([program, *argv[1:]], env)
        os.execve(program, list(argv), env)
    except OSError as error:
        print(f"fi-instrument: cannot run {argv[0]}: {error}", file=sys.stderr)
        return 127
    return 0  # pragma: no cover - execve does not return


def _wait_for(command: List[str], env: dict) -> int:
    """Run the program as a child and return its exit code (Windows).

    Ctrl+C in the console reaches the program as well. fi-instrument ignores it while it waits,
    so it neither stops nor kills the program: the program runs its own shutdown and the agent's
    exit flush, and its exit code is returned.
    """
    import signal

    child = subprocess.Popen(command, env=env)
    try:
        previous, ignoring = signal.signal(signal.SIGINT, signal.SIG_IGN), True
    except ValueError:  # not the main thread: leave signal handling as it is
        previous, ignoring = None, False
    try:
        return child.wait()
    finally:
        if ignoring:
            signal.signal(signal.SIGINT, signal.SIG_DFL if previous is None else previous)


def check_collector(settings: AutoConfig, timeout: float = 5.0) -> Tuple[bool, str]:
    """Send an empty OTLP export to the selected destination and report whether it was accepted."""
    import requests
    from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY, attach, detach, set_value

    from fi_instrumentation.otel import _guard_future_agi_request, _post_with_keys

    needed, credentials, addresses = _DESTINATION_VARIABLES[settings.destination]
    if not settings.has_export_route:
        return False, settings.export_off or f"{needed} are not set"
    try:
        endpoint, keys = _destination(settings)
    except ConfigError as error:
        return False, str(error)
    if settings.destination != "omega":
        keys = (
            {"X-Api-Key": settings.api_key or "", "X-Secret-Key": settings.secret_key or ""}
            if _guard_future_agi_request(endpoint, named=True, base=settings.collector_base_url)
            else {}
        )
    token = attach(set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
    try:
        response = _post_with_keys(
            endpoint,
            bool(keys),
            data=b"",
            headers={"Content-Type": "application/x-protobuf", **keys},
            timeout=timeout,
        )
    except requests.RequestException as error:
        return False, f"{endpoint} unreachable: {type(error).__name__}"
    finally:
        detach(token)
    code = response.status_code
    if code in (401, 403):
        from urllib.parse import urlparse as _urlparse
        _host = _urlparse(endpoint).netloc or endpoint
        return False, f"{endpoint} (host {_host}) rejected the keys (HTTP {code}); check {credentials}"
    if code == 404 or code >= 500:
        return False, f"{endpoint} answered HTTP {code}; check {addresses}"
    if code >= 400:
        return True, f"{endpoint} is reachable and did not reject the keys (HTTP {code} for an empty export)"
    return True, f"{endpoint} accepted a test export (HTTP {code})"


def _grpc_note(settings: AutoConfig) -> Optional[str]:
    """Why gRPC export would send nothing with these addresses. The agent's default HTTP export is not affected."""
    from fi_instrumentation.settings import grpc_endpoint_beside, grpc_off_message, other_host

    addresses = (settings.base_url, settings.collector_base_url)
    if settings.destination != "futureagi" or grpc_endpoint_beside(*addresses) is not None:
        return None
    return grpc_off_message(other_host(*addresses) or "")


def _doctor(args: argparse.Namespace) -> int:
    try:
        settings = resolve(config_file=args.config)
    except ConfigError as error:
        print(f"Configuration error: {error}")
        return 1
    statuses = _manager.plan(settings)
    collector = None if args.offline else check_collector(settings)
    if args.json:
        print(json.dumps({
            "config": settings.masked(),
            "integrations": [s.as_dict() for s in statuses],
            "grpc": _grpc_note(settings),
            "collector": None if collector is None else {"ok": collector[0], "detail": collector[1]},
        }, indent=2, default=str))
        return 0 if collector is None or collector[0] else 1
    print("Configuration:")
    for key, entry in settings.masked().items():
        print(f"  {key:<32} {entry['value']!s:<32} ({entry['source']})")
    print()
    print(_manager.format_report(statuses, include_absent=args.all))
    if any(s.status == _manager.MISSING_INSTRUMENTOR for s in statuses):
        print()
        print(NOT_TRACED_HINT)
    if note := _grpc_note(settings):
        print()
        print(f"Note: {note}")
    if collector is not None:
        print()
        print(("Collector: OK, " if collector[0] else "Collector: PROBLEM, ") + collector[1])
    if not settings.has_export_route:
        print()
        print(settings.export_off or f"Set {_DESTINATION_VARIABLES[settings.destination][0]} to start exporting traces.")
    return 0 if collector is None or collector[0] else 1


# Libraries in these categories are often used for other things (redis for caching, a web
# framework without AI routes), so bootstrap suggests them only with --all.
_OPT_IN_CATEGORIES = ("vector_db", "web")


def _contrib_pin() -> str:
    """``==<version>`` of the installed opentelemetry-instrumentation, as opentelemetry-bootstrap pins.

    The web server packages are released together with it; an unpinned install could move
    opentelemetry-instrumentation, the semantic conventions or the API/SDK the app relies on.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return "==" + version("opentelemetry-instrumentation")
    except PackageNotFoundError:
        return ""


def _missing_packages(settings: AutoConfig, include_all: bool) -> List[str]:
    packages = []
    for status in _manager.plan(settings):
        if status.status != _manager.MISSING_INSTRUMENTOR:
            continue
        if status.category in _OPT_IN_CATEGORIES and not include_all:
            continue
        package = status.package
        if status.category == "web" and package.startswith("opentelemetry-instrumentation-"):
            package += _contrib_pin()
        if package not in packages:
            packages.append(package)
    return packages


def _install_command(packages: Sequence[str]) -> List[str]:
    """Install into this interpreter's environment, with pip, or with uv when pip is absent."""
    uv = shutil.which("uv")
    if importlib.util.find_spec("pip") is None and uv:
        return [uv, "pip", "install", "--python", sys.executable, *packages]
    return [sys.executable, "-m", "pip", "install", *packages]


def _bootstrap(args: argparse.Namespace) -> int:
    try:
        settings = resolve(config_file=args.config)
    except ConfigError as error:
        print(f"Configuration error: {error}")
        return 1
    packages = _missing_packages(settings, include_all=args.all)
    if not packages:
        print("Every installed library already has its traceAI package.")
        return 0
    command = _install_command(packages)
    if not args.install:
        print("These installed libraries are not traced until their traceAI packages are installed:")
        print("  " + " ".join(command))
        print("Run `fi-instrument bootstrap --install` to install them.")
        return 0
    print("Running: " + " ".join(command))
    return subprocess.call(command)


def _init_config(args: argparse.Namespace) -> int:
    path = Path(args.path or DEFAULT_CONFIG_FILE)
    if path.exists() and not args.force:
        print(f"{path} already exists; pass --force to overwrite it.")
        return 1
    project = args.project or Path.cwd().name
    # The template holds the quotes; the reader takes JSON string escapes and splits the file
    # at every Unicode line separator.
    escaped = json.dumps(project, ensure_ascii=False)[1:-1]
    for separator in ("\x85", "\u2028", "\u2029"):
        escaped = escaped.replace(separator, f"\\u{ord(separator):04x}")
    path.write_text(CONFIG_TEMPLATE.format(project_name=escaped), encoding="utf-8")
    print(f"Wrote {path}. Set FI_API_KEY and FI_SECRET_KEY in the environment, then run: fi-instrument python app.py")
    return 0


def _validate(args: argparse.Namespace) -> int:
    try:
        settings = resolve(config_file=args.config)
    except ConfigError as error:
        print(f"Invalid: {error}")
        return 1
    if note := _grpc_note(settings):
        print(f"Note: {note}")
    if args.offline:
        if settings.export_off:
            print(f"Invalid: {settings.export_off}")
            return 1
        if not settings.has_export_route:
            missing = "keys" if settings.destination == "futureagi" else _DESTINATION_VARIABLES[settings.destination][0]
            print(f"Configuration is valid; {missing} are not set.")
            return 1
        try:
            _destination(settings)
        except ConfigError as error:
            print(f"Invalid: {error}")
            return 1
        print("Configuration is valid.")
        return 0
    ok, detail = check_collector(settings)
    print(("Valid: " if ok else "Invalid: ") + detail)
    return 0 if ok else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fi-instrument", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run a program with the agent loaded")
    run.add_argument("program", nargs=argparse.REMAINDER)
    doctor = sub.add_parser("doctor", help="show configuration, integrations and collector status")
    doctor.add_argument("--json", action="store_true", help="machine-readable output")
    doctor.add_argument("--all", action="store_true", help="also list libraries that are not installed")
    doctor.add_argument("--offline", action="store_true", help="skip the collector check")
    doctor.add_argument("--config", help="config file (default: FI_CONFIG_FILE or ./futureagi.toml)")
    boot = sub.add_parser("bootstrap", help="find (and install) traceAI packages for installed libraries")
    boot.add_argument("--install", action="store_true", help="install them into this environment")
    boot.add_argument("--all", action="store_true",
                      help="also cover vector databases and web servers (request spans)")
    boot.add_argument("--config", help="config file")
    init = sub.add_parser("init-config", help="write a futureagi.toml template")
    init.add_argument("--project", help="project name (default: this directory's name)")
    init.add_argument("--path", help=f"where to write it (default: {DEFAULT_CONFIG_FILE})")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    validate = sub.add_parser("validate", help="check configuration and keys")
    validate.add_argument("--offline", action="store_true", help="do not contact the collector")
    validate.add_argument("--config", help="config file")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        return _run(argv)
    args = _parser().parse_args(argv)
    if args.command == "run":
        return _run(args.program[1:] if args.program[:1] == ["--"] else args.program)
    handlers = {"doctor": _doctor, "bootstrap": _bootstrap, "init-config": _init_config, "validate": _validate}
    if args.command in handlers:
        return handlers[args.command](args)
    _parser().print_help()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
