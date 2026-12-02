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


def subagent_tracer(tracer: trace_api.Tracer) -> FITracer:
    """Return the FITracer that SubagentTracker starts its spans on.

    For a FITracer, its own TraceConfig is used through this package's key map,
    over the first tracer under it that is not a FITracer. If that TraceConfig
    cannot be read, a warning naming the tracer's type is logged and every
    content setting and the error details setting are turned on. Any other tracer
    gets a TraceConfig read from the environment now.
    """
    if not isinstance(tracer, FITracer):
        return shared_tracer(tracer, TraceConfig())
    config = _settings_of(tracer)
    if config is None:
        logger.warning(
            "SubagentTracker could not read the TraceConfig of the %s it was given; "
            "its spans record no content and no error details.",
            type(tracer).__name__,
        )
        config = _ClaudeAgentTraceConfig(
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
    inner = tracer
    while isinstance(inner, FITracer):
        inner = inner.__wrapped__
    return FITracer(inner, config=config)
