from collections.abc import Generator
from contextlib import ContextDecorator
from contextvars import Token
from functools import wraps
from inspect import isasyncgenfunction, iscoroutinefunction, isgeneratorfunction
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from fi_instrumentation.fi_types import SimulatorAttributes, SpanAttributes
from fi_instrumentation.instrumentation.helpers import safe_json_dumps
from opentelemetry.context import Context, attach, detach, get_current, get_value, set_value
from opentelemetry.util.types import AttributeValue
from typing_extensions import Self

CONTEXT_ATTRIBUTES = (
    SpanAttributes.SESSION_ID,
    SpanAttributes.GEN_AI_CONVERSATION_ID,
    SpanAttributes.USER_ID,
    SpanAttributes.METADATA,
    SpanAttributes.TAG_TAGS,
    SpanAttributes.GEN_AI_PROMPT_TEMPLATE_NAME,
    SpanAttributes.GEN_AI_PROMPT_TEMPLATE_LABEL,
    SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VERSION,
    SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VARIABLES,
    SimulatorAttributes.RUN_TEST_ID,
    SimulatorAttributes.TEST_EXECUTION_ID,
    SimulatorAttributes.CALL_EXECUTION_ID,
    SimulatorAttributes.IS_SIMULATOR_TRACE,
)


class _UsingAttributesContextManager(ContextDecorator):
    """Use a fresh instance per with/async with block; helpers also decorate sync and async functions."""

    def __init__(
        self,
        *,
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
        prompt_template: str = "",
        prompt_template_label: str = "",
        prompt_template_version: str = "",
        prompt_template_variables: Optional[Dict[str, Any]] = None,
        simulator_attributes: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._session_id = session_id
        self._user_id = user_id
        self._metadata = metadata
        self._tags = tags
        self._prompt_template = prompt_template
        self._prompt_template_label = prompt_template_label
        self._prompt_template_version = prompt_template_version
        self._prompt_template_variables = prompt_template_variables
        self._simulator_attributes = simulator_attributes

    def __call__(self, func: Callable[..., Any]) -> Callable[..., Any]:
        if iscoroutinefunction(func):
            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                token = self._attach_context()
                try:
                    return await func(*args, **kwargs)
                finally:
                    detach(token)

            return async_wrapper

        if isgeneratorfunction(func):
            from ._tracers import _Stream

            @wraps(func)
            def generator_wrapper(*args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
                token = self._attach_context()
                try:
                    stream = _Stream(func(*args, **kwargs))
                finally:
                    detach(token)
                # Only resume the producer under the captured context.
                return (yield from stream)

            return generator_wrapper

        if isasyncgenfunction(func):
            from ._tracers import _first_anext

            @wraps(func)
            async def async_generator_wrapper(*args: Any, **kwargs: Any):
                token = self._attach_context()
                try:
                    generator_context = get_current()
                finally:
                    detach(token)
                generator = func(*args, **kwargs)
                operation = _first_anext(generator)
                try:
                    while True:
                        token = attach(generator_context)
                        try:
                            try:
                                value = await operation
                            except StopAsyncIteration:
                                return
                        finally:
                            # Keep context changes made inside the body, but never
                            # leave its context attached while the consumer runs.
                            generator_context = get_current()
                            detach(token)
                        try:
                            sent = yield value
                        except GeneratorExit:
                            raise
                        except BaseException as exc:
                            operation = generator.athrow(exc)
                        else:
                            operation = generator.asend(sent)
                finally:
                    token = attach(generator_context)
                    try:
                        await generator.aclose()
                    finally:
                        detach(token)

            return async_generator_wrapper

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            token = self._attach_context()
            try:
                return func(*args, **kwargs)
            finally:
                detach(token)

        return wrapper

    def attach_context(self) -> None:
        self._token = self._attach_context()

    def _attach_context(self) -> Token[Context]:
        ctx = get_current()
        if self._session_id:
            ctx = set_value(SpanAttributes.SESSION_ID, self._session_id, ctx)
            ctx = set_value(SpanAttributes.GEN_AI_CONVERSATION_ID, self._session_id, ctx)
        if self._user_id:
            ctx = set_value(SpanAttributes.USER_ID, self._user_id, ctx)
        if self._metadata:
            ctx = set_value(
                SpanAttributes.METADATA, safe_json_dumps(self._metadata), ctx
            )
        if self._tags:
            ctx = set_value(SpanAttributes.TAG_TAGS, self._tags, ctx)
        if self._prompt_template:
            ctx = set_value(
                SpanAttributes.GEN_AI_PROMPT_TEMPLATE_NAME, self._prompt_template, ctx
            )
        if self._prompt_template_label:
            ctx = set_value(
                SpanAttributes.GEN_AI_PROMPT_TEMPLATE_LABEL, self._prompt_template_label, ctx
            )
        if self._prompt_template_version:
            ctx = set_value(
                SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VERSION,
                self._prompt_template_version,
                ctx,
            )
        if self._prompt_template_variables:
            ctx = set_value(
                SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VARIABLES,
                safe_json_dumps(self._prompt_template_variables),
                ctx,
            )
        if self._simulator_attributes:
            run_test_id = self._simulator_attributes.get("run_test_id")
            if run_test_id is not None:
                ctx = set_value(SimulatorAttributes.RUN_TEST_ID, run_test_id, ctx)
            test_execution_id = self._simulator_attributes.get("test_execution_id")
            if test_execution_id is not None:
                ctx = set_value(SimulatorAttributes.TEST_EXECUTION_ID, test_execution_id, ctx)
            call_execution_id = self._simulator_attributes.get("call_execution_id")
            if call_execution_id is not None:
                ctx = set_value(SimulatorAttributes.CALL_EXECUTION_ID, call_execution_id, ctx)
            is_simulator_trace = self._simulator_attributes.get("is_simulator_trace")
            # Explicitly check for None, not truthiness, since False is a valid boolean value
            if is_simulator_trace is not None:
                ctx = set_value(SimulatorAttributes.IS_SIMULATOR_TRACE, is_simulator_trace, ctx)
        return attach(ctx)

    def __enter__(self) -> Self:
        self.attach_context()
        return self

    async def __aenter__(self) -> Self:
        self.attach_context()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        detach(self._token)

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        detach(self._token)


class using_session(_UsingAttributesContextManager):
    """
    Context manager to add session id to the current OpenTelemetry Context. TraceAI
    instrumentations will read this Context and pass the session id as a span attribute,
    following the TraceAI semantic conventions.

    Examples:
        with using_session("my-session-id"):
            # Tracing within this block will include the span attribute:
            # "session.id" = "my-session-id"
            ...
    """

    def __init__(self, session_id: str) -> None:
        super().__init__(session_id=session_id)


class using_user(_UsingAttributesContextManager):
    """
    Context manager to add user id to the current OpenTelemetry Context. TraceAI
    instrumentations will read this Context and pass the user id as a span attribute,
    following the TraceAI semantic conventions.

    Examples:
        with using_user("my-user-id"):
            # Tracing within this block will include the span attribute:
            # "user.id" = "my-user-id"
            ...
    """

    def __init__(self, user_id: str) -> None:
        super().__init__(user_id=user_id)


class using_metadata(_UsingAttributesContextManager):
    """
    Context manager to add metadata to the current OpenTelemetry Context. TraceAI
    instrumentations will read this Context and pass the metadata as a span attribute,
    following the TraceAI semantic conventions.

    Examples:
        metadata = {
            "key-1": value_1,
            "key-2": value_2,
            ...
        }
        with using_metadata(metadata):
            # Tracing within this block will include the span attribute:
            # "metadata" = "{\"key-1\": value_1, \"key-2\": value_2, ... }"
            ...
    """

    def __init__(self, metadata: Dict[str, Any]) -> None:
        super().__init__(metadata=metadata)


class using_tags(_UsingAttributesContextManager):
    """
    Context manager to add tags to the current OpenTelemetry Context. TraceAI
    instrumentations will read this Context and pass the tags as a span attribute,
    following the TraceAI semantic conventions.

    Examples:
        tags = [
            "tag_1",
            "tag_2",
            ...
        ]
        with using_tags(tags):
            # Tracing within this block will include the span attribute:
            # "tag.tags" = "["tag_1","tag_2",...]"
            ...
    """

    def __init__(self, tags: List[str]) -> None:
        super().__init__(tags=tags)


class using_prompt_template(_UsingAttributesContextManager):
    """
    Context manager to add prompt template, with its version and variables, to the
    current OpenTelemetry Context. TraceAI instrumentations will read this
    Context and pass the prompt template as a span attribute, following the
    TraceAI semantic conventions.

    Examples:
        prompt_template = "Please describe the weather forecast for {city} on {date}"
        prompt_template_variables = {"city": "Johannesburg", date:"July 11"}
        with using_prompt_template(
            template=prompt_template,
            label="production",
            version="v1.0",
            variables=prompt_template_variables,
            ):
            # Tracing within this block will include the span attribute:
            # "llm.prompt_template.name" = "Please describe the weather forecast for {city} on {date}"
            # "llm.prompt_template.label" = "production"
            # "llm.prompt_template.version" = "v1.0"
            # "llm.prompt_template.variables" = "{\"city\": \"Johannesburg\", \"date\": \"July 11\"}"
            ...
    """

    def __init__(
        self,
        *,
        template: str = "",
        label: str = "",
        version: str = "",
        variables: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            prompt_template=template,
            prompt_template_label=label,
            prompt_template_version=version,
            prompt_template_variables=variables,
        )


class using_simulator_attributes(_UsingAttributesContextManager):
    """
    Context manager to add simulator attributes to the current OpenTelemetry Context. TraceAI
    instrumentations will read this Context and pass the simulator attributes as a span attribute,
    following the TraceAI semantic conventions.

    Examples:
        simulator_attributes = {
            "run_test_id": "550e8400-e29b-41d4-a716-446655440000",
            "test_execution_id": "660e8400-e29b-41d4-a716-446655440001",
            "call_execution_id": "770e8400-e29b-41d4-a716-446655440002",
            "is_simulator_trace": True,
        }
        with using_simulator_attributes(simulator_attributes):
            # Tracing within this block will include the span attributes:
            # "gen_ai.simulator.run_test_id" = "550e8400-e29b-41d4-a716-446655440000"
            # "gen_ai.simulator.test_execution_id" = "660e8400-e29b-41d4-a716-446655440001"
            # "gen_ai.simulator.call_execution_id" = "770e8400-e29b-41d4-a716-446655440002"
            # "gen_ai.simulator.is_simulator_trace" = True
            ...
    """
    def __init__(self, simulator_attributes: Dict[str, Any]) -> None:
        super().__init__(simulator_attributes=simulator_attributes)

class using_attributes(_UsingAttributesContextManager):
    """
    Context manager to add attributes to the current OpenTelemetry Context. TraceAI
    instrumentations will read this Context and pass the attributes to the traced span,
    following the TraceAI semantic conventions.

    It is a convenient context manager to use if you find yourself using many others, provided
    by this package, combined.

    Example:
        tags = [
            "tag_1",
            "tag_2",
            ...
        ]
        metadata = {
            "key-1": value_1,
            "key-2": value_2,
            ...
        }
        prompt_template = "Please describe the weather forecast for {city} on {date}"
        prompt_template_variables = {"city": "Johannesburg", date:"July 11"}
        prompt_template_version = "v1.0"
        with using_attributes(
            session_id="my-session-id",
            user_id="my-user-id",
            metadata=metadata,
            tags=tags,
            prompt_template=prompt_template,
            prompt_template_version=prompt_template_version,
            prompt_template_variables=prompt_template_variables,
        ):
            # Tracing within this block will include the span attribute:
            # "session.id" = "my-session-id"
            # "user.id" = "my-user-id"
            # "metadata" = "{\"key-1\": value_1, \"key-2\": value_2, ... }"
            # "tag.tags" = "["tag_1","tag_2",...]"
            # "llm.prompt_template.template" = "Please describe the weather forecast
            for {city} on {date}"
            # "llm.prompt_template.variables" = "{\"city\": \"Johannesburg\",
            \"date\": \"July 11\"}"
            # "llm.prompt_template.version " = "v1.0"



            ...

    The previous example is equivalent to doing:
        with (
            using_session("my-session-id"),
            using_user("my-user-id"),
            using_metadata(metadata),
            using_tags(tags),
            using_prompt_template(
                template=prompt_template,
                version=prompt_template_version,
                variables=prompt_template_variables,
            ),
        ):
            ...

    """

    def __init__(
        self,
        *,
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
        prompt_template: str = "",
        prompt_template_label: str = "",
        prompt_template_version: str = "",
        prompt_template_variables: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            session_id=session_id,
            user_id=user_id,
            metadata=metadata,
            tags=tags,
            prompt_template=prompt_template,
            prompt_template_label=prompt_template_label,
            prompt_template_version=prompt_template_version,
            prompt_template_variables=prompt_template_variables,
        )


def get_attributes_from_context() -> Iterator[Tuple[str, AttributeValue]]:
    for ctx_attr in CONTEXT_ATTRIBUTES:
        if (val := get_value(ctx_attr)) is not None:
            yield ctx_attr, val
