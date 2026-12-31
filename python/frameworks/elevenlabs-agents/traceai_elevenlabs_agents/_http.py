"""The one way this package opens a URL: keys are sent only to the configured host."""

from __future__ import annotations

import re
import urllib.request
from typing import Any, Optional, Tuple

# Scheme, host and port of a URL. It takes plain host names and addresses only, which every
# URL parser reads in the same way.
_ORIGIN = re.compile(r"(https?)://([a-z0-9._-]+|\[[0-9a-f:.]+\])(?::(\d+))?(?:[/?]|$)", re.IGNORECASE)


def _origin(url: str) -> Optional[Tuple[str, str, int]]:
    match = _ORIGIN.match(url)
    if match is None:
        return None
    scheme, host = match[1].lower(), match[2].lower()
    return scheme, host, int(match[3] or (443 if scheme == "https" else 80))


def _may_follow(old: Optional[Tuple[str, str, int]], new: Optional[Tuple[str, str, int]]) -> bool:
    """Same host, never https to http, and the same port or http to https on the default ports."""
    if old is None or new is None:
        return False
    (old_scheme, old_host, old_port), (scheme, host, port) = old, new
    if host != old_host or (old_scheme, scheme) == ("https", "http"):
        return False
    to_https = (old_scheme, old_port, scheme, port) == ("http", 80, "https", 443)
    return port == old_port or to_https


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # None makes urllib raise HTTPError for the 3xx answer.
        return None


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request is None or not _may_follow(_origin(req.full_url), _origin(request.full_url)):
            return None
        return request


def open_url(request: urllib.request.Request, timeout: float, *, same_host_redirects: bool = False) -> Any:
    """``urllib.request.urlopen``, but a redirect answer raises ``HTTPError``.

    With ``same_host_redirects`` a redirect of a GET on the same host is followed.
    """
    handler = _SameHostRedirect() if same_host_redirects else _NoRedirect()
    return urllib.request.build_opener(handler).open(request, timeout=timeout)


def describe_status(status: int, setting: str) -> str:
    """The status for an error message; a redirect names the setting to change."""
    if status in (301, 302, 303, 307, 308):
        return "HTTP {0}, a redirect that is not followed; set the final URL as {1}".format(status, setting)
    return "HTTP {0}".format(status)
