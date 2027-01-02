"""One span per tool call, also with autogen-core releases that write their own.

Such a release wraps the tool in an ``execute_tool <name>`` span on the global tracer
provider. When our spans go to that provider too, the tool call keeps that one span,
with its name and attributes, and gets ours in addition. When they go elsewhere,
AutoGen's span stays as it is and ours is a separate one.
"""

import logging
from contextlib import contextmanager
from importlib import import_module
from typing import Any, Dict, Optional

from opentelemetry import context as context_api
from opentelemetry import trace as trace_api

logger = logging.getLogger(__name__)

_MODULE = "autogen_core.tools._base"
_FUNCTION = "trace_tool_span"
_OUR_SPAN = context_api.create_key("traceai-autogen-tool-span")


class NativeToolSpan:
    def __init__(self, tracer_provider: Optional[Any] = None) -> None:
        # None: whatever the global provider is when the tool runs.
        self._provider = tracer_provider
        self._module: Any = None
        self._original: Any = None
        self._replacement: Any = None

    def install(self) -> None:
        try:
            module = import_module(_MODULE)
        except ImportError:
            return
        original = getattr(module, _FUNCTION, None)
        if original is None:
            return

        @contextmanager
        def trace_tool_span(*args: Any, **kwargs: Any):
            ours = context_api.get_value(_OUR_SPAN)
            if ours:
                # Used once: a tool that runs another tool leaves that one its span.
                span = ours.pop()
                try:
                    yield span
                except Exception as error:
                    span.set_attribute("error.type", type(error).__name__)  # AutoGen's form
                    raise
                return
            with original(*args, **kwargs) as span:
                yield span

        self._module, self._original, self._replacement = module, original, trace_tool_span
        setattr(module, _FUNCTION, trace_tool_span)

    def uninstall(self) -> None:
        if self._module is not None and getattr(self._module, _FUNCTION, None) is self._replacement:
            setattr(self._module, _FUNCTION, self._original)
        self._module = None

    def shared(self) -> bool:
        """Whether AutoGen's own span would reach the same provider as ours."""
        return self._module is not None and (
            self._provider is None or self._provider is trace_api.get_tracer_provider()
        )

    @staticmethod
    def attributes(tool: Any) -> Dict[str, Any]:
        """What AutoGen's span carries besides the name and the call ID."""
        attributes = {"gen_ai.operation.name": "execute_tool", "gen_ai.system": "autogen"}
        if tool.description:
            attributes["gen_ai.tool.description"] = tool.description
        return attributes

    @staticmethod
    def context(span: trace_api.Span) -> context_api.Context:
        """The context for the tool's run: ``span`` is current and used for AutoGen's own."""
        return context_api.set_value(_OUR_SPAN, [span], trace_api.set_span_in_context(span))
