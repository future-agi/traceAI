"""Apply a TraceConfig to the Claude Agent SDK span keys."""

import logging

import wrapt
from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry import trace as trace_api

from ._attributes import ClaudeAgentAttributes as A

logger = logging.getLogger(__name__)

_ERROR_MESSAGE = "error.message"

# Keys are matched exactly. Each content key is judged as input.value or
# output.value, so the narrower message and text settings apply to it too.
_INPUT_KEYS = frozenset({
    A.AGENT_PROMPT,
    A.AGENT_SYSTEM_PROMPT,
    A.TOOL_INPUT,
    A.TOOL_FILE_PATH,
    A.TOOL_COMMAND,
    A.TOOL_PATTERN,
    A.TOOL_URL,
    A.TOOL_SEARCH_QUERY,
    A.SUBAGENT_DESCRIPTION,
    A.SUBAGENT_PROMPT,
})
_OUTPUT_KEYS = frozenset({A.MESSAGE_CONTENT, A.TOOL_OUTPUT})


class _ClaudeAgentTraceConfig(wrapt.ObjectProxy):
    """Delegate to the supplied config, adapting only how content keys are read.

    FITracer and FiSpan apply this at span creation, later attribute writes,
    events and links. Everything else, including error details, PII and image
    redaction, stays with the original TraceConfig.
    """

    def mask(self, key, value):
        config = self.__wrapped__
        if key in _INPUT_KEYS:
            return config.mask(SpanAttributes.INPUT_VALUE, value)
        if key in _OUTPUT_KEYS:
            return config.mask(SpanAttributes.OUTPUT_VALUE, value)
        if key == A.OUTPUT:
            # The conversation's last message can be either side: judged as
            # input, then as output.
            value = config.mask(SpanAttributes.INPUT_VALUE, value)
            if value is None:
                return None
            return config.mask(SpanAttributes.OUTPUT_VALUE, value)
        if key == A.TOOL_ERROR_MESSAGE:
            # A failing tool's error text is its output: judged as error
            # detail, then as output.
            value = config.mask(_ERROR_MESSAGE, value)
            if value is None:
                return None
            return config.mask(SpanAttributes.OUTPUT_VALUE, value)
        return config.mask(key, value)


def shared_tracer(tracer: trace_api.Tracer, config: TraceConfig) -> FITracer:
    """Return a FITracer over ``tracer`` that applies ``config`` to this package's keys."""
    return FITracer(tracer, config=_ClaudeAgentTraceConfig(config))


def _settings_of(tracer: FITracer) -> _ClaudeAgentTraceConfig | None:
    """Return the TraceConfig ``tracer`` was built with, under this package's key map.

    Only ``tracer``'s own value is read, not one from the tracer it wraps. A
    value already under the key map is returned as it is, a TraceConfig is put
    under it, and anything else gives None.
    """
    try:
        config = object.__getattribute__(tracer, "_self_config")
    except AttributeError:
        return None
    # The key map is a proxy that also passes isinstance(..., TraceConfig), so it is checked first.
    if isinstance(config, _ClaudeAgentTraceConfig):
        return config
    if isinstance(config, TraceConfig):
        return _ClaudeAgentTraceConfig(config)
    return None


# The most wrapt proxies looked through to find a FITracer.
_MAX_TRACER_LINKS = 8

# What _fitracer_in returns when it meets no FITracer.
_PLAIN = object()
_HIDDEN = object()


def _fitracer_in(tracer: trace_api.Tracer) -> object:
    """Return the first FITracer met from the outside of ``tracer``, or what it is instead.

    A wrapt proxy is looked through by its own ``__wrapped__``. Any other object
    that has no ``__wrapped__`` is a plain tracer (``_PLAIN``). One that has a
    ``__wrapped__`` cannot be looked into, and neither can a chain longer than
    ``_MAX_TRACER_LINKS`` (``_HIDDEN``). An error while reading a link is raised.
    """
    link = tracer
    followed = 0
    while True:
        if isinstance(link, FITracer):
            return link
        if not isinstance(link, wrapt.ObjectProxy):
            return _HIDDEN if hasattr(link, "__wrapped__") else _PLAIN
        if followed == _MAX_TRACER_LINKS:
            return _HIDDEN
        link = object.__getattribute__(link, "__wrapped__")
        followed += 1


def _all_hidden() -> _ClaudeAgentTraceConfig:
    return _ClaudeAgentTraceConfig(
        TraceConfig(
            hide_llm_invocation_parameters=True,
            hide_inputs=True,
            hide_outputs=True,
            hide_input_messages=True,
            hide_output_messages=True,
            hide_input_images=True,
            hide_input_text=True,
            hide_output_text=True,
            hide_embedding_vectors=True,
            hide_error_details=True,
        )
    )


def subagent_tracer(tracer: trace_api.Tracer) -> FITracer:
    """Return the FITracer that SubagentTracker starts its spans on.

    Which settings apply depends on the tracer it is given:

    - a FITracer, or a wrapt proxy around one: that FITracer's own TraceConfig,
      through this package's key map, with spans started on the first tracer
      under it that is not a FITracer;
    - a FITracer whose TraceConfig cannot be read, a wrapper that is not a wrapt
      proxy but has a ``__wrapped__``, or a chain of more than
      ``_MAX_TRACER_LINKS`` proxies: every content setting and the error details
      setting on, and one warning naming the given tracer's type;
    - any other tracer: a TraceConfig read from the environment now. This
      includes a wrapper with no ``__wrapped__`` around a FITracer.
    """
    found = _fitracer_in(tracer)
    if found is _PLAIN:
        return shared_tracer(tracer, TraceConfig())
    config = None if found is _HIDDEN else _settings_of(found)
    if config is None:
        logger.warning(
            "SubagentTracker could not read the TraceConfig of the %s it was given; "
            "its spans record no content and no error details.",
            type(tracer).__name__,
        )
        config = _all_hidden()
        if found is _HIDDEN:
            return FITracer(tracer, config=config)
    inner = found
    while isinstance(inner, FITracer):
        inner = inner.__wrapped__
    return FITracer(inner, config=config)
