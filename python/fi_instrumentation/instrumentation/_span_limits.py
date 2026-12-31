"""What a span keeps when it has more attributes than its limit, the same with every OpenTelemetry release.

A call writes its output and its token counts last. Up to OpenTelemetry 1.45 the oldest
attribute makes room for a new one, so a long conversation loses its first messages. Since
1.46 the new attribute is dropped instead, which would be the output and the tokens.
"""

import re
from typing import Any, Mapping

from opentelemetry.attributes import BoundedAttributes
from opentelemetry.version import __version__ as _OTEL_VERSION

#: Since 1.46 a full span drops a new attribute, and what a sampler returns is added to the
#: caller's attributes instead of replacing them.
OTEL_1_46 = tuple(int(part) for part in re.findall(r"\d+", _OTEL_VERSION)[:2]) >= (1, 46)


class _NewestAttributes(BoundedAttributes):
    """Attributes in which the oldest one makes room for a new one."""

    def _setitem_locked(self, key: str, value: Any) -> None:
        if self.maxlen and key not in self._dict and len(self._dict) >= self.maxlen:
            del self._dict[next(iter(self._dict))]
            self.dropped += 1
        super()._setitem_locked(key, value)


def keep_newest_attributes(span: Any) -> None:
    """Let the oldest attribute of a span that has just started make room for a new one."""
    if not OTEL_1_46:
        return
    attributes = getattr(span, "_attributes", None)
    if type(attributes) is BoundedAttributes:
        attributes.__class__ = _NewestAttributes  # The span and its lock stay the same.


def newest_attributes(attributes: Mapping[str, Any], tracer: Any) -> Mapping[str, Any]:
    """The attributes of a new span that fit its limit: the last ones."""
    limit = getattr(getattr(tracer, "_span_limits", None), "max_span_attributes", None)
    if not OTEL_1_46 or not limit or len(attributes) <= limit:
        return attributes
    return dict(list(attributes.items())[-limit:])
