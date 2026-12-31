"""Agent settings: arguments, then environment, then ``futureagi.toml``, then defaults."""

import logging
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, get_args

from fi_instrumentation._configuration import (  # noqa: F401  (re-exported)
    CONFIG_FILE_ENV,
    DEFAULT_CONFIG_FILE,
    ConfigError,
    _FALSE,
    _TRUE,
    _as_bool,
    config_path,
    credential_pair,
    env_name,
    load_config_file,
    parse_config_text,
)

logger = logging.getLogger("fi_instrumentation.auto")

_SECRET_KEYS = ("api_key", "secret_key")
_SETTINGS = ("destination", "api_key", "secret_key", "base_url", "traces_url", "omega_endpoint",
             "omega_token", "omega_token_header", "project_name", "project_type", "project_version_name",
             "instrumentations", "disabled_instrumentations", "sample_rate", "debug", "config_file")


def _as_list(value: Any) -> Optional[List[str]]:
    if value is None:
        return None
    items = value if isinstance(value, list) else str(value).split(",")
    return [str(item).strip().lower().replace("-", "_") for item in items if str(item).strip()]


def _source_rank(source: Optional[str]) -> int:
    """Precedence of a setting's source, as resolve() orders them: argument, environment, file, default."""
    if source == "argument":
        return 3
    if source and source.startswith("env "):
        return 2
    if source and source.startswith("file "):
        return 1
    return 0


def _privacy_keys(trace_config: Any) -> List[str]:
    """The TraceConfig settings (hide_inputs, ...), by their config-file names."""
    try:
        return [f.name.lstrip("_") for f in fields(trace_config)]
    except TypeError:
        return []


@dataclass
class AutoConfig:
    destination: str = "futureagi"
    api_key: Optional[str] = None
    secret_key: Optional[str] = None
    base_url: Optional[str] = None
    traces_url: Optional[str] = None
    omega_endpoint: Optional[str] = None
    omega_token: Optional[str] = None
    omega_token_header: Optional[str] = None
    project_name: Optional[str] = None
    project_type: str = "observe"
    project_version_name: Optional[str] = None
    instrumentations: Optional[List[str]] = None
    disabled_instrumentations: List[str] = field(default_factory=list)
    sample_rate: float = 1.0
    debug: bool = False
    sdk_disabled: bool = False
    config_file: Optional[str] = None
    sources: Dict[str, str] = field(default_factory=dict)
    trace_config: Any = None
    # A source set only one of the two keys; that was already reported with one warning.
    incomplete_key_pair: bool = False
    # Why export to Future AGI is off although both keys are set; already reported with one warning.
    export_off: Optional[str] = None

    @property
    def collector_base_url(self) -> Optional[str]:
        """Trace collector base URL: traces_url, unless base_url comes from a higher-precedence source.

        traces_url wins over base_url from the same source (FI_TRACES_URL over FI_BASE_URL), but an
        explicit ``init(base_url=...)`` argument wins over FI_TRACES_URL from the environment.
        """
        if not self.traces_url:
            return self.base_url
        if self.base_url and _source_rank(self.sources.get("base_url")) > _source_rank(self.sources.get("traces_url")):
            return self.base_url
        return self.traces_url

    @property
    def has_credentials(self) -> bool:
        """Both keys are set, and nothing turned export to Future AGI off."""
        return bool(self.api_key and self.secret_key) and not self.export_off

    @property
    def has_omega_destination(self) -> bool:
        """Omega destination is selected with both endpoint and token, and export is not turned off."""
        return self.destination == "omega" and bool(self.omega_endpoint and self.omega_token) and not self.export_off

    @property
    def has_export_route(self) -> bool:
        """The selected destination has what it needs to receive traces."""
        return self.has_omega_destination if self.destination == "omega" else self.has_credentials

    def export_endpoint(self) -> str:
        """The URL the selected destination's exporter sends to.

        Raises:
            ConfigError: the address cannot be read, or the Omega endpoint is missing or not allowed.
        """
        from fi_instrumentation.auto._omega import validate_omega_endpoint
        from fi_instrumentation.otel import _normalized_endpoint

        try:
            if self.destination == "omega":
                return validate_omega_endpoint(self.omega_endpoint or "")
            return _normalized_endpoint(self.collector_base_url)[1]
        except ConfigError:
            raise
        except ValueError as error:
            names = "omega_endpoint / OMEGA_OTLP_ENDPOINT" if self.destination == "omega" else "FI_BASE_URL/FI_TRACES_URL"
            raise ConfigError(f"the address in {names} cannot be read: {error}") from None

    def is_selected(self, name: str, default: bool = True) -> bool:
        name = name.lower()
        if self.sdk_disabled or name in self.disabled_instrumentations:
            return False
        if self.instrumentations is not None:
            return name in self.instrumentations
        return default

    def masked(self) -> Dict[str, Any]:
        """Every setting with its source, safe to show or log.

        The API key is shortened to its first characters; of the secret key only whether it is set.
        """
        out: Dict[str, Any] = {}
        for key in _SETTINGS:
            value = getattr(self, key)
            if key in ("secret_key", "omega_token") and value:
                value = "set"
            elif key in _SECRET_KEYS and value:
                value = value[:4] + "…" if len(value) > 8 else "…"
            elif key == "omega_endpoint" and value:
                from urllib.parse import urlsplit, urlunsplit
                try:
                    parsed = urlsplit(str(value))
                    if not (parsed.scheme and parsed.hostname):
                        raise ValueError("no scheme or host")
                    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
                    netloc = f"{host}:{parsed.port}" if parsed.port else host
                    value = urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
                except ValueError:
                    value = "<invalid URL>"
            out[key] = {"value": value, "source": self.sources.get(key, "default")}
        for key in _privacy_keys(self.trace_config):
            out[key] = {"value": getattr(self.trace_config, key), "source": self.sources.get(key, "default")}
        return out


def _switch_variables() -> frozenset:
    """The environment variables of the privacy switches, the TraceConfig settings that are on or off."""
    from fi_instrumentation.instrumentation.config import TraceConfig

    return frozenset(f.metadata["env_var"] for f in fields(TraceConfig)
                     if f.metadata.get("env_var") and get_args(f.type)[:1] == (bool,))


def _trace_config(file_values: Mapping[str, Any], path: Optional[Path], environ: Mapping[str, str],
                  sources: Dict[str, str]) -> Any:
    """A TraceConfig with the config file's privacy settings.

    Environment variables keep precedence over the file: TraceConfig reads them itself, exactly
    as it does without the agent.
    """
    from fi_instrumentation.instrumentation.config import TraceConfig, _parse_switch

    kwargs: Dict[str, Any] = {}
    for f in fields(TraceConfig):
        key = f.name.lstrip("_")
        env = f.metadata.get("env_var")
        switch = get_args(f.type)[:1] == (bool,)
        raw = environ.get(env) if env else None
        # A switch set to spaces only is unset, as TraceConfig reads it, so the file's value applies.
        if raw not in (None, "") and not (switch and not raw.strip()):
            sources[key] = f"env {env}"
        elif key in file_values:
            value = file_values[key]
            if switch and not isinstance(value, bool):
                # The same rule as the environment: 1 and 0, as numbers too, turn it on and off, an
                # empty value is unset, and any other value hides, with one warning that names the
                # key and the file but not the value.
                value = _parse_switch(value if isinstance(value, str) else str(value), f"{key} in {path}", None)
                if value is None:
                    continue
            kwargs[key] = value
            sources[key] = f"file {path}"
    try:
        return TraceConfig(**kwargs)
    except (TypeError, ValueError) as error:
        # TraceConfig names the setting and the expected type, never the value.
        raise ConfigError(f"{path}: {error}") from None


def file_trace_config(config_file: str) -> Any:
    """The privacy settings alone of a named config file, below those of the environment."""
    path, values = load_config_file(config_file, os.environ, _SETTINGS)
    return _trace_config(values, path, os.environ, {})


def settings_left_out(config: Any, used: Any, config_file: Optional[str]) -> Tuple[str, List[str]]:
    """The config file, and the settings that are on in it, not named in ``config`` and not on in ``used``.

    ``config``, given in code, replaces the privacy settings of the file; ``used`` are the settings in force.
    """
    from fi_instrumentation.instrumentation.config import _SWITCH_OFF, TraceConfig, as_trace_config, given_settings
    from fi_instrumentation.instrumentation._export_settings import is_covered

    try:
        path, values = load_config_file(config_file, os.environ, _SETTINGS)
        named = given_settings(as_trace_config(config))
    except ValueError:  # a ConfigError too: a file that cannot be read was reported by resolve() if it matters
        return "", []
    switches = {f.name.lstrip("_"): f.metadata["env_var"] for f in fields(TraceConfig) if get_args(f.type)[:1] == (bool,)}
    return str(path or ""), [
        name for name, variable in switches.items()
        if str(values.get(name, "")).strip().lower() not in ("", *_SWITCH_OFF)
        and not os.environ.get(variable, "").strip()
        and name not in named and not is_covered(name, used)
    ]


def resolve(overrides: Optional[Mapping[str, Any]] = None, environ: Optional[Mapping[str, str]] = None,
            config_file: Optional[str] = None, *, trace_config: Any = None) -> AutoConfig:
    """Resolve settings with precedence: overrides, environment, config file, defaults.

    The Future AGI keys are resolved as one complete pair per source, in the same order.

    Raises:
        ConfigError: a setting is invalid, or a named config file does not exist.
    """
    environ = os.environ if environ is None else environ
    overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
    # File keys set by a higher-precedence source are not even read, so an invalid file
    # value cannot block a valid argument or environment variable. A privacy switch set to spaces
    # only is unset, as TraceConfig reads it, so it does not hide the file's value.
    switches = _switch_variables()
    shadowed = set(overrides) | {key.lower()[3:] for key, value in environ.items()
                                 if key.startswith("FI_") and value and (key not in switches or value.strip())}
    if trace_config is not None:
        from fi_instrumentation.instrumentation.config import as_trace_config

        try:
            trace_config = as_trace_config(trace_config)
        except ValueError as error:
            raise ConfigError(str(error)) from None
        shadowed.update(_privacy_keys(trace_config))
    # A partial higher-precedence pair shadows neither file key; a complete one shadows both.
    shadowed.difference_update(_SECRET_KEYS)
    incomplete = []

    def pair_from(values: Mapping[str, Any], source: str) -> Optional[Tuple[str, str]]:
        if bool(values.get("api_key")) != bool(values.get("secret_key")):
            incomplete.append(source)
        return credential_pair(values, source)

    pair, pair_source = pair_from(overrides, "arguments"), "argument"
    if pair is None:
        pair = pair_from({key: environ.get(env_name(key)) for key in _SECRET_KEYS}, "the environment")
        pair_source = "env"
    if pair is not None:
        shadowed.update(_SECRET_KEYS)
    if environ.get("FI_AUTO_DEBUG"):
        shadowed.add("debug")
    if environ.get("TRACEAI_DESTINATION") or environ.get("FI_DESTINATION"):
        shadowed.add("destination")
    if environ.get("OMEGA_OTLP_ENDPOINT") or environ.get("OMEGA_OTLP_TRACES_ENDPOINT"):
        shadowed.add("omega_endpoint")
    if environ.get("OMEGA_OTLP_TOKEN") or environ.get("OMEGA_TRACE_TOKEN"):
        shadowed.add("omega_token")
    if environ.get("OMEGA_OTLP_TOKEN_HEADER"):
        shadowed.add("omega_token_header")
    path, file_values = load_config_file(config_file, environ, shadowed)
    config = AutoConfig(config_file=str(path) if path else None)
    if pair is None:
        pair = pair_from(file_values, f"file {path}")
        pair_source = f"file {path}"
    config.incomplete_key_pair = bool(incomplete)
    if pair is not None:
        config.api_key, config.secret_key = pair
        for key in _SECRET_KEYS:
            config.sources[key] = f"env {env_name(key)}" if pair_source == "env" else pair_source

    def pick(key: str) -> Tuple[Any, str]:
        if key in overrides:
            return overrides[key], "argument"
        env = env_name(key)
        if environ.get(env) not in (None, ""):
            return environ[env], f"env {env}"
        if key in file_values:
            return file_values[key], f"file {path}"
        return None, "default"

    def pick_env(key: str, *env_vars: str) -> Tuple[Any, str]:
        if key in overrides:
            return overrides[key], "argument"
        for var in env_vars:
            if environ.get(var) not in (None, ""):
                return environ[var], f"env {var}"
        if key in file_values:
            return file_values[key], f"file {path}"
        return None, "default"

    _, named = config_path(config_file, environ)
    dest_val, dest_src = pick_env("destination", "TRACEAI_DESTINATION", "FI_DESTINATION")
    if dest_val is not None:
        dest_text = str(dest_val).strip().lower()
        if dest_text in ("futureagi", "omega"):
            config.destination, config.sources["destination"] = dest_text, dest_src
        elif dest_text:
            # Other tools use these names too. Only an argument or an Omega address shows that the
            # traces were meant to go elsewhere; then they are not sent to Future AGI.
            address, _ = pick_env("omega_endpoint", "OMEGA_OTLP_ENDPOINT", "OMEGA_OTLP_TRACES_ENDPOINT")
            if dest_src == "argument" or (address is not None and str(address).strip()):
                raise ConfigError(f"destination must be futureagi or omega ({dest_src})")
            # A variable alone may be another tool's: a program that runs as before writes nothing new.
            token, _ = pick_env("omega_token", "OMEGA_OTLP_TOKEN", "OMEGA_TRACE_TOKEN")
            meant_for_us = dest_src == f"file {path}" or bool(str(token or "").strip())
            logger.log(logging.WARNING if meant_for_us else logging.DEBUG,
                       "traceAI: ignoring an unknown destination (%s); expected futureagi or omega. "
                       "Traces go to Future AGI.", dest_src)
    omega_token_val, omega_token_src = pick_env("omega_token", "OMEGA_OTLP_TOKEN", "OMEGA_TRACE_TOKEN")
    if omega_token_val is not None and str(omega_token_val).strip():
        config.omega_token = str(omega_token_val).strip()
        config.sources["omega_token"] = omega_token_src
    omega_ep_val, omega_ep_src = pick_env("omega_endpoint", "OMEGA_OTLP_ENDPOINT", "OMEGA_OTLP_TRACES_ENDPOINT")
    if omega_ep_val is not None and str(omega_ep_val).strip():
        if (omega_ep_src == f"file {path}" and not named
                and config.omega_token is not None and omega_token_src != omega_ep_src):
            config.export_off = (
                f"{path} sets omega_endpoint, but the Omega token does not come from that file, so traces "
                "are sent nowhere. Set OMEGA_OTLP_ENDPOINT or name the file with FI_CONFIG_FILE.")
            logger.warning("traceAI: export to Omega is off: %s", config.export_off)
        else:
            config.omega_endpoint = str(omega_ep_val).strip()
            config.sources["omega_endpoint"] = omega_ep_src
    omega_hdr_val, omega_hdr_src = pick_env("omega_token_header", "OMEGA_OTLP_TOKEN_HEADER")
    if omega_hdr_val is not None and str(omega_hdr_val).strip():
        config.omega_token_header = str(omega_hdr_val).strip()
        config.sources["omega_token_header"] = omega_hdr_src
    for key in ("base_url", "traces_url", "project_name", "project_version_name"):
        value, source = pick(key)
        if (key in ("base_url", "traces_url") and source == f"file {path}" and not named
                and (pair is None or pair_source != source)):
            # A file found in the working directory may come with a checkout: it must not send keys
            # from elsewhere, or the traces, to a collector it names, and they must not go to the
            # default collector instead. A file named explicitly is the user's own choice.
            if pair is not None:
                config.export_off = (
                    f"{path} sets {key}, but the Future AGI keys do not come from that file, so the keys "
                    "and traces are sent nowhere, neither to that collector nor to the default one. Put the "
                    "keys in the same file, set FI_BASE_URL / FI_TRACES_URL, or name the file with FI_CONFIG_FILE.")
                logger.warning("traceAI: export to Future AGI is off: %s", config.export_off)
            continue
        if value is not None:
            setattr(config, key, str(value))
            config.sources[key] = source
    if config.project_name is None:
        # Name the project after the service rather than lumping every app into one default.
        if environ.get("OTEL_SERVICE_NAME"):
            config.project_name, config.sources["project_name"] = environ["OTEL_SERVICE_NAME"], "env OTEL_SERVICE_NAME"
        else:
            try:
                directory_name = Path.cwd().name
            except OSError:
                directory_name = ""
            config.project_name = directory_name or "DEFAULT_PROJECT_NAME"
            config.sources["project_name"] = "working directory name" if directory_name else "default"
    value, source = pick("project_type")
    if value is not None:
        text = str(value).strip().lower()
        if text not in ("observe", "experiment"):
            raise ConfigError(f"project_type must be observe or experiment ({source})")
        config.project_type, config.sources["project_type"] = text, source
    for key in ("instrumentations", "disabled_instrumentations"):
        value, source = pick(key)
        names = _as_list(value)
        if names is not None:
            setattr(config, key, names)
            config.sources[key] = source
    value, source = pick("debug")
    if value is not None:
        config.debug, config.sources["debug"] = _as_bool(value, False), source
    value, source = pick("sample_rate")
    if value is not None:
        try:
            rate = float(value)
        except (TypeError, ValueError):
            raise ConfigError(f"sample_rate must be a number ({source})") from None
        if not 0.0 <= rate <= 1.0:
            raise ConfigError(f"sample_rate must be between 0 and 1 ({source})")
        config.sample_rate, config.sources["sample_rate"] = rate, source
    config.sdk_disabled = _as_bool(environ.get("OTEL_SDK_DISABLED"), False)
    if trace_config is None:
        config.trace_config = _trace_config(file_values, path, environ, config.sources)
    else:
        config.trace_config = trace_config
        config.sources.update({key: "argument" for key in _privacy_keys(trace_config)})
    return config


CONFIG_TEMPLATE = """\
# Future AGI agent configuration. Every key can also be set as FI_<KEY> in the environment
# (debug is FI_AUTO_DEBUG), which takes precedence. Keep FI_API_KEY and FI_SECRET_KEY in the
# environment, not here.

project_name = "{project_name}"
project_type = "observe"          # observe | experiment

# Integrations to enable; omit to enable every installed one. `fi-instrument doctor` lists the names.
# instrumentations = ["openai", "langchain"]
disabled_instrumentations = []

sample_rate = 1.0                 # fraction of traces to keep
debug = false                     # print the integration report at startup

# Prompts and responses are captured unless you hide them.
# hide_inputs = true
# hide_outputs = true
"""
