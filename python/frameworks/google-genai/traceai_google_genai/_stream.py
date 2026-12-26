import logging
from collections import defaultdict
from copy import deepcopy
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Callable,
    DefaultDict,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
    Union,
)

from opentelemetry import trace as trace_api
from opentelemetry.util.types import AttributeValue
from wrapt import ObjectProxy

from fi_instrumentation import safe_json_dumps
from traceai_google_genai._utils import (
    _RESPONSE_FIELDS,
    _as_output_attributes,
    _as_output_token_attributes,
    _finish_tracing,
    _input_hidden,
    _ValueAndType,
)
from traceai_google_genai._with_span import _WithSpan
from fi_instrumentation.fi_types import (
    MessageAttributes,
    FiMimeTypeValues,
    SpanAttributes,
    ToolCallAttributes,
)

if TYPE_CHECKING:
    from google.genai.types import GenerateContentResponse

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _Stream(ObjectProxy):  # type: ignore
    __slots__ = (
        "_response_accumulator",
        "_with_span",
        "_is_finished",
    )

    def __init__(
        self,
        stream: Iterator["GenerateContentResponse"],
        with_span: _WithSpan,
    ) -> None:
        super().__init__(stream)
        self._response_accumulator = _ResponseAccumulator()
        self._with_span = with_span
        self._is_finished = False

    def __iter__(self) -> Iterator["GenerateContentResponse"]:
        status = None
        try:
            for item in self.__wrapped__:
                self._response_accumulator.process_chunk(item)
                yield item
        except Exception as exception:
            status = trace_api.Status(
                status_code=trace_api.StatusCode.ERROR,
                description=f"{type(exception).__name__}: {exception}",
            )
            self._with_span.record_exception(exception)
            raise
        else:
            status = trace_api.Status(status_code=trace_api.StatusCode.OK)
        finally:
            self._finish_tracing(status=status)
            if status is None:
                # Forward early iterator closure without replacing GeneratorExit.
                try:
                    self.close()
                except Exception:
                    logger.exception("Failed to close interrupted stream")

    async def __aiter__(self) -> AsyncIterator["GenerateContentResponse"]:
        status = None
        try:
            async for item in self.__wrapped__:
                self._response_accumulator.process_chunk(item)
                yield item
        except Exception as exception:
            status = trace_api.Status(
                status_code=trace_api.StatusCode.ERROR,
                description=f"{type(exception).__name__}: {exception}",
            )
            self._with_span.record_exception(exception)
            raise
        else:
            status = trace_api.Status(status_code=trace_api.StatusCode.OK)
        finally:
            self._finish_tracing(status=status)
            if status is None:
                # Cancellation/GeneratorExit must propagate, even if cleanup fails.
                try:
                    await self.aclose()
                except Exception:
                    logger.exception("Failed to close interrupted async stream")

    def close(self) -> Any:
        try:
            if close := getattr(self.__wrapped__, "close", None):
                return close()
        finally:
            self._finish_tracing()

    async def aclose(self) -> Any:
        try:
            if aclose := getattr(self.__wrapped__, "aclose", None):
                return await aclose()
        finally:
            self._finish_tracing()

    def _finish_tracing(
        self,
        status: Optional[trace_api.Status] = None,
    ) -> None:
        if self._is_finished:
            return
        self._is_finished = True
        response_extractor = _ResponseExtractor(
            response_accumulator=self._response_accumulator,
            hide_input=_input_hidden(getattr(self._with_span, "_span", None)),
        )
        _finish_tracing(
            with_span=self._with_span,
            attributes=response_extractor.get_attributes(),
            extra_attributes=response_extractor.get_extra_attributes(),
            status=status,
        )


class _ResponseAccumulator:
    __slots__ = (
        "_is_null",
        "_values",
    )

    def __init__(self) -> None:
        self._is_null = True
        self._values = _ValuesAccumulator(
            candidates=_IndexedAccumulator(
                lambda: _ValuesAccumulator(
                    content=_ValuesAccumulator(
                        parts=_PartsAccumulator(),
                        role=_SimpleStringReplace(),
                    ),
                    finish_reason=_SimpleStringReplace(),
                ),
            ),
            usage_metadata=_DictReplace(),
            model_version=_SimpleStringReplace(),
        )

    def process_chunk(self, chunk: "GenerateContentResponse") -> None:
        self._is_null = False
        values = chunk.model_dump(exclude_unset=True, warnings=False)
        self._values += values

    def _result(self) -> Optional[Dict[str, Any]]:
        if self._is_null:
            return None
        return dict(self._values)


class _ResponseExtractor:
    __slots__ = ("_response_accumulator", "_hide_input")

    def __init__(
        self,
        response_accumulator: _ResponseAccumulator,
        hide_input: bool = False,
    ) -> None:
        self._response_accumulator = response_accumulator
        self._hide_input = hide_input

    def get_attributes(self) -> Iterator[Tuple[str, AttributeValue]]:
        if not (result := self._response_accumulator._result()):
            return
        if self._hide_input:
            # Under any input hide setting only the response-side fields are recorded, as for a
            # non-streamed call: the chunks can carry request echoes such as the call history.
            result = {k: result[k] for k in _RESPONSE_FIELDS if k in result}
        json_string = safe_json_dumps(result)
        yield from _as_output_attributes(
            _ValueAndType(json_string, FiMimeTypeValues.JSON)
        )

    def get_extra_attributes(self) -> Iterator[Tuple[str, AttributeValue]]:
        if not (result := self._response_accumulator._result()):
            return
        if model_version := result.get("model_version"):
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model_version
        if usage_metadata := result.get("usage_metadata"):
            if prompt_token_count := usage_metadata.get("prompt_token_count"):
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, int(prompt_token_count)
            yield from _as_output_token_attributes(
                usage_metadata.get("candidates_token_count"),
                usage_metadata.get("thoughts_token_count"),
            )
            if total_token_count := usage_metadata.get("total_token_count"):
                yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, int(total_token_count)
        if candidates := result.get("candidates"):
            for idx, candidate in enumerate(candidates):
                if content := candidate.get("content"):
                    if role := content.get("role"):
                        yield (
                            f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{idx}.{MessageAttributes.MESSAGE_ROLE}",
                            role,
                        )
                    if parts := content.get("parts"):
                        text_parts = []
                        tool_call_index = 0
                        for part in parts:
                            if text := part.get("text"):
                                text_parts.append(text)
                            elif function_call := part.get("function_call"):
                                # Handle function calls in streaming responses
                                if function_name := function_call.get("name"):
                                    yield (
                                        f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{idx}.{MessageAttributes.MESSAGE_TOOL_CALLS}.{tool_call_index}.{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}",
                                        function_name,
                                    )
                                if function_args := function_call.get("args"):
                                    yield (
                                        f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{idx}.{MessageAttributes.MESSAGE_TOOL_CALLS}.{tool_call_index}.{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
                                        safe_json_dumps(function_args),
                                    )
                                tool_call_index += 1
                        if text_parts:
                            yield (
                                f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{idx}.{MessageAttributes.MESSAGE_CONTENT}",
                                "".join(text_parts),
                            )


class _ValuesAccumulator:
    __slots__ = ("_values",)

    def __init__(self, **values: Any) -> None:
        self._values: Dict[str, Any] = values

    def __iter__(self) -> Iterator[Tuple[str, Any]]:
        for key, value in self._values.items():
            if value is None:
                continue
            if isinstance(value, _ValuesAccumulator):
                if dict_value := dict(value):
                    yield key, dict_value
            elif isinstance(value, _SimpleStringReplace):
                if str_value := str(value):
                    yield key, str_value
            elif isinstance(value, _StringAccumulator):
                if str_value := str(value):
                    yield key, str_value
            elif isinstance(value, (_IndexedAccumulator, _PartsAccumulator)):
                yield key, list(value)
            elif isinstance(value, _DictReplace):
                if dict_value := dict(value):
                    yield key, dict_value
            else:
                yield key, value

    def __iadd__(self, values: Optional[Mapping[str, Any]]) -> "_ValuesAccumulator":
        if not values:
            return self
        for key in self._values.keys():
            if (value := values.get(key)) is None:
                continue
            self_value = self._values[key]
            if isinstance(self_value, _ValuesAccumulator):
                if isinstance(value, Mapping):
                    self_value += value
            elif isinstance(self_value, _StringAccumulator):
                if isinstance(value, str):
                    self_value += value
            elif isinstance(self_value, _SimpleStringReplace):
                if isinstance(value, str):
                    self_value += value
            elif isinstance(self_value, (_IndexedAccumulator, _PartsAccumulator)):
                self_value += value
            elif isinstance(self_value, _DictReplace):
                if isinstance(value, Mapping):
                    self_value += value
            elif isinstance(self_value, List) and isinstance(value, Iterable):
                self_value.extend(value)
            else:
                self._values[key] = value  # replacement
        for key in values.keys():
            if key in self._values or (value := values[key]) is None:
                continue
            value = deepcopy(value)
            if isinstance(value, Mapping):
                value = _ValuesAccumulator(**value)
            self._values[key] = value  # new entry
        return self


class _StringAccumulator:
    __slots__ = ("_fragments",)

    def __init__(self) -> None:
        self._fragments: List[str] = []

    def __str__(self) -> str:
        return "".join(self._fragments)

    def __iadd__(self, value: Optional[str]) -> "_StringAccumulator":
        if not value:
            return self
        # If the value is a list of strings, extend with all of them
        if isinstance(value, list):
            self._fragments.extend(value)
        # If the value is a dict with a text field, add just the text
        elif isinstance(value, dict) and "text" in value:
            self._fragments.append(value["text"])
        # Otherwise treat as a string
        else:
            self._fragments.append(str(value))
        return self


class _IndexedAccumulator:
    __slots__ = ("_indexed",)

    def __init__(self, factory: Callable[[], _ValuesAccumulator]) -> None:
        self._indexed: DefaultDict[int, _ValuesAccumulator] = defaultdict(factory)

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        for _, values in sorted(self._indexed.items()):
            yield dict(values)

    def __iadd__(
        self, values: Optional[Union[Mapping[str, Any], List[Any]]]
    ) -> "_IndexedAccumulator":
        if not values:
            return self
        if isinstance(values, Mapping):
            values = [values]
        for v in values:
            if v and hasattr(v, "get"):
                self._indexed[v.get("index") or 0] += v
        return self


class _PartsAccumulator:
    """Coalesce adjacent text; keep calls distinct unless their IDs match."""

    __slots__ = ("_parts", "_function_calls", "_text_part")

    def __init__(self) -> None:
        self._parts: List[_ValuesAccumulator] = []
        self._function_calls: Dict[str, _ValuesAccumulator] = {}
        self._text_part: Optional[_ValuesAccumulator] = None

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        for part in self._parts:
            yield dict(part)

    def __iadd__(
        self, values: Optional[Union[Mapping[str, Any], List[Any]]]
    ) -> "_PartsAccumulator":
        if not values:
            return self
        if isinstance(values, Mapping):
            values = [values]
        for value in values:
            if not isinstance(value, Mapping) or not value:
                continue
            part = deepcopy(dict(value))
            # Only plain text fragments can share a part. Media, calls and
            # text carrying metadata retain their own boundaries and ordering.
            text_only = isinstance(part.get("text"), str) and all(
                key == "text" or val is None for key, val in part.items()
            )
            if text_only and self._text_part is not None:
                self._text_part += part
                continue
            self._text_part = None
            function_call = part.get("function_call")
            call_id = function_call.get("id") if isinstance(function_call, Mapping) else None
            has_id = isinstance(call_id, str) and bool(call_id)
            accumulator = self._function_calls.get(call_id) if has_id else None
            if accumulator is None:
                # Positions restart in each chunk, and names (or even arguments)
                # can be identical for distinct calls. Do not guess their identity.
                accumulator = _ValuesAccumulator(
                    text=_StringAccumulator(),
                    function_call=_DictReplace(),
                )
                self._parts.append(accumulator)
                if has_id:
                    self._function_calls[call_id] = accumulator
            else:
                # Merge argument fields only after establishing call identity.
                previous_args = dict(accumulator).get("function_call", {}).get("args")
                updates = {key: val for key, val in function_call.items() if val is not None}
                if isinstance(previous_args, Mapping) and isinstance(updates.get("args"), Mapping):
                    updates["args"] = {**previous_args, **updates["args"]}
                part["function_call"] = updates
            accumulator += part
            if text_only:
                self._text_part = accumulator
        return self


class _SimpleStringReplace:
    __slots__ = ("_str_val",)

    def __init__(self) -> None:
        self._str_val: str = ""

    def __str__(self) -> str:
        return self._str_val

    def __iadd__(self, value: Optional[str]) -> "_SimpleStringReplace":
        if not value:
            return self
        self._str_val = value
        return self


class _DictReplace:
    __slots__ = ("_val",)

    def __init__(self) -> None:
        self._val: Optional[Dict[Any, Any]] = None

    def __iter__(self) -> Iterator[Tuple[Any, Any]]:
        if self._val is not None:
            yield from self._val.items()

    def __iadd__(self, value: Optional[Mapping[Any, Any]]) -> "_DictReplace":
        if not value:
            return self
        if self._val is None:
            self._val = dict(value)  # First chunk
        else:
            self._val.update(value)  # Merge subsequent chunks
        return self
