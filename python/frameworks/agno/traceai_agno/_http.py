"""The HTTP session of the exporter: keys are sent only to the configured host."""

import os
import re
from urllib.parse import urljoin

import requests

_MAX_REDIRECTS = 5
# OpenTelemetry loads a session from these only when it is given none.
_CREDENTIAL_PROVIDERS = (
    "OTEL_PYTHON_EXPORTER_OTLP_HTTP_CREDENTIAL_PROVIDER",
    "OTEL_PYTHON_EXPORTER_OTLP_HTTP_TRACES_CREDENTIAL_PROVIDER",
)
# Scheme, host and port of a prepared URL. It takes plain host names and addresses only,
# which every URL parser reads in the same way.
_ORIGIN = re.compile(
    r"(https?)://(?:[^@/?#\\\s]*@)?([a-z0-9._-]+|\[[0-9a-f:.]+\])(?::(\d+))?[/?]",
    re.IGNORECASE,
)


def _origin(url):
    match = _ORIGIN.match(url)
    if match is None:
        return None
    scheme, host = match[1].lower(), match[2].lower()
    return scheme, host, int(match[3] or (443 if scheme == "https" else 80))


def _may_follow(old, new):
    """Same host, never https to http, and the same port or http to https on the default ports."""
    if old is None or new is None:
        return False
    (old_scheme, old_host, old_port), (scheme, host, port) = old, new
    if host != old_host or (old_scheme, scheme) == ("https", "http"):
        return False
    to_https = (old_scheme, old_port, scheme, port) == ("http", 80, "https", 443)
    return port == old_port or to_https


def _same_host_target(url, response):
    """The URL to send the same request to again, as ``requests`` sends it, or None."""
    location = response.headers.get("Location")
    # Only 307 and 308 keep the method and the body.
    if response.status_code not in (307, 308) or not location:
        return None
    try:
        prepared = requests.PreparedRequest()
        prepared.prepare_url(urljoin(url, location.encode("latin-1").decode()), None)
    except ValueError:  # also what requests raises for a URL that it cannot send
        return None
    return prepared.url if _may_follow(_origin(url), _origin(prepared.url)) else None


def follow_same_host(session):
    """Make ``session`` follow a 307 or 308 on the same host only, and return it.

    Any other redirect fails the export. ``requests`` counts a 3xx as ``ok``, so it is raised here.
    """
    send = session.send

    def send_same_host(request, **kwargs):
        kwargs["allow_redirects"] = False
        for _ in range(_MAX_REDIRECTS + 1):
            response = send(request, **kwargs)
            if not 300 <= response.status_code < 400:
                return response
            response.close()
            target = _same_host_target(request.url, response)
            if target is None:
                break
            request = request.copy()
            request.url = target
            request.prepare_cookies(session.cookies)
        raise requests.exceptions.RequestException(
            f"The trace endpoint answered with a redirect (HTTP {response.status_code}) that is not followed; "
            "set the final URL as the endpoint."
        )

    session.send = send_same_host
    # requests itself finds no redirect, so only the code above follows one.
    session.get_redirect_target = lambda response: None
    return session


def same_host_exporter(exporter_class, **options):
    """``exporter_class(**options)`` with a session that follows redirects on the same host only."""
    if not any(os.environ.get(name) for name in _CREDENTIAL_PROVIDERS):
        session = follow_same_host(requests.Session())
        return exporter_class(session=session, **options)
    exporter = exporter_class(**options)
    # Older releases hold the session themselves, newer ones in their transport.
    client = getattr(exporter, "_client", None)
    for holder in (exporter, getattr(client, "_transport", None)):
        session = getattr(holder, "_session", None)
        if isinstance(session, requests.Session):
            follow_same_host(session)
    return exporter
