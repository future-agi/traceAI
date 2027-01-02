"""The plain-channel allowance for private hosts is read from the written host, without DNS resolution."""

import logging

import pytest
import requests

from fi_instrumentation import otel, settings

KEY, SECRET = "synthetic-env-key", "synthetic-env-secret"
SWITCH = "FI_ALLOW_INSECURE_HTTP"
GET_TEMPLATE = settings.get_custom_eval_template
CHECK_EXISTS = otel.check_custom_eval_config_exists
PROXY_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
    "grpc_proxy",
    "no_grpc_proxy",
)


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    for name in (
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
        "FI_TRACES_URL",
        SWITCH,
        "OTEL_EXPORTER_OTLP_INSECURE",
        "OTEL_EXPORTER_OTLP_TRACES_INSECURE",
        *PROXY_NAMES,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FI_API_KEY", KEY)
    monkeypatch.setenv("FI_SECRET_KEY", SECRET)
    monkeypatch.setenv("FI_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("FI_GRPC_URL", "127.0.0.1:9")
    otel._PLAIN_TEXT_WARNED.clear()
    yield
    otel._PLAIN_TEXT_WARNED.clear()


class _Reply:
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {"result": {"exists": False}}


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def post(url, headers=None, **kwargs):
        calls.append((url, {str(k).lower(): v for k, v in (headers or {}).items()}))
        return _Reply()

    def session_post(self, url, headers=None, **kwargs):
        calls.append((url, {str(k).lower(): v for k, v in (headers or {}).items()}))
        return _Reply()

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests.Session, "post", session_post)
    return calls


PRIVATE = {
    "10/8": ["10.0.0.1", "10.255.255.255"],
    "172.16/12": ["172.16.0.1", "172.31.255.254"],
    "192.168/16": ["192.168.0.1", "192.168.255.254"],
    "unique-local-ipv6": [
        "fc00::1",
        "fd00::1",
        "fdff:ffff::1",
        "[fd00::1]",
        "[FD12:3456::1]",
    ],
    "single-label": ["collector", "otel-collector", "c0llector", "a", "x" * 63],
    "svc-cluster-local": [
        "otel.observability.svc.cluster.local",
        "a.b.svc.cluster.local",
    ],
    "internal": ["collector.internal", "host.docker.internal", "a.b.internal"],
    "home-arpa": ["nas.home.arpa", "a.b.home.arpa"],
    "service-namespace-svc": ["otel.observability.svc", "a.b.svc"],
    "uppercase": [
        "COLLECTOR",
        "X.SVC.CLUSTER.LOCAL",
        "Collector.Internal",
        "NAS.HOME.ARPA",
        "OTEL.NS.SVC",
        "FD00::A",
    ],
}
REFUSED = {
    "public-literal": [
        "8.8.8.8",
        "203.0.113.7",
        "172.15.0.1",
        "172.32.0.1",
        "192.169.0.1",
        "2001:db8::1",
    ],
    "unspecified": ["0.0.0.0", "::", "[::]"],
    "link-local-and-metadata": [
        "169.254.0.1",
        "169.254.169.254",
        "fe80::1",
        "[fe80::1]",
        "febf::1",
    ],
    "cgnat": ["100.64.0.1", "100.127.255.254"],
    "ipv4-mapped-ipv6": [
        "::ffff:10.0.0.1",
        "[::ffff:10.0.0.1]",
        "::ffff:a00:1",
        "::ffff:192.168.0.1",
    ],
    "trailing-dot": [
        "collector.",
        "10.0.0.1.",
        "collector.internal.",
        "otel.ns.svc.",
        "x.svc.cluster.local.",
    ],
    "numeric-single-label": [
        "2130706433",
        "167772161",
        "0177",
        "0x7f000001",
        "0x0a000001",
        "0x",
        "0X7F000001",
    ],
    "numeric-shorthand": [
        "127.1",
        "10.1",
        "10.0.1",
        "0x7f.0.0.1",
        "0xa.0.0.1",
        "010.0.0.1",
    ],
    "mdns-local": [
        "printer.local",
        "collector.local",
        "svc.cluster.local",
        "cluster.local",
    ],
    "bare-svc": ["foo.svc", "a.b.c.svc", ".svc"],
    "no-label-before-suffix": [
        ".internal",
        ".home.arpa",
        "home.arpa",
        ".svc.cluster.local",
        "a..internal",
    ],
    "other-multi-label": [
        "collector.example",
        "collector.corp",
        "app.localhost",
        "my.internal.example",
    ],
    "grpc-resolver-scheme": [
        "dns",
        "xds",
        "unix",
        "unix-abstract",
        "google-c2p",
        "ipv4",
        "ipv6",
        "vsock",
        "XDS",
    ],
    "bad-label": [
        "-collector",
        "collector-",
        "col_lector",
        "x" * 64,
        "x" * 64 + ".internal",
        "ｃｏｌｌｅｃｔｏｒ",
    ],
}


@pytest.mark.parametrize(
    "host", [host for examples in PRIVATE.values() for host in examples]
)
def test_each_private_host_class_is_recognized(host):
    assert otel._is_private_host(host) is True


@pytest.mark.parametrize(
    "host", [host for examples in REFUSED.values() for host in examples]
)
def test_hosts_outside_the_private_classes_are_not_private(host):
    assert otel._is_private_host(host) is False


def _decision(host, *, grpc=False, allow=False):
    try:
        otel._authorize_plain_text(host, 4318, allow=allow, grpc=grpc)
    except otel.UnsupportedFutureAGIEndpointError as error:
        return error.code
    return "allowed"


@pytest.mark.parametrize(
    "group, host", [(group, host) for group, hosts in PRIVATE.items() for host in hosts]
)
@pytest.mark.parametrize("grpc", [False, True])
def test_every_private_class_is_allowed_by_default(group, host, grpc):
    assert _decision(host, grpc=grpc) == "allowed"


@pytest.mark.parametrize(
    "group, host", [(group, host) for group, hosts in REFUSED.items() for host in hosts]
)
@pytest.mark.parametrize("grpc", [False, True])
def test_every_other_class_is_refused_by_default(group, host, grpc):
    assert _decision(host, grpc=grpc) == "insecure_self_hosted_target"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "[::1]"])
def test_loopback_is_allowed_without_a_warning_in_strict_mode(
    host, monkeypatch, caplog
):
    monkeypatch.setenv(SWITCH, "0")
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        otel._authorize_plain_text(host, 4318)
        otel._authorize_plain_text(host, 4318, grpc=True)
    assert not [record for record in caplog.records if SWITCH in record.getMessage()]


@pytest.mark.parametrize(
    "host",
    [
        "collector",
        "10.0.0.1",
        "fd00::1",
        "collector.internal",
        "a.b.svc",
        "x.svc.cluster.local",
    ],
)
def test_strict_zero_allows_loopback_only(monkeypatch, host):
    monkeypatch.setenv(SWITCH, "0")
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        otel._authorize_plain_text(host, 4318)
    assert raised.value.code == "insecure_self_hosted_target"
    assert f"{SWITCH}=0 allows loopback only" in str(raised.value)
    assert SWITCH in str(raised.value) and "allow_insecure_http" in str(raised.value)


@pytest.mark.parametrize(
    "host",
    [
        "collector.example",
        "printer.local",
        "169.254.169.254",
        "100.64.0.1",
        "foo.svc",
        "collector.",
    ],
)
def test_exact_one_allows_any_host(monkeypatch, host):
    monkeypatch.setenv(SWITCH, "1")
    assert _decision(host) == "allowed"
    assert _decision(host, grpc=True) == "allowed"


@pytest.mark.parametrize(
    "host", ["collector.example", "collector", "10.0.0.1", "printer.local"]
)
def test_option_takes_precedence_over_strict_zero(monkeypatch, host):
    monkeypatch.setenv(SWITCH, "0")
    assert _decision(host, allow=True) == "allowed"
    assert _decision(host, grpc=True, allow=True) == "allowed"


@pytest.mark.parametrize(
    "value",
    ["true", "TRUE", "yes", "on", " 1", "1 ", "01", "false", " 0", "0 ", "00", ""],
)
def test_other_switch_values_behave_as_unset(monkeypatch, value):
    monkeypatch.setenv(SWITCH, value)
    assert _decision("collector") == "allowed"
    assert _decision("10.0.0.1", grpc=True) == "allowed"
    assert _decision("collector.example") == "insecure_self_hosted_target"
    assert _decision("printer.local", grpc=True) == "insecure_self_hosted_target"


@pytest.mark.parametrize("setting", [None, "1", "0", "true"])
@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize(
    "host", ["futureagi.com", "api.futureagi.com", "API.FUTUREAGI.COM"]
)
def test_futureagi_host_is_refused_first(host, allow, setting, monkeypatch):
    if setting is not None:
        monkeypatch.setenv(SWITCH, setting)
    assert _decision(host, allow=allow) == "insecure_futureagi_http"
    assert _decision(host, grpc=True, allow=allow) == "insecure_futureagi_grpc"


def test_refusal_names_the_default_allowance_and_both_switches():
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        otel._authorize_plain_text("collector.example", 4318)
    message = str(raised.value)
    for value in (
        "localhost",
        "127.0.0.1",
        "::1",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "fc00::/7",
        "single-label",
        ".svc.cluster.local",
        ".internal",
        ".home.arpa",
        "<service>.<namespace>.svc",
    ):
        assert value in message
    assert (
        f"{SWITCH}=1" in message
        and f"{SWITCH}=0" in message
        and "allow_insecure_http" in message
    )
    assert KEY not in message and SECRET not in message


def test_warning_for_a_private_host_fires_once_and_names_reason_and_origin(caplog):
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        otel._authorize_plain_text("collector", 4318)
        otel._authorize_plain_text("collector", 4318)
        otel._authorize_plain_text("10.0.0.1", 50051, grpc=True)
    warnings = [
        record.getMessage()
        for record in caplog.records
        if SWITCH in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "http://collector:4318" in warnings[0]
    assert (
        "a private host, allowed by default; set FI_ALLOW_INSECURE_HTTP=0 to refuse"
        in warnings[0]
    )
    assert KEY not in warnings[0] and SECRET not in warnings[0]


@pytest.mark.parametrize("via", ["environment", "option"])
def test_warning_for_switch_allowed_host_names_switch_reason_and_origin(
    caplog, monkeypatch, via
):
    if via == "environment":
        monkeypatch.setenv(SWITCH, "1")
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        otel._authorize_plain_text(
            "collector.example", 50051, allow=via == "option", grpc=True
        )
    warning = next(
        record.getMessage()
        for record in caplog.records
        if SWITCH in record.getMessage()
    )
    assert "grpc://collector.example:50051" in warning
    assert "allowed by FI_ALLOW_INSECURE_HTTP / the option" in warning
    assert KEY not in warning and SECRET not in warning


def test_warning_brackets_ipv6_host(caplog):
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        otel._authorize_plain_text("fd00::1", 4318)
    assert "http://[fd00::1]:4318" in caplog.records[-1].getMessage()


def _http(**kwargs):
    exporter = otel.HTTPSpanExporter(timeout=2, **kwargs)
    exporter.shutdown()


def _template(**kwargs):
    return GET_TEMPLATE("some-eval", **kwargs)


def _exists(**kwargs):
    return CHECK_EXISTS("project", ["tag"], **kwargs)


HTTP_SITES = {"exporter": _http, "eval-template": _template, "eval-exists": _exists}
HTTP_PRIVATE = [
    "http://collector:4318",
    "http://COLLECTOR:4318",
    "http://10.1.2.3:4318",
    "http://192.168.1.5:4318",
    "http://172.20.0.5:4318",
    "http://[fd00::5]:4318",
    "http://otel.observability.svc:4318",
    "http://X.SVC.CLUSTER.LOCAL:4318",
    "http://collector.internal:4318",
    "http://nas.home.arpa:4318",
]
HTTP_REFUSED = [
    "http://collector.example:4318",
    "http://printer.local:4318",
    "http://169.254.169.254:80",
    "http://100.64.0.1:4318",
    "http://0.0.0.0:4318",
    "http://foo.svc:4318",
    "http://collector.:4318",
    "http://10.0.0.1.:4318",
    "http://10.1:4318",
    "http://2130706433:4318",
    "http://203.0.113.7:4318",
]


@pytest.mark.parametrize("site", list(HTTP_SITES))
@pytest.mark.parametrize("base", HTTP_PRIVATE)
def test_private_http_base_is_allowed_by_default(site, base, monkeypatch, sent):
    monkeypatch.setenv("FI_BASE_URL", base)
    HTTP_SITES[site]()
    if site == "eval-exists":
        assert len(sent) == 1 and sent[0][1].get("x-api-key") == KEY


@pytest.mark.parametrize("site", list(HTTP_SITES))
@pytest.mark.parametrize("base", HTTP_REFUSED)
def test_other_http_hosts_are_refused_without_sending(site, base, monkeypatch, sent):
    monkeypatch.setenv("FI_BASE_URL", base)
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        HTTP_SITES[site]()
    assert raised.value.code == "insecure_self_hosted_target"
    assert (
        SWITCH in str(raised.value)
        and KEY not in str(raised.value)
        and SECRET not in str(raised.value)
    )
    assert sent == []


@pytest.mark.parametrize("site", list(HTTP_SITES))
def test_http_strict_mode_and_option_precedence(site, monkeypatch, sent):
    monkeypatch.setenv("FI_BASE_URL", "http://collector:4318")
    monkeypatch.setenv(SWITCH, "0")
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError):
        HTTP_SITES[site]()
    assert sent == []
    HTTP_SITES[site](allow_insecure_http=True)


SWITCHED_ON = [True, 1, "1", "true", "True", " TRUE ", "yes", "on"]
NOT_SWITCHED_ON = [False, None, 0, "0", "false", "no", "off", "", " ", 2, "maybe"]


@pytest.mark.parametrize("site", [*HTTP_SITES, "grpc"])
@pytest.mark.parametrize("option", SWITCHED_ON, ids=repr)
def test_the_option_is_on_for(site, option, monkeypatch, sent):
    monkeypatch.setenv("FI_BASE_URL", "http://collector.example:4318")
    monkeypatch.setenv("FI_GRPC_URL", "http://collector.example:4317")
    {**HTTP_SITES, "grpc": _grpc}[site](allow_insecure_http=option)


@pytest.mark.parametrize("site", [*HTTP_SITES, "grpc"])
@pytest.mark.parametrize("option", NOT_SWITCHED_ON, ids=repr)
def test_the_option_is_not_on_for(site, option, monkeypatch, sent):
    monkeypatch.setenv("FI_BASE_URL", "http://collector.example:4318")
    monkeypatch.setenv("FI_GRPC_URL", "http://collector.example:4317")
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        {**HTTP_SITES, "grpc": _grpc}[site](allow_insecure_http=option)
    assert raised.value.code == "insecure_self_hosted_target"
    assert sent == []


def test_http_warning_names_only_origin_and_reason(monkeypatch, caplog):
    monkeypatch.setenv(
        "FI_BASE_URL", "http://collector:4318/private/path?token=synthetic-query"
    )
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        _http()
    warning = next(
        record.getMessage()
        for record in caplog.records
        if SWITCH in record.getMessage()
    )
    assert "http://collector:4318" in warning and "private host" in warning
    for hidden in (KEY, SECRET, "synthetic-query", "/private/path", "token"):
        assert hidden not in warning


def test_caller_session_proxy_refusal_is_unchanged(monkeypatch):
    monkeypatch.setenv("FI_BASE_URL", "http://collector:4318")
    session = requests.Session()
    session.proxies = {"http": "http://proxy.internal:3128"}
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        _http(session=session)
    assert raised.value.code == "proxied"


def _grpc(**kwargs):
    pytest.importorskip("grpc")
    pytest.importorskip("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
    otel.GRPCSpanExporter(timeout=2, **kwargs).shutdown()


@pytest.mark.parametrize(
    "target",
    [
        "http://collector:4317",
        "http://10.0.0.5:4317",
        "http://[fd00::5]:4317",
        "http://otel.observability.svc:4317",
        "http://OTEL.NS.SVC.CLUSTER.LOCAL:4317",
    ],
)
def test_private_grpc_target_plaintext_is_allowed_by_default(
    target, monkeypatch, caplog
):
    monkeypatch.setenv("FI_GRPC_URL", target)
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        _grpc()
        _grpc()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if SWITCH in record.getMessage()
    ]
    assert (
        len(warnings) == 1
        and "grpc://" in warnings[0]
        and "private host" in warnings[0]
    )
    assert KEY not in warnings[0] and SECRET not in warnings[0]


@pytest.mark.parametrize(
    "target",
    [
        "http://collector.example:4317",
        "http://printer.local:4317",
        "http://169.254.169.254:4317",
        "http://foo.svc:4317",
        "http://100.64.0.1:4317",
        "http://collector.:4317",
    ],
)
def test_other_grpc_targets_are_refused_by_default(target, monkeypatch):
    monkeypatch.setenv("FI_GRPC_URL", target)
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        _grpc()
    assert raised.value.code == "insecure_self_hosted_target" and KEY not in str(
        raised.value
    )


def test_grpc_strict_mode_and_option_precedence(monkeypatch):
    monkeypatch.setenv("FI_GRPC_URL", "http://collector:4317")
    monkeypatch.setenv(SWITCH, "0")
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError):
        _grpc()
    _grpc(allow_insecure_http=True)


@pytest.mark.parametrize("value", [None, "1", "0", "true"])
def test_futureagi_plain_grpc_remains_refused(value, monkeypatch):
    if value is not None:
        monkeypatch.setenv(SWITCH, value)
    monkeypatch.setenv("FI_GRPC_URL", "http://grpc.futureagi.com")
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        _grpc()
    assert raised.value.code == "insecure_futureagi_grpc"


@pytest.mark.parametrize("setting", [None, "0"])
@pytest.mark.parametrize("target", ["http://[::1]:4317", "[::1]:4317"])
def test_bracketed_ipv6_loopback_grpc_target_parses_and_is_allowed(
    target, setting, monkeypatch
):
    monkeypatch.setenv("FI_GRPC_URL", target)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_INSECURE", "true")
    if setting is not None:
        monkeypatch.setenv(SWITCH, setting)
    _grpc()


@pytest.mark.parametrize(
    "target", ["http://[fe80::1]:4317", "http://[fe80::1%25eth0]:4317"]
)
def test_link_local_ipv6_grpc_target_is_refused_by_default(target, monkeypatch):
    monkeypatch.setenv("FI_GRPC_URL", target)
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError):
        _grpc()


@pytest.mark.parametrize(
    "base",
    [
        "http://010.0.0.1:4318",
        "http://0x0a.0.0.1:4318",
        "http://10.1:4318",
        "http://[::ffff:10.0.0.1]:4318",
    ],
)
def test_a_noncanonical_address_fails_closed_and_the_error_says_so(
    base, monkeypatch, sent
):
    monkeypatch.setenv("FI_BASE_URL", base + "/v1/traces?token=synthetic-query-secret")
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        _http()
    message = str(raised.value)
    assert raised.value.code == "insecure_self_hosted_target"
    assert (
        "canonical address" in message
        and "another spelling of an address is refused" in message
    )
    assert (
        "synthetic-query-secret" not in message
        and KEY not in message
        and SECRET not in message
    )
    assert sent == []


@pytest.mark.parametrize("setting", [None, "0", "1"])
def test_https_endpoints_behave_the_same_whatever_the_switch(
    setting, monkeypatch, caplog
):
    if setting is not None:
        monkeypatch.setenv(SWITCH, setting)
    monkeypatch.setenv("FI_BASE_URL", "https://collector.example:4318")
    with caplog.at_level(logging.WARNING, logger=otel.logger.name):
        _http()
    assert not [
        record for record in caplog.records if "plain channel" in record.getMessage()
    ]
    monkeypatch.setenv("FI_GRPC_URL", "https://collector.example:4317")
    _grpc()
