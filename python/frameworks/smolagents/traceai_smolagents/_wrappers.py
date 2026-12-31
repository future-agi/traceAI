import logging
from enum import Enum
from functools import wraps
from inspect import signature, isgeneratorfunction, unwrap
from types import SimpleNamespace
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterator,
    Mapping,
    Optional,
    Tuple,
)

from fi_instrumentation import TraceConfig, get_attributes_from_context
from fi_instrumentation import safe_json_dumps as _json_dumps
from fi_instrumentation.fi_types import (
    FiMimeTypeValues,
    FiSpanKindValues,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
    ToolAttributes,
    ToolCallAttributes,
)
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.util.types import AttributeValue
from traceai_smolagents._stream import _trace_stream

if TYPE_CHECKING:
    from smolagents.tools import Tool

logger = logging.getLogger(__name__)


# Values come from the application: arrays without a truth value, tables with dates as
# keys, models without the usual fields. Nothing below may turn such a value into an
# error of the traced call.


def _record(step: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """Run one recording step; None when it fails.

    Own parameters here and below are positional only: ``kwargs`` are the application's
    and can have any name.
    """
    try:
        return step(*args, **kwargs)
    except Exception as error:  # noqa: BLE001 - see above
        logger.debug("%s was not recorded: %s", getattr(step, "__name__", "value"), type(error).__name__)
        return None


def _attributes(
    source: Callable[..., Iterator[Tuple[str, Any]]], /, *args: Any, **kwargs: Any
) -> Dict[str, Any]:
    """The attributes ``source`` yields, up to the first one that cannot be read."""
    attributes: Dict[str, Any] = {}
    _record(lambda: attributes.update(source(*args, **kwargs)))
    return attributes


def _call_arguments(method: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """The bound arguments, or nothing: a call that does not fit raises its own error."""
    return _record(_bind_arguments, method, *args, **kwargs) or {}


def _string_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _string_keys(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_string_keys(item) for item in value]
    return value


def safe_json_dumps(value: Any) -> str:
    try:
        return _json_dumps(value)
    except Exception:  # noqa: BLE001 - keys that are not strings, cycles, failing __str__
        pass
    text = _record(lambda: _json_dumps(_string_keys(value)))
    return text if text is not None else _json_dumps(f"<{type(value).__name__}>")


def _is_empty(value: Any) -> bool:
    try:
        return not value
    except Exception:  # noqa: BLE001 - arrays and tables have no single truth value
        return False


def _flatten(
    mapping: Optional[Mapping[str, Any]]
) -> Iterator[Tuple[str, AttributeValue]]:
    if not mapping:
        return
    for key, value in mapping.items():
        if value is None:
            continue
        if isinstance(value, Mapping):
            for sub_key, sub_value in _flatten(value):
                yield f"{key}.{sub_key}", sub_value
        elif isinstance(value, list) and any(
            isinstance(item, Mapping) for item in value
        ):
            for index, sub_mapping in enumerate(value):
                for sub_key, sub_value in _flatten(sub_mapping):
                    yield f"{key}.{index}.{sub_key}", sub_value
        else:
            if isinstance(value, Enum):
                value = value.value
            yield key, value


def _get_input_value(method: Callable[..., Any], /, *args: Any, **kwargs: Any) -> str:
    arguments = _strip_method_args(_call_arguments(method, *args, **kwargs))
    return safe_json_dumps(arguments)


def _bind_arguments(
    method: Callable[..., Any], /, *args: Any, **kwargs: Any
) -> Dict[str, Any]:
    method_signature = signature(method)
    bound_args = method_signature.bind(*args, **kwargs)
    bound_args.apply_defaults()
    return bound_args.arguments


def _strip_method_args(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in arguments.items() if key not in ("self", "cls")
    }


def _additional_args(additional_args: Any, hidden: bool) -> str:
    """The arguments as JSON; while the input is hidden, only their names."""
    if hidden:
        if not isinstance(additional_args, Mapping):
            return REDACTED_VALUE
        additional_args = {str(name): REDACTED_VALUE for name in additional_args}
    return safe_json_dumps(additional_args)


def _smolagent_run_attributes(
    agent: Any, arguments: dict[str, Any], config: Any = None
) -> Iterator[Tuple[str, AttributeValue]]:
    # The task and the arguments are what input.value of the same span holds.
    hide_input = _hides(config, *_INPUT_SETTINGS)
    # A managed agent's prompt is part of the messages, its description of the request.
    hide_prompt = _hides(config, "hide_inputs", "hide_input_messages", "hide_input_text")
    if task := agent.task:
        yield "smolagents.task", REDACTED_VALUE if hide_input else task
    if additional_args := arguments.get("additional_args"):
        yield "smolagents.additional_args", _additional_args(additional_args, hide_input)
    yield "smolagents.max_steps", agent.max_steps
    yield "smolagents.tools_names", list(agent.tools.keys())
    for managed_agent_index, managed_agent in enumerate(agent.managed_agents.values()):
        yield f"smolagents.managed_agents.{managed_agent_index}.name", managed_agent.name
        yield (
            f"smolagents.managed_agents.{managed_agent_index}.description",
            REDACTED_VALUE if hide_prompt else managed_agent.description,
        )
        if getattr(managed_agent, "additional_prompting", None):
            yield (
                f"smolagents.managed_agents.{managed_agent_index}.additional_prompting",
                REDACTED_VALUE if hide_prompt else managed_agent.additional_prompting,
            )
        elif getattr(managed_agent, "managed_agent_prompt", None):
            yield (
                f"smolagents.managed_agents.{managed_agent_index}.managed_agent_prompt",
                REDACTED_VALUE if hide_prompt else managed_agent.managed_agent_prompt,
            )
        if getattr(managed_agent, "agent", None):
            yield (
                f"smolagents.managed_agents.{managed_agent_index}.max_steps",
                managed_agent.agent.max_steps,
            )
            yield (
                f"smolagents.managed_agents.{managed_agent_index}.tools_names",
                list(managed_agent.agent.tools.keys()),
            )


class _TimeoutWrapper:
    """Carry the OTel context into the SDK's code-execution timeout thread."""

    def __call__(self, wrapped, instance, args, kwargs):
        timeout_decorator = wrapped(*args, **kwargs)

        def decorate(function):
            @wraps(function)
            def call(*call_args, **call_kwargs):
                parent_context = context_api.get_current()

                @wraps(function)
                def run_in_context(*worker_args, **worker_kwargs):
                    token = context_api.attach(parent_context)
                    try:
                        return function(*worker_args, **worker_kwargs)
                    finally:
                        context_api.detach(token)

                return timeout_decorator(run_in_context)(*call_args, **call_kwargs)
            return call
        return decorate


class _RunIterator:
    """Keep a run alive while isolating its producer context at every boundary."""

    def __init__(self, iterator, span, producer_context, finish):
        self._iterator = iterator
        self._span = span
        self._producer_context = producer_context
        self._finish = finish
        self._last = None
        self._ended = False

    def __iter__(self):
        return self

    def __next__(self):
        return self._advance("__next__")

    def send(self, value):
        # Ordinary iterators support next/send(None), but not send(value).
        return self._advance("__next__") if value is None else self._advance("send", value)

    def throw(self, *args):
        return self._advance("throw", *args)

    def close(self):
        return self._advance("close")

    def _end(self):
        if not self._ended:
            self._ended = True
            self._span.end()

    def _advance(self, method, *args):
        token = context_api.attach(self._producer_context)
        try:
            try:
                if method == "close":
                    try:
                        close = self._iterator.close
                    except AttributeError:
                        # Releasing map/other ordinary iterators may finalize an
                        # owned generator. Do so before restoring the consumer.
                        self._iterator = iter(())
                        result = None
                    else:
                        result = close()
                else:
                    result = getattr(self._iterator, method)(*args)
            except StopIteration as stopped:
                try:
                    if not self._ended and method != "close":
                        # Native runs yield their final answer; decorators may
                        # instead return it as the generator's terminal value.
                        self._finish(stopped.value if stopped.value is not None else self._last)
                finally:
                    self._end()
                raise
            except GeneratorExit:
                self._end()
                raise
            except BaseException as exc:
                if not self._ended:
                    self._span.record_exception(exc)
                    self._span.set_status(trace_api.Status(trace_api.StatusCode.ERROR, str(exc)))
                self._end()
                raise
            else:
                if method == "close":
                    # Closing or abandoning a stream is not a successful run.
                    self._end()
                else:
                    self._last = result
                return result
        finally:
            self._producer_context = context_api.get_current()
            context_api.detach(token)

    def __del__(self):
        try:
            if not self._ended:
                self.close()
        except BaseException:
            # Explicit close propagates errors; finalization cannot do so.
            pass
        finally:
            token = context_api.attach(self._producer_context)
            try:
                self._iterator = None
            finally:
                context_api.detach(token)


class _ModelUsage:
    """The tokens on the model spans of one run, without those of the agents it calls.

    A model class of the application's own has no span. The run is then the only place with
    its tokens, also when a tool or a callback of the run asks a model that has one.
    """

    _KEY = context_api.create_key("traceai-smolagents-run-usage")

    def __init__(self, model: Any = None) -> None:
        self._model = model
        self._calls: list[Tuple[bool, int]] = []
        self._read_from_model = False

    def add(self, model: Any, tokens: int, read_from_model: bool = False) -> None:
        by_agent = model is not None and model is self._model
        self._calls.append((by_agent, tokens))
        if by_agent and read_from_model:
            self._read_from_model = True

    def covers(self, run_tokens: int) -> bool:
        """Whether the model spans have all the tokens that the run span shows."""
        by_agent = [tokens for own, tokens in self._calls if own]
        # Early releases keep the counts of the last call on the model. An agent that shares
        # its model with another one then adds up the other's, so its total says nothing.
        if by_agent and self._read_from_model:
            return True
        if run_tokens <= 0:
            return False
        # The agent's own model, or a class around a model that has spans.
        return sum(by_agent) >= run_tokens or sum(tokens for _, tokens in self._calls) == run_tokens

    def attach_to(self, context: context_api.Context) -> context_api.Context:
        return context_api.set_value(self._KEY, self, context)

    @classmethod
    def current(cls) -> "_ModelUsage":
        """The usage of the run that calls the model; of nothing outside a run."""
        usage = context_api.get_value(cls._KEY)
        return usage if isinstance(usage, cls) else cls()


class _RunWrapper:
    def __init__(self, tracer: trace_api.Tracer) -> None:
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        span_name = f"{instance.__class__.__name__}.run"
        agent = instance
        arguments = _call_arguments(wrapped, *args, **kwargs)
        span = self._tracer.start_span(
            span_name,
            attributes=_attributes(
                _flatten,
                {
                    GEN_AI_SPAN_KIND: AGENT,
                    INPUT_VALUE: _get_input_value(
                        wrapped,
                        *args,
                        **kwargs,
                    ),
                    **_attributes(
                        _smolagent_run_attributes, agent, arguments,
                        getattr(self._tracer, "_self_config", None),
                    ),
                    **dict(get_attributes_from_context()),
                    **_attributes(_get_raw_input, args, **kwargs),
                },
            ),
        )

        def finish(agent_output):
            span.set_status(trace_api.StatusCode.OK)
            _record(record_result, agent_output)

        def record_result(agent_output):
            if arguments.get("stream"):
                # 1.20 yields FinalAnswerStep; older SDKs yield the answer itself.
                try:
                    from smolagents.memory import FinalAnswerStep
                except ImportError:
                    pass
                else:
                    if isinstance(agent_output, FinalAnswerStep):
                        agent_output = agent_output.output
            # A full run result carries the task and the model input messages (`steps`; up to
            # smolagents 1.21 the field is `messages`): while an input hide setting is on, only its
            # output is recorded.
            if (
                _hides_input(span)
                and hasattr(agent_output, "output")
                and (hasattr(agent_output, "steps") or hasattr(agent_output, "messages"))
            ):
                agent_output = agent_output.output
            text = _record(str, agent_output)
            span.set_attribute(OUTPUT_VALUE, _get_raw_output(agent_output) if text is None else text)
            span.set_attribute(
                GEN_AI_USAGE_INPUT_TOKENS, agent.monitor.total_input_token_count
            )
            span.set_attribute(
                GEN_AI_USAGE_OUTPUT_TOKENS, agent.monitor.total_output_token_count
            )
            span.set_attribute(
                GEN_AI_USAGE_TOTAL_TOKENS,
                agent.monitor.total_input_token_count
                + agent.monitor.total_output_token_count,
            )
            if model_usage.covers(run_tokens() - tokens_before):
                # The model spans have these tokens; a total counts them there.
                span.set_attribute(SpanAttributes.FI_USAGE_CONTRIBUTION, "none")

        def run_tokens():
            return agent.monitor.total_input_token_count + agent.monitor.total_output_token_count

        # A run with reset=False goes on counting where the last one stopped.
        tokens_before = (_record(run_tokens) or 0) if arguments.get("reset") is False else 0
        model_usage = _ModelUsage(getattr(agent, "model", None))
        token = context_api.attach(model_usage.attach_to(trace_api.set_span_in_context(span)))
        streaming = False
        try:
            # Keep SDK initialization and validation eager, including errors.
            agent_output = wrapped(*args, **kwargs)
            if arguments.get("stream") and isinstance(agent_output, Iterator):
                iterator = _RunIterator(agent_output, span, context_api.get_current(), finish)
                streaming = True
                return iterator
            finish(agent_output)
            return agent_output
        except BaseException as exc:
            span.record_exception(exc)
            span.set_status(trace_api.Status(trace_api.StatusCode.ERROR, str(exc)))
            raise
        finally:
            context_api.detach(token)
            if not streaming:
                span.end()


class _StepWrapper:
    def __init__(self, tracer: trace_api.Tracer) -> None:
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        agent = instance
        span_name = f"Step {agent.step_number}"
        def finish(span, result):
            step_log = args[0] if args else kwargs["memory_step"]
            span.set_attribute(OUTPUT_VALUE, _get_raw_output(result))
            if step_log.observations is not None:
                span.set_attribute(OUTPUT_VALUE, step_log.observations)
            if step_log.error is not None:
                span.record_exception(step_log.error)
                span.set_status(trace_api.Status(trace_api.StatusCode.ERROR, str(step_log.error)))
            else:
                span.set_status(trace_api.StatusCode.OK)

        attributes = {
            GEN_AI_SPAN_KIND: CHAIN,
            INPUT_VALUE: _get_input_value(wrapped, *args, **kwargs),
            **dict(get_attributes_from_context()),
            **_attributes(_get_raw_input, args, **kwargs),
        }
        # functools.wraps preserves generator identity in __wrapped__, not in
        # the outer function's flags. Invoke the outer callable, never bypass it.
        if isgeneratorfunction(unwrap(wrapped)):
            return _trace_stream(
                self._tracer, span_name, attributes,
                lambda: wrapped(*args, **kwargs), finish,
            )
        with self._tracer.start_as_current_span(span_name, attributes=attributes) as span:
            result = wrapped(*args, **kwargs)
            finish(span, result)
            return result


def _llm_input_messages(messages: list[Any]) -> Iterator[Tuple[str, Any]]:
    for i, message in enumerate(messages):
        if not isinstance(message, Mapping):
            message = {"role": message.role, "content": message.content}
        content = message.get("content")
        if content:
            if isinstance(content, str):
                yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}", content
            elif isinstance(content, list):
                for index, subcontent in enumerate(content):
                    if subcontent.get("type") == "text":
                        yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}.{index}.{MESSAGE_CONTENT_TYPE}", "text"
                        yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}.{index}.{MESSAGE_CONTENT_TEXT}", subcontent.get(
                            "text"
                        )
                    elif subcontent.get("type") == "image_url":
                        if image_url := subcontent.get("image_url"):
                            yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}.{index}.{MESSAGE_CONTENT_TYPE}", "image"
                            yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}.{index}.{MESSAGE_CONTENT_IMAGE}", image_url.get(
                                "url"
                            )
                    elif subcontent.get("type") == "input_audio":
                        if input_audio := subcontent.get("input_audio"):
                            yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}.{index}.{MESSAGE_CONTENT_TYPE}", "audio"
                            yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}.{index}.{MESSAGE_CONTENT_AUDIO}", input_audio.get(
                                "data"
                            )

            yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_ROLE}", message.get("role", "")


def _llm_output_messages(output_message: Any) -> Iterator[Tuple[str, Any]]:
    if (role := getattr(output_message, "role", None)) is not None:
        yield (
            f"{GEN_AI_OUTPUT_MESSAGES}.0.{MESSAGE_ROLE}",
            role,
        )
    if (content := getattr(output_message, "content", None)) is not None:
        yield (
            f"{GEN_AI_OUTPUT_MESSAGES}.0.{MESSAGE_CONTENT}",
            content,
        )
    if isinstance(tool_calls := getattr(output_message, "tool_calls", None), list):
        for tool_call_index, tool_call in enumerate(tool_calls):
            if (tool_call_id := getattr(tool_call, "id", None)) is not None:
                yield (
                    f"{GEN_AI_OUTPUT_MESSAGES}.0.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_ID}",
                    tool_call_id,
                )
            if (function := getattr(tool_call, "function", None)) is not None:
                if (name := getattr(function, "name", None)) is not None:
                    yield (
                        f"{GEN_AI_OUTPUT_MESSAGES}.0.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_FUNCTION_NAME}",
                        name,
                    )
                arguments = getattr(function, "arguments", None)
                if isinstance(arguments, (dict, str)):
                    yield (
                        f"{GEN_AI_OUTPUT_MESSAGES}.0.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
                        arguments if isinstance(arguments, str) else safe_json_dumps(arguments),
                    )


def _output_value_and_mime_type(output: Any) -> Iterator[Tuple[str, Any]]:
    yield OUTPUT_MIME_TYPE, JSON
    yield OUTPUT_VALUE, output.model_dump_json()


def _llm_invocation_parameters(
    model: Any, arguments: Mapping[str, Any]
) -> Iterator[Tuple[str, Any]]:
    model_kwargs = _ if isinstance(_ := getattr(model, "kwargs", {}), dict) else {}
    kwargs = _ if isinstance(_ := arguments.get("kwargs"), dict) else {}
    yield GEN_AI_REQUEST_PARAMETERS, safe_json_dumps(model_kwargs | kwargs)


def _llm_tools(tools_to_call_from: list[Any]) -> Iterator[Tuple[str, Any]]:
    from smolagents import Tool
    from smolagents.models import get_tool_json_schema

    if not isinstance(tools_to_call_from, list):
        return
    for tool_index, tool in enumerate(tools_to_call_from):
        if isinstance(tool, Tool):
            yield (
                f"{GEN_AI_TOOL_DEFINITIONS}.{tool_index}.{TOOL_JSON_SCHEMA}",
                safe_json_dumps(get_tool_json_schema(tool)),
            )


def _tools(tool: "Tool") -> Iterator[Tuple[str, Any]]:
    if tool_name := getattr(tool, "name", None):
        yield GEN_AI_TOOL_NAME, tool_name
    if tool_description := getattr(tool, "description", None):
        yield GEN_AI_TOOL_DESCRIPTION, tool_description
    yield TOOL_PARAMETERS, safe_json_dumps(tool.inputs)


def _input_value_and_mime_type(
    arguments: Mapping[str, Any]
) -> Iterator[Tuple[str, Any]]:
    yield INPUT_MIME_TYPE, JSON
    yield INPUT_VALUE, safe_json_dumps(arguments)


class _Media:
    """The shared attachment manager and its local restrictions (None manager: capture off)."""

    __slots__ = ("manager", "trace_config", "capture")

    def __init__(self, manager: Any = None, trace_config: Any = None, capture: Any = None) -> None:
        self.manager, self.trace_config, self.capture = manager, trace_config, capture


class _ModelWrapper:
    def __init__(self, tracer: trace_api.Tracer, method_name: str = "__call__", media: Any = None) -> None:
        self._tracer = tracer
        self._method_name = method_name
        self._media = media if media is not None else _Media()

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        arguments = _call_arguments(wrapped, *args, **kwargs)
        span_name = f"{instance.__class__.__name__}.{self._method_name}"
        model = instance
        with self._tracer.start_as_current_span(
            span_name,
            attributes={
                GEN_AI_SPAN_KIND: LLM,
                **_attributes(_input_value_and_mime_type, arguments),
                **_attributes(_llm_invocation_parameters, instance, arguments),
                **_attributes(_llm_input_messages, arguments.get("messages", [])),
                **dict(get_attributes_from_context()),
                **_attributes(_get_raw_input, args, **kwargs),
            },
        ) as span:
            owner_token = None
            if self._media.manager is not None:
                from traceai_smolagents._attachments import capture_model_images, owner_context

                if capture_model_images(self._media.manager, span, arguments.get("messages"),
                                        trace_config=self._media.trace_config, capture=self._media.capture):
                    # These images are captured here (now or on an earlier call); a provider
                    # adapter below must not upload them again.
                    owner_token = context_api.attach(owner_context())
            try:
                output_message = wrapped(*args, **kwargs)
            finally:
                if owner_token is not None:
                    context_api.detach(owner_token)
            span.set_status(trace_api.StatusCode.OK)
            span.set_attribute(OUTPUT_VALUE, _get_raw_output(output_message))
            # Modern SDKs return usage on ChatMessage; historical releases
            # expose counts on the model. Never let missing usage break a call.
            usage = getattr(output_message, "token_usage", None)
            if usage is not None and isinstance(getattr(usage, "input_tokens", None), int):
                input_tokens, output_tokens = usage.input_tokens, usage.output_tokens
            else:
                input_tokens = getattr(model, "last_input_token_count", None)
                output_tokens = getattr(model, "last_output_token_count", None)
            if isinstance(input_tokens, int):
                span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, input_tokens)
            if isinstance(output_tokens, int):
                span.set_attribute(GEN_AI_USAGE_OUTPUT_TOKENS, output_tokens)
            if isinstance(input_tokens, int) and isinstance(output_tokens, int):
                span.set_attribute(GEN_AI_USAGE_TOTAL_TOKENS, input_tokens + output_tokens)
                _ModelUsage.current().add(
                    model, input_tokens + output_tokens, read_from_model=usage is None)
            if (model_id := getattr(model, "model_id", None)) is not None:
                span.set_attribute(GEN_AI_REQUEST_MODEL, model_id)
            _record(span.set_attributes, _attributes(_llm_output_messages, output_message))
            _record(
                span.set_attributes,
                _attributes(_llm_tools, arguments.get("tools_to_call_from", [])),
            )
            _record(span.set_attributes, _attributes(_output_value_and_mime_type, output_message))
        return output_message


class _ModelStreamAccumulator:
    """Keep output fragments, not SDK response objects or transport handles."""

    def __init__(self, hide_raw_output: bool = False, model: Any = None) -> None:
        self._hide_raw_output = hide_raw_output
        self._model = model
        self._content: list[str] = []
        self._tools: dict[int, dict[str, Any]] = {}
        self._input_tokens: Optional[int] = None
        self._output_tokens: Optional[int] = None
        # Taken while the agent makes the call; the stream may end in another context.
        self._run_usage = _ModelUsage.current()

    def add(self, chunk: Any) -> None:
        if isinstance(content := getattr(chunk, "content", None), str):
            self._content.append(content)
        # smolagents exposes incremental usage (including per-token local
        # models), not running totals. Absence must not become a zero count.
        usage = getattr(chunk, "token_usage", None)
        if isinstance(count := getattr(usage, "input_tokens", None), int):
            self._input_tokens = (self._input_tokens or 0) + count
        if isinstance(count := getattr(usage, "output_tokens", None), int):
            self._output_tokens = (self._output_tokens or 0) + count
        for delta in getattr(chunk, "tool_calls", None) or []:
            index = getattr(delta, "index", None)
            if not isinstance(index, int):
                continue
            tool = self._tools.setdefault(index, {
                "id": "", "type": "function", "function": {"name": "", "arguments": ""},
            })
            for field in ("id", "type"):
                if isinstance(value := getattr(delta, field, None), str) and value:
                    tool[field] = value
            function = getattr(delta, "function", None)
            # The framework treats a function name as a replacement and
            # arguments as fragments, grouped by the provider's tool index.
            if isinstance(name := getattr(function, "name", None), str) and name:
                tool["function"]["name"] = name
            if isinstance(arguments := getattr(function, "arguments", None), str):
                tool["function"]["arguments"] += arguments

    def finish(self, span: trace_api.Span) -> None:
        output = {
            "role": "assistant", "content": "".join(self._content),
            "tool_calls": list(self._tools.values()),
        }
        message = SimpleNamespace(
            role=output["role"], content=output["content"],
            tool_calls=[SimpleNamespace(
                id=tool["id"], function=SimpleNamespace(**tool["function"]),
            ) for tool in self._tools.values()],
        )
        # The raw JSON duplicates message content. FITracer only masks the
        # structured fields for granular message/text privacy settings.
        if not self._hide_raw_output:
            span.set_attribute(OUTPUT_VALUE, safe_json_dumps(output))
            span.set_attribute(OUTPUT_MIME_TYPE, JSON)
        span.set_attributes(dict(_llm_output_messages(message)))
        if self._input_tokens is not None:
            span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, self._input_tokens)
        if self._output_tokens is not None:
            span.set_attribute(GEN_AI_USAGE_OUTPUT_TOKENS, self._output_tokens)
        if self._input_tokens is not None and self._output_tokens is not None:
            span.set_attribute(GEN_AI_USAGE_TOTAL_TOKENS, self._input_tokens + self._output_tokens)
            self._run_usage.add(self._model, self._input_tokens + self._output_tokens)


class _ModelStreamWrapper:
    def __init__(self, tracer: trace_api.Tracer, config: TraceConfig) -> None:
        self._tracer = tracer
        self._config = config

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        arguments = _call_arguments(wrapped, *args, **kwargs)
        # input.value is the entire request (including text and image bytes),
        # not just the fields FITracer masks for granular privacy flags.
        hide_raw_input = any((
            self._config.hide_input_messages, self._config.hide_input_text,
            self._config.hide_input_images,
        ))
        attributes = {
            GEN_AI_SPAN_KIND: LLM,
            **({} if hide_raw_input else _attributes(_input_value_and_mime_type, arguments)),
            **_attributes(_llm_invocation_parameters, instance, arguments),
            **_attributes(_llm_input_messages, arguments.get("messages", [])),
            **_attributes(_llm_tools, arguments.get("tools_to_call_from", [])),
            **dict(get_attributes_from_context()),
            **({} if hide_raw_input else _attributes(_get_raw_input, args, **kwargs)),
        }
        if (model_id := getattr(instance, "model_id", None)) is not None:
            attributes[GEN_AI_REQUEST_MODEL] = model_id
        accumulator = _ModelStreamAccumulator(
            hide_raw_output=self._config.hide_output_messages or self._config.hide_output_text,
            model=instance,
        )
        return _trace_stream(
            self._tracer, f"{instance.__class__.__name__}.generate_stream", attributes,
            lambda: wrapped(*args, **kwargs),
            lambda span, result: span.set_status(trace_api.StatusCode.OK),
            on_chunk=lambda chunk: _record(accumulator.add, chunk),
            on_end=lambda span: _record(accumulator.finish, span),
        )


class _ToolCallWrapper:
    def __init__(self, tracer: trace_api.Tracer, media: Any = None) -> None:
        self._tracer = tracer
        self._media = media if media is not None else _Media()

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        span_name = f"{instance.__class__.__name__}"
        with self._tracer.start_as_current_span(
            span_name,
            attributes={
                GEN_AI_SPAN_KIND: TOOL,
                INPUT_VALUE: _get_input_value(
                    wrapped,
                    *args,
                    **kwargs,
                ),
                **_attributes(_tools, instance),
                **dict(get_attributes_from_context()),
                **_attributes(_get_raw_input, args, **kwargs),
            },
        ) as span:
            response = wrapped(*args, **kwargs)
            if self._media.manager is not None:
                from traceai_smolagents._attachments import capture_tool_image

                capture_tool_image(self._media.manager, span, response,
                                   trace_config=self._media.trace_config, capture=self._media.capture)
            span.set_attribute(OUTPUT_VALUE, _get_raw_output(response))
            span.set_status(trace_api.StatusCode.OK)
            _record(
                span.set_attributes,
                _attributes(
                    _output_value_and_mime_type_for_tool_span,
                    response=response,
                    output_type=getattr(instance, "output_type", None),
                ),
            )
        return response


def _output_value_and_mime_type_for_tool_span(
    response: Any, output_type: str
) -> Iterator[Tuple[str, Any]]:
    if output_type in (
        "string",
        "boolean",
        "integer",
        "number",
    ):
        yield OUTPUT_VALUE, response
        yield OUTPUT_MIME_TYPE, TEXT
    elif output_type == "object":
        yield OUTPUT_VALUE, safe_json_dumps(response)
        yield OUTPUT_MIME_TYPE, JSON

    # TODO: handle other types


def _get_raw_input(args: Any, /, **kwargs: Any) -> Iterator[Tuple[str, Any]]:
    raw_input = safe_json_dumps({
        "args": _record(_to_dict, args),
        **{key: _record(_to_dict, value) for key, value in kwargs.items()},
    })

    yield INPUT_VALUE, raw_input


_INPUT_SETTINGS = ("hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images")


def _hides(config: Any, *settings: str) -> bool:
    return any(getattr(config, name, False) for name in settings)


def _hides_input(span: Any) -> bool:
    return _hides(getattr(span, "_self_config", None), *_INPUT_SETTINGS)


def _get_raw_output(response: Any):
    raw_output = _record(_to_dict, response)

    return safe_json_dumps({} if _is_empty(raw_output) else raw_output)


def _to_dict(result: Any) -> Any:
    if _is_empty(result):
        return {}
    # this method has some Json serializability issue in the Smolagents library
    # if isinstance(result, ChatMessage):
    #     return result.dict()
    if hasattr(result, "to_dict"):
        try:
            return result.to_dict()
        except Exception as error:  # noqa: BLE001 - recording a value must not fail the call
            # Tool.to_dict() validates the tool's source for export and rejects tools
            # that run fine, such as one that calls a module-level helper.
            logger.debug("%s.to_dict() raised %s", type(result).__name__, type(error).__name__)
            return {"name": getattr(result, "name", type(result).__name__)}
    elif hasattr(result, "__dict__"):
        return result.__dict__
    elif isinstance(result, list):
        return [_to_dict(item) for item in result]
    elif isinstance(result, dict):
        return {key: _to_dict(value) for key, value in result.items()}
    else:
        return result


# span attributes
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
INPUT_VALUE = SpanAttributes.INPUT_VALUE
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_PROMPTS = SpanAttributes.GEN_AI_PROMPTS
GEN_AI_USAGE_OUTPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_TOTAL_TOKENS = SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS
GEN_AI_TOOL_DEFINITIONS = SpanAttributes.GEN_AI_TOOL_DEFINITIONS
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
GEN_AI_TOOL_DESCRIPTION = SpanAttributes.GEN_AI_TOOL_DESCRIPTION
GEN_AI_TOOL_NAME = SpanAttributes.GEN_AI_TOOL_NAME
TOOL_PARAMETERS = SpanAttributes.TOOL_PARAMETERS

# message attributes
MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON = (
    MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON
)
MESSAGE_FUNCTION_CALL_NAME = MessageAttributes.MESSAGE_FUNCTION_CALL_NAME
MESSAGE_NAME = MessageAttributes.MESSAGE_NAME
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
MESSAGE_TOOL_CALLS = MessageAttributes.MESSAGE_TOOL_CALLS

# message content attributes
MESSAGE_CONTENT_TYPE = MessageContentAttributes.MESSAGE_CONTENT_TYPE
MESSAGE_CONTENT_IMAGE = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
MESSAGE_CONTENT_TEXT = MessageContentAttributes.MESSAGE_CONTENT_TEXT
MESSAGE_CONTENT_AUDIO = MessageContentAttributes.MESSAGE_CONTENT_AUDIO
MESSAGE_AUDIO_TRANSCRIPT = MessageContentAttributes.MESSAGE_AUDIO_TRANSCRIPT


# mime types
JSON = FiMimeTypeValues.JSON.value
TEXT = FiMimeTypeValues.TEXT.value

# span kinds
AGENT = FiSpanKindValues.AGENT.value
CHAIN = FiSpanKindValues.CHAIN.value
LLM = FiSpanKindValues.LLM.value
TOOL = FiSpanKindValues.TOOL.value

# tool attributes
TOOL_JSON_SCHEMA = ToolAttributes.TOOL_JSON_SCHEMA

# tool call attributes
TOOL_CALL_FUNCTION_ARGUMENTS_JSON = ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON
TOOL_CALL_FUNCTION_NAME = ToolCallAttributes.TOOL_CALL_FUNCTION_NAME
TOOL_CALL_ID = ToolCallAttributes.TOOL_CALL_ID
