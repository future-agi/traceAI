"""The HTTP session of the exporter: it sends to the configured endpoint only."""

import requests


class NoRedirectSession(requests.Session):
    """A redirect answer fails the export. ``requests`` counts a 3xx as ``ok``, so it is raised here."""

    def request(self, method, url, **kwargs):
        kwargs["allow_redirects"] = False
        response = super().request(method, url, **kwargs)
        if 300 <= response.status_code < 400:
            response.close()
            raise requests.exceptions.RequestException(
                f"The trace endpoint answered with a redirect (HTTP {response.status_code}); it is not followed."
            )
        return response
