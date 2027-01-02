"""Claude Agent SDK Instrumentor.

Main instrumentor class that provides OpenTelemetry tracing for the
Claude Agent SDK (formerly Claude Code SDK).
"""

import logging
import sys
from typing import Any, Collection, Mapping, Optional

from fi_instrumentation import TraceConfig
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

from ._attributes import ClaudeAgentAttributes, ClaudeAgentSpanKind
from ._client_wrapper import wrap_claude_query, wrap_claude_sdk_client
from ._privacy import _ClaudeAgentTraceConfig, shared_tracer

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

_instruments = ("claude-agent-sdk >= 0.1.0",)


def _attachment_manager(kwargs: Any) -> Any:
    """The shared manager passed as ``attachments`` (or ``attachment_manager``), if it can admit.

    A missing, disabled or pre-attachments core leaves tracing exactly as before.
    """
    manager = kwargs.get("attachments")
    if manager is None:
        manager = kwargs.get("attachment_manager")
    if manager is None:
        return None
    try:
        from fi_instrumentation.attachments.media_capture import active
    except ImportError:
        return None
    return manager if active(manager) else None


class ClaudeAgentInstrumentor(BaseInstrumentor):
    """OpenTelemetry Instrumentor for Claude Agent SDK.

    This instrumentor provides comprehensive tracing for Claude Agent SDK
    including:
    - Conversation/query execution
    - Assistant turns with content
    - Tool executions (built-in, MCP, custom)
    - Subagent coordination
    - Session continuity
    - Usage and cost tracking

    Usage:
        from traceai_claude_agent_sdk import ClaudeAgentInstrumentor

        # Initialize with tracer provider
        ClaudeAgentInstrumentor().instrument(tracer_provider=provider)

        # Or use default provider
        ClaudeAgentInstrumentor().instrument()

        # Use Claude Agent SDK as normal - traces are automatic
        import asyncio
        from claude_agent_sdk import query, ClaudeAgentOptions

        async def main():
            async for message in query(
                prompt="What files are in this directory?",
                options=ClaudeAgentOptions(allowed_tools=["Glob", "Read"])
            ):
                print(message)

        asyncio.run(main())
    """

    _instance: Optional["ClaudeAgentInstrumentor"] = None
    _is_instrumented: bool = False

    def __new__(cls) -> "ClaudeAgentInstrumentor":
        """Singleton pattern to ensure single instrumentation."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """Initialize the instrumentor."""
        super().__init__()
        self._tracer: Optional[trace_api.Tracer] = None
        self._config: TraceConfig | None = None
        self._original_client_class = None
        self._wrapped_client_class = None
        self._original_query = None
        self._wrapped_query = None

    def instrumentation_dependencies(self) -> Collection[str]:
        """Return the instrumentation dependencies."""
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        """Instrument the Claude Agent SDK.

        Args:
            **kwargs: Configuration options
                - tracer_provider: OpenTelemetry tracer provider
                - config: TraceConfig, or a dict of its settings; when omitted,
                  settings are read from the environment
        """
        if self._is_instrumented:
            logger.warning("Claude Agent SDK is already instrumented")
            return

        # Get tracer provider
        tracer_provider = kwargs.get("tracer_provider")
        if not tracer_provider:
            tracer_provider = trace_api.get_tracer_provider()

        # Read environment-backed settings when instrumentation starts
        given_config = kwargs.get("config")
        if isinstance(given_config, Mapping):
            given_config = TraceConfig(**given_config)
        config = TraceConfig() if given_config is None else given_config
        if not isinstance(config, TraceConfig):
            raise TypeError("config must be a TraceConfig or a dict of its settings")
        self._config = _ClaudeAgentTraceConfig(config)

        # Create tracer
        self._tracer = shared_tracer(
            trace_api.get_tracer(
                __name__,
                "0.1.0",
                tracer_provider,
            ),
            config,
        )

        # The provider-owned shared manager, passed as ``attachments`` (auto also passes
        # ``attachment_manager``). Nothing is captured unless an enabled manager is supplied.
        self._attachments = _attachment_manager(kwargs)
        self._trace_config = given_config
        self._attachment_capture = kwargs.get("attachment_capture")

        # Try to import and patch Claude Agent SDK
        try:
            self._patch_claude_agent_sdk()
            self._is_instrumented = True
            logger.info("Claude Agent SDK instrumentation enabled")
        except ImportError as e:
            logger.warning(
                f"Claude Agent SDK not installed, instrumentation skipped: {e}"
            )
        except Exception as e:
            logger.error(f"Failed to instrument Claude Agent SDK: {e}")
            raise

    def _patch_claude_agent_sdk(self) -> None:
        """Patch Claude Agent SDK classes and methods."""
        try:
            import claude_agent_sdk
        except ImportError:
            raise ImportError("Could not import claude_agent_sdk")

        # Check for ClaudeSDKClient
        if hasattr(claude_agent_sdk, "ClaudeSDKClient"):
            self._original_client_class = claude_agent_sdk.ClaudeSDKClient
            attachments = getattr(self, "_attachments", None)
            media = {} if attachments is None else dict(
                attachments=attachments,
                trace_config=getattr(self, "_trace_config", None),
                attachment_capture=getattr(self, "_attachment_capture", None),
            )
            wrapped_class = wrap_claude_sdk_client(
                self._original_client_class,
                self._tracer,
                config=self._config,
                **media,
            )
            self._wrapped_client_class = wrapped_class
            claude_agent_sdk.ClaudeSDKClient = wrapped_class

            for module in list(sys.modules.values()):
                try:
                    if module and getattr(module, "ClaudeSDKClient", None) is self._original_client_class:
                        setattr(module, "ClaudeSDKClient", wrapped_class)
                except Exception:
                    continue
            logger.debug("Patched ClaudeSDKClient")
        else:
            logger.warning("Claude Agent SDK missing ClaudeSDKClient")

        # Also patch top-level query() entry point
        if hasattr(claude_agent_sdk, "query") and callable(claude_agent_sdk.query):
            self._original_query = claude_agent_sdk.query
            wrapped_query = wrap_claude_query(
                self._original_query, self._tracer, config=self._config
            )
            self._wrapped_query = wrapped_query
            claude_agent_sdk.query = wrapped_query

            for module in list(sys.modules.values()):
                try:
                    if module and getattr(module, "query", None) is self._original_query:
                        setattr(module, "query", wrapped_query)
                except Exception:
                    continue
            logger.debug("Patched claude_agent_sdk.query")

    def _uninstrument(self, **kwargs: Any) -> None:
        """Remove Claude Agent SDK instrumentation."""
        if not self._is_instrumented:
            return

        try:
            import claude_agent_sdk

            # Restore original class
            if self._original_client_class:
                claude_agent_sdk.ClaudeSDKClient = self._original_client_class

                # Restore in other modules
                for module in list(sys.modules.values()):
                    try:
                        if module and getattr(module, "ClaudeSDKClient", None) is self._wrapped_client_class:
                            setattr(module, "ClaudeSDKClient", self._original_client_class)
                    except Exception:
                        continue

                self._original_client_class = None
                self._wrapped_client_class = None

            # Restore original top-level query()
            if self._original_query:
                claude_agent_sdk.query = self._original_query

                for module in list(sys.modules.values()):
                    try:
                        if module and getattr(module, "query", None) is self._wrapped_query:
                            setattr(module, "query", self._original_query)
                    except Exception:
                        continue

                self._original_query = None
                self._wrapped_query = None

        except ImportError:
            pass

        self._is_instrumented = False
        self._tracer = None
        self._config = None

        logger.info("Claude Agent SDK instrumentation disabled")

    @property
    def is_instrumented(self) -> bool:
        """Check if Claude Agent SDK is instrumented."""
        return self._is_instrumented


# Convenience function for simple initialization
def instrument_claude_agent_sdk(
    tracer_provider: Optional[Any] = None,
    config: TraceConfig | Mapping[str, Any] | None = None,
) -> ClaudeAgentInstrumentor:
    """Convenience function to instrument Claude Agent SDK.

    Args:
        tracer_provider: Optional OpenTelemetry tracer provider
        config: Optional TraceConfig, or a dict of its settings; when omitted,
            settings are read from the environment

    Returns:
        The instrumentor instance

    Example:
        from traceai_claude_agent_sdk import instrument_claude_agent_sdk

        instrument_claude_agent_sdk()

        # Now use Claude Agent SDK - tracing is automatic
    """
    instrumentor = ClaudeAgentInstrumentor()

    kwargs = {}
    if tracer_provider:
        kwargs["tracer_provider"] = tracer_provider

    instrumentor.instrument(config=config, **kwargs)
    return instrumentor
