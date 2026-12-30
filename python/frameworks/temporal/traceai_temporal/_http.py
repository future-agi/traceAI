"""The HTTP session of the exporter: spans and keys go to the host of the endpoint only."""

from urllib.parse import urljoin, urlsplit

import requests

_MAX_REDIRECTS = 5


def _same_host_target(url, response):
    """Where to send the same request again, or None when the answer is not to be followed."""
    location = response.headers.get("Location")
    # Only 307 and 308 keep the method and the body.
    if response.status_code not in (307, 308) or not location:
        return None
    try:
        target = urljoin(url, location)
        old, new = urlsplit(url), urlsplit(target)
        same_host = new.hostname == old.hostname
    except ValueError:
        return None
    https_kept = new.scheme == "https" or (old.scheme, new.scheme) == ("http", "http")
    return target if same_host and https_kept else None


class SameHostSession(requests.Session):
    """Follows a 307 or 308 on the same host, except from https to http.

    Any other redirect fails the export. ``requests`` counts a 3xx as ``ok``, so it is raised here.
    """

    def request(self, method, url, **kwargs):
        kwargs["allow_redirects"] = False
        for _ in range(_MAX_REDIRECTS + 1):
            response = super().request(method, url, **kwargs)
            if not 300 <= response.status_code < 400:
                return response
            response.close()
            url = _same_host_target(url, response)
            if url is None:
                break
        raise requests.exceptions.RequestException(
            f"The trace endpoint answered with a redirect (HTTP {response.status_code}) that is not followed; "
            "set the final URL as the endpoint."
        )
