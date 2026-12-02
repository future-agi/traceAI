"""Apply a TraceConfig to the Claude Agent SDK span keys."""

import wrapt
from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry import trace as trace_api

from ._attributes import ClaudeAgentAttributes as A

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
