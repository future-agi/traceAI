"""The one way this package opens a URL: a request goes only to the host it was built for."""

from __future__ import annotations

import urllib.request
from typing import Any


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Requests here carry API keys. None makes urllib raise HTTPError for the 3xx answer.
        return None


def open_url(request: urllib.request.Request, timeout: float) -> Any:
    """``urllib.request.urlopen`` without redirects: a 3xx answer raises ``HTTPError``."""
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)
