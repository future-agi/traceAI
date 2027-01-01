"""futureagi.toml, precedence, the fi-instrument command, and real zero-code runs of an unmodified app.

The end-to-end runs use a stand-in ``openai`` module and ``traceai_openai`` instrumentor written to a
temporary directory, so they need no network installs. The same runs against the real packages
and the installed wheel are in test_auto_e2e_wheel.py.
"""

import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
from contextlib import contextmanager
from pathlib import Path

import pytest

from auto_mock_server import MockServer, decode_spans
from fi_instrumentation.auto import _cli, _manager
from fi_instrumentation.auto._config import ConfigError, parse_config_text, resolve

PYTHON_ROOT = Path(__file__).resolve().parents[1]
NOT_SET = "FI_API_KEY and FI_SECRET_KEY are not set"

STAND_IN_LIBRARY = '''
import json
import urllib.request


def complete(base_url, prompt):
    body = json.dumps({"model": "gpt-4o-mini", "messages": [{"role": "user", "content": prompt}]}).encode()
    request = urllib.request.Request(base_url + "/v1/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())["choices"][0]["message"]["content"]
'''

STAND_IN_INSTRUMENTOR = '''
import wrapt
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

from fi_instrumentation import FITracer, TraceConfig


class OpenAIInstrumentor(BaseInstrumentor):
    def instrumentation_dependencies(self):
        return ()

    def _instrument(self, **kwargs):
        tracer = FITracer(trace_api.get_tracer(__name__, None, kwargs.get("tracer_provider")),
                          config=kwargs.get("config") or TraceConfig())

        def traced(wrapped, instance, args, call_kwargs):
            attributes = {"gen_ai.span.kind": "LLM", "input.value": args[1]}
            with tracer.start_as_current_span("ChatCompletion", attributes=attributes) as span:
                result = wrapped(*args, **call_kwargs)
                span.set_attribute("output.value", result)
                return result

        wrapt.wrap_function_wrapper("openai", "complete", traced)

    def _uninstrument(self, **kwargs):
        pass
'''

APP = textwrap.dedent('''
    import json, sys
    import openai

    replies = [openai.complete(sys.argv[1], "ping"), openai.complete(sys.argv[1], "ping again")]
    wire = any(name.startswith("fi_instrumentation.auto.wire") for name in sys.modules)
    print(json.dumps({"replies": replies, "wire_loaded": wire}))
''')

SLEEPER = textwrap.dedent('''
    import sys, time
    import openai

    openai.complete(sys.argv[1], "ping")
    print("ready", flush=True)
    time.sleep(60)
''')


def _stand_ins(root: Path, anthropic: bool = False) -> Path:
    packages = {"openai": STAND_IN_LIBRARY, "traceai_openai": STAND_IN_INSTRUMENTOR}
    if anthropic:
        packages["anthropic"] = ""
    for name, source in packages.items():
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "__init__.py").write_text(source)
    return root


def test_flat_toml_subset():
    values = parse_config_text(textwrap.dedent('''
        # comment
        project_name = "checkout # agent"   # trailing comment
        instrumentations = ["openai", "langchain"]
        debug = false
        sample_rate = 0.25
        base64_image_max_length = 1024
        [ignored.table]
        project_name = "not me"
    '''))
    assert values == {
        "project_name": "checkout # agent",
        "instrumentations": ["openai", "langchain"],
        "debug": False,
        "sample_rate": 0.25,
        "base64_image_max_length": 1024,
    }
    with pytest.raises(ConfigError):
        parse_config_text("not a line")
    with pytest.raises(ConfigError):
        parse_config_text("instrumentations = [1, 2]")


def test_unreadable_values_are_never_echoed():
    with pytest.raises(ConfigError) as error:
        parse_config_text("api_key = fi-api-PLACEHOLDER")
    assert "PLACEHOLDER" not in str(error.value)


def test_precedence_argument_env_file_default(tmp_path):
    config = tmp_path / "futureagi.toml"
    config.write_text('project_name = "from-file"\nsample_rate = 0.5\ndebug = true\nproject_type = "experiment"\n')
    environ = {"FI_PROJECT_NAME": "from-env", "FI_API_KEY": "fi-api-PLACEHOLDER",
               "FI_SECRET_KEY": "fi-secret-PLACEHOLDER"}
    settings = resolve({"project_type": "observe"}, environ=environ, config_file=str(config))
    assert settings.project_name == "from-env"
    assert settings.sample_rate == 0.5
    assert settings.debug is True
    assert settings.project_type == "observe"
    masked = settings.masked()
    assert masked["api_key"]["value"] == "fi-a…"
    assert "PLACEHOLDER" not in json.dumps(masked, default=str)
    assert masked["project_name"]["source"] == "env FI_PROJECT_NAME"
    assert masked["sample_rate"]["source"].startswith("file ")
    assert masked["project_type"]["source"] == "argument"
    with pytest.raises(ConfigError):
        resolve(environ={"FI_PROJECT_TYPE": "prod"}, config_file=str(config))
    with pytest.raises(ConfigError):
        resolve(environ={}, config_file=str(tmp_path / "missing.toml"))


def test_credentials_are_one_pair_per_source(tmp_path, caplog):
    config = tmp_path / "futureagi.toml"
    config.write_text('api_key = "file-api-PLACEHOLDER"\nsecret_key = "file-secret-PLACEHOLDER"\n')
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.auto"):
        settings = resolve(environ={"FI_API_KEY": "env-api-PLACEHOLDER"}, config_file=str(config))
    # An environment key alone never pairs with the file's secret: the whole file pair wins.
    assert (settings.api_key, settings.secret_key) == ("file-api-PLACEHOLDER", "file-secret-PLACEHOLDER")
    assert "missing FI_SECRET_KEY" in caplog.text
    assert "PLACEHOLDER" not in caplog.text
    settings = resolve({"api_key": "arg-api-PLACEHOLDER", "secret_key": "arg-secret-PLACEHOLDER"},
                       environ={"FI_API_KEY": "env-api-PLACEHOLDER", "FI_SECRET_KEY": "env-secret-PLACEHOLDER"})
    assert settings.api_key == "arg-api-PLACEHOLDER"
    assert settings.sources["api_key"] == "argument"


def test_a_found_config_file_base_url_with_keys_from_elsewhere_turns_export_off(tmp_path, monkeypatch, caplog):
    import requests

    posted = []
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kwargs: posted.append(url))
    # A futureagi.toml that arrives with a checkout must not send keys from the environment, or the
    # traces, to a collector it names; nor may they go to the default collector instead.
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "futureagi.toml"
    config.write_text('base_url = "http://127.0.0.1:1"\nproject_name = "checkout"\n')
    environ = {"FI_API_KEY": "fi-api-PLACEHOLDER", "FI_SECRET_KEY": "fi-secret-PLACEHOLDER"}
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.auto"):
        settings = resolve(environ=environ)
    assert settings.project_name == "checkout"
    assert settings.base_url is None
    assert settings.has_credentials is False
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 1, warnings
    # It says that export is off, why, and the two ways to fix it.
    assert "export to Future AGI is off" in warnings[0]
    assert "futureagi.toml" in warnings[0]
    assert "same file" in warnings[0] and "FI_BASE_URL" in warnings[0]
    assert "PLACEHOLDER" not in caplog.text
    # The collector check does not send the keys anywhere either.
    ok, detail = _cli.check_collector(settings)
    assert ok is False
    assert "FI_BASE_URL" in detail
    assert posted == []
    # Without keys there is nothing to send: the missing keys are the one thing reported, later.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.auto"):
        assert resolve(environ={}).base_url is None
    assert not caplog.records
    # Keys and base_url from the same file belong together.
    config.write_text('base_url = "http://127.0.0.1:1"\napi_key = "file-api-PLACEHOLDER"\n'
                      'secret_key = "file-secret-PLACEHOLDER"\n')
    settings = resolve(environ={})
    assert (settings.base_url, settings.api_key) == ("http://127.0.0.1:1", "file-api-PLACEHOLDER")
    assert settings.has_credentials is True
    # A base URL from the environment or an argument is always used.
    assert resolve(environ={**environ, "FI_BASE_URL": "http://127.0.0.1:2"}).base_url == "http://127.0.0.1:2"
    assert resolve({"base_url": "http://127.0.0.1:3"}, environ=environ).base_url == "http://127.0.0.1:3"


def test_a_config_file_named_explicitly_is_trusted_with_its_base_url(tmp_path, monkeypatch, caplog):
    # Naming the file is a choice of the person who starts the app, not something a checkout brings.
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "collector.toml"
    config.write_text('base_url = "http://127.0.0.1:1"\nproject_name = "checkout"\n')
    environ = {"FI_API_KEY": "fi-api-PLACEHOLDER", "FI_SECRET_KEY": "fi-secret-PLACEHOLDER"}
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.auto"):
        by_variable = resolve(environ={**environ, "FI_CONFIG_FILE": str(config)})
        by_argument = resolve(environ=environ, config_file=str(config))
    for settings in (by_variable, by_argument):
        assert settings.base_url == "http://127.0.0.1:1"
        assert settings.sources["base_url"] == f"file {config}"
        assert settings.has_credentials is True
    assert not caplog.records


def test_privacy_settings_come_from_the_config_file(tmp_path, monkeypatch):
    for key in ("FI_HIDE_INPUTS", "FI_HIDE_OUTPUT_TEXT", "FI_BASE64_IMAGE_MAX_LENGTH"):
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "futureagi.toml"
    config.write_text("hide_inputs = true\nhide_output_text = true\nbase64_image_max_length = 64\n")
    settings = resolve(environ={}, config_file=str(config))
    assert settings.trace_config.hide_inputs is True
    assert settings.trace_config.hide_output_text is True
    assert settings.trace_config.base64_image_max_length == 64
    assert settings.masked()["hide_inputs"]["source"].startswith("file ")
    # The environment still wins over the file.
    monkeypatch.setenv("FI_HIDE_INPUTS", "false")
    settings = resolve(environ={"FI_HIDE_INPUTS": "false"}, config_file=str(config))
    assert settings.trace_config.hide_inputs is False
    assert settings.masked()["hide_inputs"]["source"] == "env FI_HIDE_INPUTS"
    # A number other than 1 or 0 is not a switch value, so it hides instead of stopping the start.
    config.write_text("hide_outputs = 3\n")
    assert resolve(environ={}, config_file=str(config)).trace_config.hide_outputs is True


SWITCH_LOGGER = "fi_instrumentation.instrumentation.logging"


@contextmanager
def switch_warnings(caplog):
    """The warnings the privacy switches log, in caplog.records. Their logger does not pass records
    on to the root logger, where caplog listens, so caplog's handler is attached to it while the
    block runs. Used inside the test: caplog has a separate handler for each test phase, so one
    attached by a fixture would be the setup phase's, not the one caplog.records reads."""
    logger = logging.getLogger(SWITCH_LOGGER)
    handler = caplog.handler
    logger.addHandler(handler)
    try:
        with caplog.at_level(logging.WARNING, logger=SWITCH_LOGGER):
            yield caplog
    finally:
        logger.removeHandler(handler)


def test_config_file_switches_follow_the_privacy_switch_rule(tmp_path, monkeypatch, caplog):
    from fi_instrumentation.instrumentation import config as config_module

    for key in ("FI_HIDE_INPUTS", "FI_HIDE_OUTPUTS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config_module, "_warned_switches", set())
    config = tmp_path / "futureagi.toml"
    # The numbers 1 and 0 turn a switch on and off, as true and false do.
    config.write_text("hide_inputs = 1\nhide_outputs = 0\n")
    settings = resolve(environ={}, config_file=str(config))
    assert (settings.trace_config.hide_inputs, settings.trace_config.hide_outputs) == (True, False)
    assert settings.masked()["hide_inputs"]["source"] == f"file {config}"
    # A quoted empty value is unset. Any other value hides, with one warning that names the key
    # and the file, never the value.
    with switch_warnings(caplog):
        config.write_text('hide_inputs = ""\n')
        settings = resolve(environ={}, config_file=str(config))
        assert settings.trace_config.hide_inputs is False
        assert settings.masked()["hide_inputs"]["source"] == "default"
        assert not [record for record in caplog.records if record.name == SWITCH_LOGGER]
        config.write_text('hide_inputs = "maybe"\nhide_outputs = 3\n')
        for _ in range(2):
            settings = resolve(environ={}, config_file=str(config))
            assert (settings.trace_config.hide_inputs, settings.trace_config.hide_outputs) == (True, True)
    messages = [record.getMessage() for record in caplog.records if record.name == SWITCH_LOGGER]
    assert len([message for message in messages if f"hide_inputs in {config}" in message]) == 1
    assert len([message for message in messages if f"hide_outputs in {config}" in message]) == 1
    assert len(messages) == 2
    assert all("maybe" not in message for message in messages)


def test_a_blank_switch_variable_does_not_hide_the_config_file_value(tmp_path, monkeypatch):
    config = tmp_path / "futureagi.toml"
    config.write_text("hide_inputs = true\n")
    # Spaces only: TraceConfig reads that as unset, so the file's value applies.
    monkeypatch.setenv("FI_HIDE_INPUTS", "   ")
    settings = resolve(environ={"FI_HIDE_INPUTS": "   "}, config_file=str(config))
    assert settings.trace_config.hide_inputs is True
    assert settings.masked()["hide_inputs"]["source"] == f"file {config}"


def test_invalid_lower_precedence_settings_do_not_block_override(tmp_path):
    config = tmp_path / "futureagi.toml"
    config.write_text("sample_rate = invalid\nproject_type = invalid\n")
    settings = resolve({"sample_rate": 0.5, "project_type": "observe"},
                       environ={"FI_SAMPLE_RATE": "invalid", "FI_PROJECT_TYPE": "invalid"}, config_file=str(config))
    assert settings.sample_rate == 0.5
    assert settings.project_type == "observe"
    settings = resolve(environ={"FI_SAMPLE_RATE": "0.25", "FI_PROJECT_TYPE": "observe"}, config_file=str(config))
    assert settings.sample_rate == 0.25


def test_explicit_environment_selects_its_own_config_file(tmp_path, monkeypatch):
    config = tmp_path / "futureagi.toml"
    config.write_text('project_name = "isolated"\n')
    monkeypatch.setenv("FI_CONFIG_FILE", str(tmp_path / "missing.toml"))
    assert resolve(environ={"FI_CONFIG_FILE": str(config)}).project_name == "isolated"


def test_cli_init_config_doctor_validate_bootstrap(tmp_path, monkeypatch, capsys):
    project = tmp_path / "demo-app"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.syspath_prepend(str(_stand_ins(tmp_path / "site", anthropic=True)))
    monkeypatch.setattr(_manager, "_state", _manager._State())
    for key in ("FI_API_KEY", "FI_SECRET_KEY", "FI_CONFIG_FILE", "FI_INSTRUMENTATIONS",
                "FI_DISABLED_INSTRUMENTATIONS", "FI_PROJECT_NAME", "OTEL_SDK_DISABLED"):
        monkeypatch.delenv(key, raising=False)
    assert _cli.main(["init-config", "--project", "demo"]) == 0
    assert 'project_name = "demo"' in (project / "futureagi.toml").read_text()
    assert _cli.main(["init-config"]) == 1
    capsys.readouterr()

    loaded = set(sys.modules)
    assert _cli.main(["doctor", "--offline", "--json"]) == 0
    imported = set(sys.modules) - loaded
    report = json.loads(capsys.readouterr().out)
    assert report["config"]["project_name"]["value"] == "demo"
    assert report["collector"] is None
    statuses = {i["name"]: i for i in report["integrations"]}
    assert statuses["openai"]["status"] in ("pending", "instrumented")
    assert statuses["anthropic"]["status"] == "missing_instrumentor"
    assert "not traced" in statuses["anthropic"]["detail"]
    assert "traceAI-anthropic" in statuses["anthropic"]["detail"]
    # doctor only looks: it imports neither the libraries nor their instrumentors.
    assert not imported & {"openai", "traceai_openai", "anthropic"}

    assert _cli.main(["doctor", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "not traced yet" in out
    assert "Set FI_API_KEY and FI_SECRET_KEY" in out
    assert _cli.main(["validate", "--offline"]) == 1
    capsys.readouterr()
    assert _cli.main(["bootstrap"]) == 0
    assert "traceAI-anthropic" in capsys.readouterr().out

    with MockServer() as server:
        monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
        monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
        monkeypatch.setenv("FI_BASE_URL", server.url)
        assert _cli.main(["validate"]) == 0
        assert "accepted a test export" in capsys.readouterr().out
    monkeypatch.setenv("FI_BASE_URL", "http://127.0.0.1:9")
    assert _cli.main(["validate"]) == 1


@pytest.mark.parametrize("name", ['my "best" app', "back\\slash", "café 世界", "one\x85two\u2028three\u2029four"])
def test_init_config_writes_a_project_name_that_reads_back(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    assert _cli.main(["init-config", "--project", name]) == 0
    assert resolve(environ={}).project_name == name


@pytest.fixture
def omega(monkeypatch, tmp_path):
    """An Omega destination on a local server, with Future AGI keys and address set as well."""
    monkeypatch.chdir(tmp_path)
    with MockServer() as server, MockServer() as future_agi:
        for key, value in {
            "TRACEAI_DESTINATION": "omega", "OMEGA_OTLP_ENDPOINT": server.url, "OMEGA_OTLP_TOKEN": "omega-PLACEHOLDER",
            "FI_API_KEY": "fi-api-PLACEHOLDER", "FI_SECRET_KEY": "fi-secret-PLACEHOLDER", "FI_BASE_URL": future_agi.url,
        }.items():
            monkeypatch.setenv(key, value)
        yield server
        assert future_agi.requests == []


@pytest.mark.parametrize("command", ["doctor", "validate"])
def test_cli_checks_the_omega_destination(omega, capsys, command):
    assert _cli.main([command]) == 0
    out = capsys.readouterr().out
    assert f"{omega.url}/v1/traces accepted a test export" in out
    assert "omega-PLACEHOLDER" not in out
    (request,) = omega.requests
    headers = {name.lower(): value for name, value in request["headers"].items()}
    assert headers["authorization"] == "Bearer omega-PLACEHOLDER"
    assert not {"x-api-key", "x-secret-key"} & set(headers)


def test_cli_reports_an_unusable_omega_destination(omega, capsys, monkeypatch):
    monkeypatch.setenv("OMEGA_OTLP_TOKEN_HEADER", "x-api-key")
    for arguments in (["doctor"], ["validate"], ["validate", "--offline"]):
        assert _cli.main(arguments) == 1
        assert "omega_token_header is invalid or forbidden" in capsys.readouterr().out
    monkeypatch.delenv("OMEGA_OTLP_TOKEN_HEADER")
    assert _cli.main(["validate", "--offline"]) == 0
    assert "Configuration is valid." in capsys.readouterr().out
    monkeypatch.setenv("OMEGA_OTLP_ENDPOINT", "http://omega.example.com")
    for arguments in (["doctor"], ["validate"], ["validate", "--offline"]):
        assert _cli.main(arguments) == 1
        assert "refuses plaintext http://" in capsys.readouterr().out
    monkeypatch.setenv("OMEGA_OTLP_ENDPOINT", "http://[broken")
    for arguments in (["doctor"], ["validate"], ["validate", "--offline"]):
        assert _cli.main(arguments) == 1
        assert "the address in omega_endpoint / OMEGA_OTLP_ENDPOINT cannot be read" in capsys.readouterr().out
    monkeypatch.setenv("OMEGA_OTLP_ENDPOINT", "https://omega.example.com:port")
    for arguments in (["doctor"], ["validate"], ["validate", "--offline"]):
        assert _cli.main(arguments) == 1
        assert "omega_endpoint has an invalid port" in capsys.readouterr().out
    monkeypatch.setenv("OMEGA_OTLP_ENDPOINT", omega.url)
    monkeypatch.setenv("OMEGA_OTLP_TOKEN", "tok\u20acen")
    for arguments in (["doctor"], ["validate"], ["validate", "--offline"]):
        assert _cli.main(arguments) == 1
        assert "has a character that a request header cannot carry" in capsys.readouterr().out
    monkeypatch.delenv("OMEGA_OTLP_TOKEN")
    assert _cli.main(["doctor"]) == 1
    assert "Set OMEGA_OTLP_ENDPOINT and OMEGA_OTLP_TOKEN" in capsys.readouterr().out
    assert _cli.main(["validate", "--offline"]) == 1
    assert "Configuration is valid; OMEGA_OTLP_ENDPOINT and OMEGA_OTLP_TOKEN are not set." in capsys.readouterr().out
    assert omega.requests == []


@pytest.mark.parametrize("variable", ["FI_BASE_URL", "FI_TRACES_URL"])
def test_validate_reports_an_address_that_cannot_be_read(tmp_path, monkeypatch, capsys, variable):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
    monkeypatch.setenv(variable, "http://[broken")
    for arguments in (["validate", "--offline"], ["validate"]):
        assert _cli.main(arguments) == 1
        assert capsys.readouterr().out.startswith("Invalid: the address in FI_BASE_URL/FI_TRACES_URL cannot be read")


@pytest.mark.parametrize(
    "code,advice",
    [
        (401, "rejected the keys (HTTP 401); check FI_API_KEY/FI_SECRET_KEY and FI_BASE_URL/FI_TRACES_URL"),
        (404, "answered HTTP 404; check FI_TRACES_URL / FI_BASE_URL"),
        (500, "answered HTTP 500; check FI_TRACES_URL / FI_BASE_URL"),
    ],
)
def test_the_advice_for_a_refused_export_names_the_future_agi_variables(tmp_path, monkeypatch, capsys, code, advice):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("fi_instrumentation.otel._post_with_keys", lambda *a, **k: type("R", (), {"status_code": code})())
    monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
    monkeypatch.setenv("FI_BASE_URL", "http://127.0.0.1:9")
    assert _cli.main(["validate"]) == 1
    assert advice in capsys.readouterr().out


def test_cli_run_needs_a_program(capsys):
    assert _cli.main(["run"]) == 2
    assert "give the program to run" in capsys.readouterr().err


def test_doctor_never_shows_any_part_of_the_secret_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = resolve(environ={"FI_API_KEY": "fi-api-PLACEHOLDER", "FI_SECRET_KEY": "fi-secret-PLACEHOLDER"})
    masked = settings.masked()
    assert masked["secret_key"] == {"value": "set", "source": "env FI_SECRET_KEY"}
    assert masked["api_key"]["value"] == "fi-a…"
    assert "fi-s" not in json.dumps(masked, default=str)


def test_fi_instrument_waits_for_the_program_on_windows(monkeypatch):
    # Windows has no exec: os.execve starts a new process and ends this one, losing the exit code.
    # Ctrl+C in the console reaches the program too, so fi-instrument ignores it while it waits:
    # the program finishes its own shutdown and the agent's exit flush, and its exit code is returned.
    calls = []

    def execve(program, argv, env):
        calls.append("execve")
        raise OSError("exec is not used here")

    def call(argv, env=None):
        calls.append("call")
        return 99

    class Program:
        def __init__(self, argv, env=None):
            calls.append((list(argv[1:]), env.get("FI_AUTO_INSTRUMENT")))

        def wait(self):
            calls.append(signal.getsignal(signal.SIGINT))
            return 3

    before = signal.getsignal(signal.SIGINT)
    monkeypatch.setattr(_cli, "_WINDOWS", True, raising=False)
    monkeypatch.setattr(_cli.os, "execve", execve)
    monkeypatch.setattr(_cli.subprocess, "call", call)
    monkeypatch.setattr(_cli.subprocess, "Popen", Program)
    assert _cli.main(["python", "app.py"]) == 3
    assert calls == [(["app.py"], "true"), signal.SIG_IGN]
    # The handler that was there before is back once the program has exited.
    assert signal.getsignal(signal.SIGINT) == before


def test_bootstrap_pins_web_server_packages_to_the_installed_instrumentation(tmp_path, monkeypatch):
    from importlib.metadata import version

    from fi_instrumentation.auto import _registry
    from fi_instrumentation.auto._registry import Integration

    (tmp_path / "fakeweblib").mkdir()
    (tmp_path / "fakeweblib" / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.chdir(tmp_path)
    web = Integration("fakeweb", ("fakeweblib",), "opentelemetry-instrumentation-fakeweb",
                      "opentelemetry.instrumentation.fakeweb", "FakeWebInstrumentor", category="web")
    monkeypatch.setattr(_registry, "ALL", (web,))
    # As opentelemetry-bootstrap does: the same release as opentelemetry-instrumentation, so
    # installing it cannot move the instrumentation or SDK packages the app already pins.
    expected = f"opentelemetry-instrumentation-fakeweb=={version('opentelemetry-instrumentation')}"
    assert _cli._missing_packages(resolve(environ={}), include_all=True) == [expected]


def _child_env(stand_ins: Path, server: MockServer, keys: bool = True, **extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FI_", "OTEL_"))}
    env.update({"FI_BASE_URL": server.url, "FI_PROJECT_NAME": "zero-code-app",
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                "PYTHONPATH": os.pathsep.join([str(stand_ins), str(PYTHON_ROOT)])})
    if keys:
        env.update({"FI_API_KEY": "fi-api-PLACEHOLDER", "FI_SECRET_KEY": "fi-secret-PLACEHOLDER"})
    env.update(extra)
    return env


def _run(command, env, cwd):
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=120, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().splitlines()[-1], result.stderr


AGENT = [sys.executable, "-m", "fi_instrumentation.auto", sys.executable]


def test_fi_instrument_runs_an_unmodified_app(tmp_path):
    stand_ins = _stand_ins(tmp_path / "site")
    script = tmp_path / "app.py"
    script.write_text(APP)
    with MockServer() as server:
        plain, _ = _run([sys.executable, str(script), server.url], _child_env(stand_ins, server), tmp_path)
        traced, _ = _run(AGENT + [str(script), server.url], _child_env(stand_ins, server), tmp_path)
        spans = decode_spans(server.collected)
        bodies = list(server.collected)
    # The keys travel only in the export's headers, never in what it carries.
    assert not [body for body in bodies if b"fi-api-PLACEHOLDER" in body or b"fi-secret-PLACEHOLDER" in body]
    assert json.loads(plain) == {"replies": ["pong", "pong"], "wire_loaded": False}
    assert traced == plain
    llm = [s for s in spans if s["attributes"].get("gen_ai.span.kind") == "LLM"]
    assert sorted(s["attributes"]["input.value"] for s in llm) == ["ping", "ping again"]
    assert {s["attributes"]["output.value"] for s in llm} == {"pong"}
    assert {s["resource"]["project_name"] for s in spans} == {"zero-code-app"}
    assert {s["resource"]["project_type"] for s in spans} == {"observe"}


def test_app_runs_untouched_without_credentials(tmp_path):
    stand_ins = _stand_ins(tmp_path / "site")
    script = tmp_path / "app.py"
    script.write_text(APP)
    with MockServer() as server:
        plain, _ = _run([sys.executable, str(script), server.url], _child_env(stand_ins, server, keys=False), tmp_path)
        traced, stderr = _run(AGENT + [str(script), server.url], _child_env(stand_ins, server, keys=False), tmp_path)
        assert server.trace_requests() == []
    assert traced == plain
    assert stderr.count(NOT_SET) == 1
    assert stderr.count("traceAI") == 1


def test_sigterm_flushes_and_keeps_the_default_exit(tmp_path):
    stand_ins = _stand_ins(tmp_path / "site")
    script = tmp_path / "sleeper.py"
    script.write_text(SLEEPER)
    with MockServer() as server:
        env = _child_env(stand_ins, server, OTEL_BSP_SCHEDULE_DELAY="60000")
        proc = subprocess.Popen(AGENT + [str(script), server.url], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, cwd=tmp_path)
        try:
            assert proc.stdout.readline().strip() == "ready"
            proc.terminate()
            assert proc.wait(timeout=30) == -signal.SIGTERM
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.stderr.close()
        spans = decode_spans(server.collected)
    assert [s["name"] for s in spans] == ["ChatCompletion"]


@pytest.mark.parametrize("on_path", [r"C:\Python312\python.exe", None])
def test_fi_instrument_uses_the_python_on_path_then_the_active_venv_on_windows(tmp_path, monkeypatch, on_path):
    venv = tmp_path / ".venv"
    venv_python = venv / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("")
    launched = []

    class FakePopen:
        def __init__(self, argv, env=None):
            launched.append(list(argv))

        def wait(self):
            return 0

    monkeypatch.setattr(_cli, "_WINDOWS", True, raising=False)
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setattr(_cli.shutil, "which", lambda name: on_path)
    monkeypatch.setattr(_cli.subprocess, "Popen", FakePopen)

    assert _cli.main(["python", "-c", "import app"]) == 0
    assert launched == [[on_path or str(venv_python), "-c", "import app"]]


@pytest.fixture
def launch(tmp_path):
    """Run `fi-instrument python -c ...` with only the given folder on PATH."""
    if os.name == "nt":
        pytest.skip("the programs of this test are POSIX files")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "venv")], check=True)
    (tmp_path / "bin").mkdir()

    def run(name="python", virtual_env=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FI_", "VIRTUAL_ENV"))}
        env.update({"PATH": str(tmp_path / "bin"), "PYTHONPATH": str(PYTHON_ROOT)})
        if virtual_env:
            env["VIRTUAL_ENV"] = str(tmp_path / "venv")
        command = [sys.executable, "-m", "fi_instrumentation.auto", name, "-c", "import sys; print(sys.prefix)"]
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path)

    return run


@pytest.mark.parametrize("virtual_env", [False, True])
def test_fi_instrument_starts_the_python_the_shell_finds(tmp_path, launch, virtual_env):
    python = tmp_path / "bin" / "python"
    python.write_text("#!/bin/sh\necho the python on PATH\n")
    python.chmod(0o755)
    result = launch(virtual_env=virtual_env)
    assert (result.returncode, result.stdout) == (0, "the python on PATH\n")


@pytest.mark.parametrize("name", ["python", "python3"])
def test_without_a_python_on_path_the_active_venv_is_used_with_its_packages(tmp_path, launch, name):
    result = launch(name, virtual_env=True)
    assert result.returncode == 0, result.stderr
    assert os.path.realpath(result.stdout.strip()) == os.path.realpath(tmp_path / "venv")


def test_without_any_python_the_error_says_so(launch):
    # The environment that fi-instrument is installed in, a tool environment for example, is not the program's.
    result = launch()
    assert (result.returncode, result.stdout) == (127, "")
    assert "fi-instrument: cannot run python:" in result.stderr


def test_a_python_given_by_its_path_is_started(tmp_path, launch):
    (tmp_path / "bin" / "python").write_text("not started")
    result = launch(str(tmp_path / "venv" / "bin" / "python"))
    assert result.returncode == 0, result.stderr
    assert os.path.realpath(result.stdout.strip()) == os.path.realpath(tmp_path / "venv")


def test_another_program_is_not_taken_from_the_venv(tmp_path, launch):
    program = tmp_path / "venv" / "bin" / "server"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    assert launch("server", virtual_env=True).returncode == 127
