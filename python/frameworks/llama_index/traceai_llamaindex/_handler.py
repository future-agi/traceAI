import asyncio
import copy
import dataclasses
import inspect
import json
import logging
import re
import weakref
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial, singledispatch, singledispatchmethod
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from queue import SimpleQueue
from threading import RLock, Thread
from time import sleep, time, time_ns
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncGenerator,
    DefaultDict,
    Dict,
    Generator,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    SupportsFloat,
    Tuple,
    TypeVar,
    Union,
)

from fi_instrumentation import TraceConfig, get_attributes_from_context, safe_json_dumps
from fi_instrumentation.fi_types import (
    DocumentAttributes,
    EmbeddingAttributes,
    FiMimeTypeValues,
    FiSpanKindValues,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    RerankerAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from llama_index.core import QueryBundle
# Legacy agents were removed in 0.13 in favor of workflow agents. Register
# whichever real SDK types exist, including both on transitional releases.
_agent_types = []
try:
    from llama_index.core.base.agent.types import BaseAgent, BaseAgentWorker
except ModuleNotFoundError as exc:
    if exc.name not in {"llama_index.core.base.agent", "llama_index.core.base.agent.types"}:
        raise
else:
    _agent_types.extend((BaseAgent, BaseAgentWorker))
try:
    from llama_index.core.agent.workflow import BaseWorkflowAgent
except ImportError:
    pass  # Not present on the supported 0.10 releases.
else:
    _agent_types.append(BaseWorkflowAgent)
from llama_index.core.base.base_retriever import BaseRetriever
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.base.llms.base import BaseLLM
from llama_index.core.base.llms.types import (
    ChatMessage,
    ChatResponse,
    CompletionResponse,
)
from llama_index.core.base.response.schema import (
    RESPONSE_TYPE,
    AsyncStreamingResponse,
    PydanticResponse,
    Response,
    StreamingResponse,
)
from llama_index.core.bridge.pydantic import BaseModel, PrivateAttr
from llama_index.core.instrumentation.event_handlers import BaseEventHandler
from llama_index.core.instrumentation.events import BaseEvent
from llama_index.core.instrumentation.events.agent import (
    AgentChatWithStepEndEvent,
    AgentChatWithStepStartEvent,
    AgentRunStepEndEvent,
    AgentRunStepStartEvent,
    AgentToolCallEvent,
)
from llama_index.core.instrumentation.events.chat_engine import (
    StreamChatDeltaReceivedEvent,
    StreamChatEndEvent,
    StreamChatErrorEvent,
    StreamChatStartEvent,
)
from llama_index.core.instrumentation.events.embedding import (
    EmbeddingEndEvent,
    EmbeddingStartEvent,
)
from llama_index.core.instrumentation.events.llm import (
    LLMChatEndEvent,
    LLMChatInProgressEvent,
    LLMChatStartEvent,
    LLMCompletionEndEvent,
    LLMCompletionInProgressEvent,
    LLMCompletionStartEvent,
    LLMPredictEndEvent,
    LLMPredictStartEvent,
    LLMStructuredPredictEndEvent,
    LLMStructuredPredictStartEvent,
)
from llama_index.core.instrumentation.events.query import QueryEndEvent, QueryStartEvent
from llama_index.core.instrumentation.events.rerank import (
    ReRankEndEvent,
    ReRankStartEvent,
)
from llama_index.core.instrumentation.events.retrieval import (
    RetrievalEndEvent,
    RetrievalStartEvent,
)
from llama_index.core.instrumentation.events.span import SpanDropEvent
from llama_index.core.instrumentation.events.synthesis import (
    GetResponseEndEvent,
    GetResponseStartEvent,
    SynthesizeEndEvent,
    SynthesizeStartEvent,
)
from llama_index.core.instrumentation.span import BaseSpan
from llama_index.core.instrumentation.span_handlers import BaseSpanHandler
from llama_index.core.multi_modal_llms import MultiModalLLM
from llama_index.core.schema import BaseNode, NodeWithScore, QueryType
from llama_index.core.tools import BaseTool
from llama_index.core.types import RESPONSE_TEXT_TYPE
try:
    from llama_index.core.workflow.errors import WorkflowDone
except ModuleNotFoundError as exc:
    if exc.name not in {"llama_index.core.workflow", "llama_index.core.workflow.errors"}:
        raise
    _workflow_done_exceptions = ()
else:
    _workflow_done_exceptions = (WorkflowDone,)


def _cancelled_by_user_types() -> Tuple[type, ...]:
    """WorkflowCancelledByUser from standalone Workflows and old core, if present."""
    types: List[type] = []
    for module_name in ("workflows.errors", "llama_index.core.workflow.errors"):
        try:
            cancel_type = getattr(import_module(module_name), "WorkflowCancelledByUser")
        except (ImportError, AttributeError):
            continue
        if cancel_type not in types:
            types.append(cancel_type)
    return tuple(types)


_cancelled_by_user_exceptions = _cancelled_by_user_types()

# Workflows 2.16+ reports cancellation and step/run output through these
# instrumentation events. Older releases do not define them.
try:
    from workflows.runtime.types.step_function import (
        SpanCancelledEvent,
        WorkflowRunOutputEvent,
        WorkflowStepOutputEvent,
    )
except ImportError:
    SpanCancelledEvent = WorkflowRunOutputEvent = WorkflowStepOutputEvent = None

from opentelemetry import context as context_api
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.trace import Span, Status, StatusCode, Tracer, set_span_in_context
from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel as PydanticBaseModel
from pydantic.v1.json import pydantic_encoder
from typing_extensions import assert_never
from wrapt import FunctionWrapper

from ._provider import provider_name
from ._stream import _AsyncResponseStream, _ResponseStream, _response_span, _stream_capture
from ._usage import token_counts

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# Cancellation is not an exception: the span is ERROR "cancelled" with these
# attributes and no exception event, like the other traceAI integrations.
LLAMA_INDEX_CANCELLED = "llama_index.cancelled"
LLAMA_INDEX_CANCEL_REASON = "llama_index.cancel_reason"
WORKFLOW_CANCELLED_BY_USER = "workflow cancelled by user"

LLAMA_INDEX_VERSION = tuple(map(int, version("llama-index-core").split(".")[:3]))

STREAMING_FINISHED_EVENTS = (
    LLMChatEndEvent,
    LLMCompletionEndEvent,
    StreamChatEndEvent,
)
STREAMING_IN_PROGRESS_EVENTS = (
    LLMChatInProgressEvent,
    LLMCompletionInProgressEvent,
    StreamChatDeltaReceivedEvent,
)

if LLAMA_INDEX_VERSION < (0, 10, 44):

    class ExceptionEvent:  # Dummy substitute
        exception: BaseException

elif not TYPE_CHECKING:
    from llama_index.core.instrumentation.events.exception import ExceptionEvent


class _StreamingStatus(Enum):
    FINISHED = auto()
    IN_PROGRESS = auto()


class _Span(BaseSpan):
    if not hasattr(BaseSpan, "model_fields"):
        __slots__ = ("__weakref__",)  # Pydantic v1 models have none

        class Config:
            # Pydantic v1 otherwise turns dispatch descriptors into fields.
            keep_untouched = (singledispatchmethod,)

    _otel_span: Span = PrivateAttr()
    _config: TraceConfig = PrivateAttr()
    _attributes: Dict[str, AttributeValue] = PrivateAttr()
    _list_attr_len: DefaultDict[str, int] = PrivateAttr()
    _active: bool = PrivateAttr()
    _span_kind: Optional[str] = PrivateAttr()
    _parent: Optional["_Span"] = PrivateAttr()
    _first_token_timestamp: Optional[int] = PrivateAttr()
    _waiting_for_streaming: bool = PrivateAttr()
    _response_streaming: bool = PrivateAttr()
    _last_updated_at: float = PrivateAttr()
    _stream_chunks: List[str] = PrivateAttr()
    _stream_content: str = PrivateAttr()
    _cancelled: bool = PrivateAttr()
    _cancel_reason: Optional[str] = PrivateAttr()
    _workflow_run: bool = PrivateAttr()
    _run_handler: Any = PrivateAttr()
    _instance: Any = PrivateAttr()
    _span_name: str = PrivateAttr()

    def __init__(
        self,
        otel_span: Span,
        config: Optional[TraceConfig] = None,
        span_kind: Optional[str] = None,
        parent: Optional["_Span"] = None,
        instance: Any = None,
        span_name: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._config = config if config is not None else TraceConfig()
        self._otel_span = otel_span
        self._active = otel_span.is_recording()
        self._span_kind = span_kind
        self._parent = parent
        self._instance = instance
        self._span_name = span_name
        self._first_token_timestamp = None
        self._attributes = {}
        self._waiting_for_streaming = False
        self._response_streaming = False
        self._last_updated_at = time()
        self._list_attr_len: DefaultDict[str, int] = defaultdict(int)
        self._stream_chunks = []
        self._stream_content = ""
        self._cancelled = False
        self._cancel_reason = None
        self._workflow_run = False
        self._run_handler = None

    def __setitem__(self, key: str, value: AttributeValue) -> None:
        self._attributes[key] = value

    def record_exception(self, exception: BaseException) -> None:
        self._otel_span.record_exception(exception)

    def cancel(self, reason: Optional[str] = None) -> None:
        """Mark the span cancelled; ``end()`` then exports ERROR "cancelled"."""
        self._cancelled = True
        if reason and not self._cancel_reason:
            self._cancel_reason = reason

    def finish(self, exception: Optional[BaseException] = None) -> None:
        """End the span, treating cancellation exceptions as cancellation."""
        if isinstance(exception, (GeneratorExit, asyncio.CancelledError, *_cancelled_by_user_exceptions)):
            self.cancel(
                WORKFLOW_CANCELLED_BY_USER
                if isinstance(exception, _cancelled_by_user_exceptions)
                else None
            )
            exception = None
        self.end(exception)

    def end(self, exception: Optional[BaseException] = None) -> None:
        if not self._active:
            return
        self._active = False
        # A workflow run's handler holds the run's Context; release it on
        # every way the span ends, including span_drop.
        self._run_handler = None
        if exception is None and self._cancelled:
            self[LLAMA_INDEX_CANCELLED] = True
            if self._cancel_reason:
                self[LLAMA_INDEX_CANCEL_REASON] = self._cancel_reason
            status = Status(status_code=StatusCode.ERROR, description="cancelled")
        elif exception is None:
            status = Status(status_code=StatusCode.OK)
        else:
            self._otel_span.record_exception(exception)
            # Follow the format in OTEL SDK for description, see:
            # https://github.com/open-telemetry/opentelemetry-python/blob/2b9dcfc5d853d1c10176937a6bcaade54cda1a31/opentelemetry-api/src/opentelemetry/trace/__init__.py#L588  # noqa E501
            description = f"{type(exception).__name__}: {exception}"
            status = Status(status_code=StatusCode.ERROR, description=description)
        self[GEN_AI_SPAN_KIND] = self._span_kind or CHAIN
        self._otel_span.set_status(status=status)
        self._otel_span.set_attributes(self._attributes)
        self._otel_span.end()

    @property
    def waiting_for_streaming(self) -> bool:
        return self._active and self._waiting_for_streaming

    @property
    def active(self) -> bool:
        return self._active

    @property
    def context(self) -> context_api.Context:
        return set_span_in_context(self._otel_span)

    def process_input(self, instance: Any, bound_args: inspect.BoundArguments) -> None:
        try:
            self[INPUT_VALUE] = safe_json_dumps(bound_args.arguments)
            self[INPUT_MIME_TYPE] = JSON
            # Add raw input
            self[INPUT_VALUE] = safe_json_dumps(bound_args.arguments)
        except BaseException as e:
            logger.exception(str(e))
            pass

    def process_output(self, instance: Any, result: Any) -> None:
        if isinstance(result, (StreamingResponse, AsyncStreamingResponse)):
            # Their __str__ consumes the generator, including provider I/O.
            self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(result))
            self[OUTPUT_MIME_TYPE] = JSON
            return
        if OUTPUT_VALUE in self._attributes:
            # If the output value was set up by event handling, we don't
            # need to continue
            return
        if result is None:
            return
        if repr_str := _show_repr_str(result):
            self[OUTPUT_VALUE] = repr_str
            # Add raw output
            self[OUTPUT_VALUE] = repr_str
            return
        if isinstance(result, (Generator, AsyncGenerator)):
            return
        if isinstance(instance, (BaseEmbedding,)):
            # these outputs are too large
            return
        if isinstance(result, (str, SupportsFloat, bool)):
            self[OUTPUT_VALUE] = str(result)
            self[OUTPUT_VALUE] = str(result)
        elif isinstance(result, BaseModel):
            _ensure_result_model_is_serializable(result)
            try:
                self[OUTPUT_VALUE] = result.model_dump_json(exclude_unset=True)
                self[OUTPUT_MIME_TYPE] = JSON
                # Add raw output
                self[OUTPUT_VALUE] = result.model_dump_json(exclude_unset=True)
            except BaseException as e:
                logger.exception(str(e))
        else:
            try:
                self[OUTPUT_VALUE] = safe_json_dumps(result)
                self[OUTPUT_MIME_TYPE] = JSON
                # Add raw output
                self[OUTPUT_VALUE] = safe_json_dumps(result)
            except BaseException as e:
                logger.exception(str(e))

    @singledispatchmethod
    def process_instance(self, instance: Any) -> None: ...

    @process_instance.register(BaseLLM)
    @process_instance.register(MultiModalLLM)
    def _(self, instance: Union[BaseLLM, MultiModalLLM]) -> None:
        if provider := provider_name(instance):
            self["gen_ai.provider.name"] = provider
        if metadata := instance.metadata:
            self[GEN_AI_REQUEST_MODEL] = metadata.model_name
            self[GEN_AI_REQUEST_PARAMETERS] = _dump_json_unset(metadata)

    @process_instance.register
    def _(self, instance: BaseEmbedding) -> None:
        if name := instance.model_name:
            self[EMBEDDING_MODEL_NAME] = name

    @process_instance.register
    def _(self, instance: BaseTool) -> None:
        metadata = instance.metadata
        self[GEN_AI_TOOL_DESCRIPTION] = metadata.description
        try:
            self[GEN_AI_TOOL_NAME] = metadata.get_name()
        except BaseException:
            pass
        try:
            self[TOOL_PARAMETERS] = metadata.fn_schema_str
        except BaseException:
            pass

    def process_event(self, event: BaseEvent) -> None:
        try:
            self._process_event(event)
        except Exception:
            # Reading attributes from an event must never keep a finished
            # stream's span open until the sweeper ends it.
            logger.exception(
                f"Error processing event of type {event.__class__.__qualname__}"
            )
        if not self.waiting_for_streaming:
            return
        if isinstance(event, STREAMING_FINISHED_EVENTS):
            self.end()
            self.notify_parent(_StreamingStatus.FINISHED)
        elif isinstance(event, STREAMING_IN_PROGRESS_EVENTS):
            if self._first_token_timestamp is None:
                timestamp = time_ns()
                self._otel_span.add_event(
                    "First Token Stream Event", timestamp=timestamp
                )
                self._first_token_timestamp = timestamp
            self._last_updated_at = time()
            self.notify_parent(_StreamingStatus.IN_PROGRESS)
        elif isinstance(event, (ExceptionEvent, StreamChatErrorEvent)):
            self.finish(event.exception)
            self.notify_parent(_StreamingStatus.FINISHED, event.exception)

    def process_response_chunk(self, chunk: Any) -> None:
        if not self.active:
            return
        if isinstance(chunk, str):
            self._stream_content += chunk
            self[OUTPUT_VALUE] = self._stream_content
            self._attributes.pop(OUTPUT_MIME_TYPE, None)
        self._last_updated_at = time()
        self.notify_parent(_StreamingStatus.IN_PROGRESS)

    def notify_parent(
        self, status: _StreamingStatus, exception: Optional[BaseException] = None
    ) -> None:
        if not (parent := self._parent) or not parent.waiting_for_streaming:
            return
        if status is _StreamingStatus.IN_PROGRESS:
            parent._last_updated_at = time()
        else:
            if parent._response_streaming:
                # A container can synthesize more tokens after the model ends.
                # Its observer owns the final outcome, including errors/close.
                return
            if self._cancelled:
                parent.cancel(self._cancel_reason)
            parent.finish(exception)
        parent.notify_parent(status, exception)

    @singledispatchmethod
    def _process_event(self, event: BaseEvent) -> None:
        # LlamaIndex packages add event types over time; ignoring one is not
        # a problem the application needs to see.
        logger.debug("Unhandled event of type %s", event.__class__.__qualname__)

    if SpanCancelledEvent is not None:

        @_process_event.register(SpanCancelledEvent)
        def _(self, event: Any) -> None:
            self.cancel(event.reason)

    if WorkflowStepOutputEvent is not None:

        @_process_event.register(WorkflowStepOutputEvent)
        @_process_event.register(WorkflowRunOutputEvent)
        def _(self, event: Any) -> None:
            # The step or run result already reaches prepare_to_exit_span.
            ...

    @_process_event.register
    def _(self, event: ExceptionEvent) -> None:
        # Error payloads can echo hidden inputs even when outputs are visible.
        if not self._config.hide_error_details:
            self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: AgentChatWithStepStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = AGENT
        self[INPUT_VALUE] = event.user_msg
        self._attributes.pop(INPUT_MIME_TYPE, None)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: AgentChatWithStepEndEvent) -> None:
        self[OUTPUT_VALUE] = str(event.response)
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.response))

    @_process_event.register
    def _(self, event: AgentRunStepStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = AGENT
        if input := event.input:
            self[INPUT_VALUE] = input
            self._attributes.pop(INPUT_MIME_TYPE, None)
            self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: AgentRunStepEndEvent) -> None:
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event))
        # FIXME: not sure what to do here with interim outputs since
        # there is no corresponding semantic convention.
        ...

    @_process_event.register
    def _(self, event: AgentToolCallEvent) -> None:
        tool = event.tool
        if name := tool.name:
            self[GEN_AI_TOOL_NAME] = name
        self[GEN_AI_TOOL_DESCRIPTION] = tool.description
        self[TOOL_PARAMETERS] = safe_json_dumps(tool.get_parameters_dict())
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: EmbeddingStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = EMBEDDING
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: EmbeddingEndEvent) -> None:
        # The chunks are the embedded input text. fi-instrumentation-otel 1.2.2
        # and earlier do not mask the embedding text or every vector copy, so
        # the hide flags are applied here as well.
        hide_text = _hides_embedding_text(self._config)
        hide_vectors = bool(getattr(self._config, "hide_embedding_vectors", False))
        i = self._list_attr_len[EMBEDDING_EMBEDDINGS]
        for text, vector in zip(event.chunks, event.embeddings):
            if not hide_text:
                self[f"{EMBEDDING_EMBEDDINGS}.{i}.{EMBEDDING_TEXT}"] = text
            if not hide_vectors:
                self[f"{EMBEDDING_EMBEDDINGS}.{i}.{EMBEDDING_VECTOR}"] = vector
            i += 1
        self._list_attr_len[EMBEDDING_EMBEDDINGS] = i
        if not hide_vectors:
            # The output of an embedding call is its vectors, not the chunks.
            vectors = safe_json_dumps(event.embeddings)
            self[EMBEDDING_EMBEDDINGS] = vectors
            self[OUTPUT_VALUE] = vectors

    @_process_event.register
    def _(self, event: StreamChatStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = LLM
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: StreamChatDeltaReceivedEvent) -> None:
        delta = event.delta
        self._stream_chunks.append(_to_dict(event))
        if isinstance(delta, str):
            self._stream_content += delta
        elif isinstance(delta, dict):
            content = delta.get("content", "")
            self._stream_content += str(content)

    @_process_event.register
    def _(self, event: StreamChatErrorEvent) -> None:
        if not self.waiting_for_streaming:
            self.record_exception(event.exception)
        if not self._config.hide_error_details:
            self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: StreamChatEndEvent) -> None:
        self[OUTPUT_VALUE] = safe_json_dumps(self._stream_chunks)
        self[OUTPUT_VALUE] = self._stream_content
        self._stream_content = ""
        self._stream_chunks.clear()

    @_process_event.register
    def _(self, event: LLMPredictStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = LLM
        template = event.template
        self[GEN_AI_PROMPT_TEMPLATE_NAME] = template.get_template()
        variable_names: List[str] = template.template_vars
        argument_values: Dict[str, str] = {
            **template.kwargs,
            **(event.template_args if event.template_args else {}),
        }
        template_arguments = {
            variable_name: argument_values.get(variable_name)
            for variable_name in variable_names
        }
        if template_arguments:
            self[GEN_AI_PROMPT_TEMPLATE_VARIABLES] = safe_json_dumps(template_arguments)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: LLMPredictEndEvent) -> None:
        self[OUTPUT_VALUE] = event.output
        self[OUTPUT_VALUE] = event.model_dump_json()

    @_process_event.register
    def _(self, event: LLMStructuredPredictStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = LLM
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: LLMStructuredPredictEndEvent) -> None:
        self[OUTPUT_VALUE] = _dump_json_unset(event.output)
        self[OUTPUT_MIME_TYPE] = JSON

    @_process_event.register
    def _(self, event: LLMCompletionStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = LLM
        # The legacy prompt-list attribute is not masked by older core SDKs.
        if not (self._config.hide_inputs or self._config.hide_input_messages or self._config.hide_input_text):
            self[GEN_AI_PROMPTS] = [event.prompt]
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: LLMCompletionInProgressEvent) -> None:
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(_progress_output(event, self._config)))

    @_process_event.register
    def _(self, event: LLMCompletionEndEvent) -> None:
        self[OUTPUT_VALUE] = event.response.text
        self._extract_token_counts(event.response)
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.response))

    @_process_event.register
    def _(self, event: LLMChatStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = LLM
        self._process_messages(
            GEN_AI_INPUT_MESSAGES,
            *event.messages,
        )
        self[INPUT_VALUE] = safe_json_dumps(event.messages)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: LLMChatInProgressEvent) -> None:
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(_progress_output(event, self._config)))

    @_process_event.register
    def _(self, event: LLMChatEndEvent) -> None:
        if (response := event.response) is None:
            return
        self[OUTPUT_VALUE] = str(response)
        self._extract_token_counts(response)
        self._process_messages(
            GEN_AI_OUTPUT_MESSAGES,
            response.message,
        )
        self[OUTPUT_VALUE] = safe_json_dumps(
            {
                "message": _to_dict(response.message),
                "response": _to_dict(response),
            }
        )

    @_process_event.register
    def _(self, event: QueryStartEvent) -> None:
        self._process_query_type(event.query)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: QueryEndEvent) -> None:
        self._process_response_type(event.response)
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.response))

    @_process_event.register
    def _(self, event: ReRankStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = RERANKER
        if query := event.query:
            self._process_query_type(query)
            if isinstance(query, QueryBundle):
                self[RERANKER_QUERY] = query.query_str
            elif isinstance(query, str):
                self[RERANKER_QUERY] = query
            else:
                assert_never(query)
        self[RERANKER_TOP_K] = event.top_n
        self[RERANKER_MODEL_NAME] = event.model_name
        self._process_nodes(RERANKER_INPUT_DOCUMENTS, *event.nodes)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: ReRankEndEvent) -> None:
        self._process_nodes(RERANKER_OUTPUT_DOCUMENTS, *event.nodes)
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.nodes))

    @_process_event.register
    def _(self, event: RetrievalStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = RETRIEVER
        self._process_query_type(event.str_or_query_bundle)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: RetrievalEndEvent) -> None:
        self._process_nodes(RETRIEVAL_DOCUMENTS, *event.nodes)
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.nodes))

    @_process_event.register
    def _(self, event: SpanDropEvent) -> None:
        # Not needed because `prepare_to_drop_span()` provides the same information.
        ...

    @_process_event.register
    def _(self, event: SynthesizeStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = CHAIN
        self._process_query_type(event.query)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: SynthesizeEndEvent) -> None:
        self._process_response_type(event.response)
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.response))

    @_process_event.register
    def _(self, event: GetResponseStartEvent) -> None:
        if not self._span_kind:
            self._span_kind = CHAIN
        self[INPUT_VALUE] = event.query_str
        self._attributes.pop(INPUT_MIME_TYPE, None)
        self[INPUT_VALUE] = safe_json_dumps(_to_dict(event))

    @_process_event.register
    def _(self, event: GetResponseEndEvent) -> None:
        """
        (2024-06-03) Payload was removed by the following PR.
        https://github.com/run-llama/llama_index/pull/13901/files
        """
        if not hasattr(event, "response"):
            return
        self._process_response_text_type(event.response)
        # Add OUTPUT_VALUE
        self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(event.response))

    def _extract_token_counts(
        self, response: Union[ChatResponse, CompletionResponse]
    ) -> None:
        raw = getattr(response, "raw", None)
        usage = raw.get("usage") if isinstance(raw, Mapping) else getattr(raw, "usage", None)
        for k, v in _get_token_counts(usage):
            self[k] = v
        if (
            (raw := getattr(response, "raw", None))
            and (model_extra := getattr(raw, "model_extra", None))
            and hasattr(model_extra, "get")
            and (x_groq := model_extra.get("x_groq"))
            and hasattr(x_groq, "get")
            and (usage := x_groq.get("usage"))
        ):
            for k, v in _get_token_counts(usage):
                self[k] = v
        # Look for token counts in additional_kwargs of the completion payload
        # This is needed for non-OpenAI models
        if additional_kwargs := getattr(response, "additional_kwargs", None):
            for k, v in _get_token_counts(additional_kwargs):
                self[k] = v

    def _process_nodes(self, prefix: str, *nodes: NodeWithScore) -> None:
        for i, node in enumerate(nodes):
            self[f"{prefix}.{i}.{DOCUMENT_ID}"] = node.node_id
            if content := node.get_content():
                self[f"{prefix}.{i}.{DOCUMENT_CONTENT}"] = content
            if (score := node.get_score()) is not None:
                self[f"{prefix}.{i}.{DOCUMENT_SCORE}"] = score
            if metadata := node.metadata:
                self[f"{prefix}.{i}.{DOCUMENT_METADATA}"] = safe_json_dumps(metadata)

    def _process_messages(
        self,
        prefix: str,
        *messages: ChatMessage,
    ) -> None:
        for i, message in enumerate(messages):
            self[f"{prefix}.{i}.{MESSAGE_ROLE}"] = message.role.value
            if content := message.content:
                if isinstance(content, str):
                    self[f"{prefix}.{i}.{MESSAGE_CONTENT}"] = str(content)
                elif is_iterable_of(content, dict):
                    for j, c in list(enumerate(content)):
                        for key, value in self._get_attributes_from_message_content(
                            c,
                        ):
                            self[f"{prefix}.{i}.{MESSAGE_CONTENTS}.{j}.{key}"] = value
            additional_kwargs = message.additional_kwargs
            if name := additional_kwargs.get("name"):
                self[f"{prefix}.{i}.{MESSAGE_NAME}"] = name
            if tool_calls := additional_kwargs.get("tool_calls"):
                for j, tool_call in enumerate(tool_calls):
                    for k, v in _get_tool_call(tool_call):
                        self[f"{prefix}.{i}.{MESSAGE_TOOL_CALLS}.{j}.{k}"] = v

            # ChatMessage.blocks exists from llama-index-core 0.12.3.
            if block := getattr(message, "blocks", None):
                for index, block in enumerate(block):
                    if block.block_type == "audio":
                        self[
                            f"{prefix}.{i}.{MESSAGE_CONTENTS}.{index}.{MESSAGE_CONTENT_TYPE}"
                        ] = block.block_type
                        self[
                            f"{prefix}.{i}.{MESSAGE_CONTENTS}.{index}.{MESSAGE_CONTENT_AUDIO}"
                        ] = (block.audio or block.path or block.url)

    def _process_query_type(self, query: Optional[QueryType]) -> None:
        if query is None:
            return
        if isinstance(query, str):
            self[INPUT_VALUE] = query
            self._attributes.pop(INPUT_MIME_TYPE, None)
        elif isinstance(query, QueryBundle):
            query_dict = {k: v for k, v in query.to_dict().items() if v is not None}
            query_dict.pop("embedding", None)  # because it takes up too much space

            self[INPUT_VALUE] = query.query_str
            self._attributes.pop(INPUT_MIME_TYPE, None)
            self[INPUT_VALUE] = safe_json_dumps(_to_dict(query_dict))
        else:
            assert_never(query)

    def _process_response_type(self, response: Optional[RESPONSE_TYPE]) -> None:
        if response is None:
            return
        if isinstance(response, (Response, PydanticResponse)):
            self._process_response_text_type(response.response)
            # Add OUTPUT_VALUE
            self[OUTPUT_VALUE] = safe_json_dumps(_to_dict(response.response))
        elif isinstance(response, (StreamingResponse, AsyncStreamingResponse)):
            pass
        else:
            assert_never(response)

    def _process_response_text_type(
        self, response: Optional[RESPONSE_TEXT_TYPE]
    ) -> None:
        if response is None:
            return
        if isinstance(response, str):
            self[OUTPUT_VALUE] = response
        elif isinstance(response, BaseModel):
            self[OUTPUT_VALUE] = _dump_json_unset(response)
            self[OUTPUT_MIME_TYPE] = JSON
        elif isinstance(response, (Generator, AsyncGenerator)):
            pass
        else:
            assert_never(response)

    def _get_attributes_from_message_content(
        self,
        content: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        content = dict(content)
        type_ = content.get("type")
        if type_ == "text":
            if text := content.pop("text"):
                yield f"{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "text"
                yield (f"{MessageContentAttributes.MESSAGE_CONTENT_TEXT}", text)
        elif type_ == "image_url":
            if image := content.pop("image_url"):
                yield f"{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "image"
                yield f"{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}", image.get(
                    "url", ""
                )

    def _get_attributes_from_image(
        self,
        image: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if url := image.get("url"):
            yield f"{ImageAttributes.IMAGE_URL}", url


END_OF_QUEUE = None


@dataclass
class _QueueItem:
    last_touched_at: float
    span: _Span


class _ExportQueue:
    """
    Container for spans that have ended but are waiting for streaming events. The
    list is periodically swept to evict items that are no longer active or have not
    been updated for over 60 seconds.
    """

    def __init__(self) -> None:
        self.lock: RLock = RLock()
        self.spans: Dict[str, _Span] = {}
        self.queue: "SimpleQueue[Optional[_QueueItem]]" = SimpleQueue()
        weakref.finalize(self, self.queue.put, END_OF_QUEUE)
        Thread(target=self._sweep, args=(self.queue,), daemon=True).start()

    def put(self, span: _Span) -> None:
        with self.lock:
            self.spans[span.id_] = span
        self.queue.put(_QueueItem(time(), span))

    def find(self, id_: str) -> Optional[_Span]:
        with self.lock:
            return self.spans.get(id_)

    def _del(self, item: _QueueItem) -> None:
        with self.lock:
            self.spans.pop(item.span.id_, None)

    def _sweep(self, q: "SimpleQueue[Optional[_QueueItem]]") -> None:
        while True:
            t = time()
            while not q.empty():
                if (item := q.get()) is END_OF_QUEUE:
                    return
                if t == item.last_touched_at:
                    # we have gone through the whole list
                    q.put(item)
                    break
                span = item.span
                if not span.active:
                    self._del(item)
                    continue
                if t - span._last_updated_at > 60:
                    span.cancel("stream idle timeout")
                    span.end()
                    span.notify_parent(_StreamingStatus.FINISHED)
                    self._del(item)
                    continue
                item.last_touched_at = t
                q.put(item)
            item = span = None  # do not keep the last span while waiting
            sleep(0.1)


class _SpanHandler(BaseSpanHandler[_Span], extra="allow"):
    _otel_tracer: Tracer = PrivateAttr()
    _config: TraceConfig = PrivateAttr()
    _export_queue: _ExportQueue = PrivateAttr()
    # The id of a folded inner call to its outer span. An entry lives as long as that span: the
    # events of a stream carry the inner id and come after both calls have returned.
    _aliased_spans: "weakref.WeakValueDictionary[str, _Span]" = PrivateAttr()

    def __init__(self, tracer: Tracer, config: Optional[TraceConfig] = None) -> None:
        super().__init__()
        self._config = config if config is not None else TraceConfig()
        self._otel_tracer = tracer
        self._export_queue = _ExportQueue()
        self._aliased_spans = weakref.WeakValueDictionary()

    def resolve_span_id(self, span_id: Optional[str]) -> Optional[str]:
        if not span_id:
            return span_id
        with self.lock:
            outer = self._aliased_spans.get(span_id)
        return span_id if outer is None else outer.id_

    def new_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Optional[Any] = None,
        parent_span_id: Optional[str] = None,
        tags: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Optional[_Span]:
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return None
        resolved_parent_id = self.resolve_span_id(parent_span_id)
        with self.lock:
            parent = self.open_spans.get(resolved_parent_id) if resolved_parent_id else None
        if parent is None and resolved_parent_id:
            # A lazy stream can create model spans after its call has returned.
            parent = self._export_queue.find(resolved_parent_id)
        if parent is None:
            parent = _response_span.get()
            if parent is not None:
                resolved_parent_id = parent.id_
        span_name = id_.partition("-")[0]
        if (
            parent is not None
            and instance is not None
            and isinstance(instance, (BaseLLM, MultiModalLLM))
            and parent._instance is instance
            and parent._span_name == span_name
        ):
            # Subclass LLM methods (e.g. OpenAILike.complete -> super().complete)
            # can trigger @dispatcher.span twice for the same call; fold the inner
            # frame into the outer span instead of emitting a duplicate LLM span.
            with self.lock:
                self._aliased_spans[id_] = parent
            return None
        otel_span = self._otel_tracer.start_span(
            name=span_name,
            start_time=time_ns(),
            attributes=dict(get_attributes_from_context()),
            context=(parent.context if parent else None),
        )
        span = _Span(
            otel_span=otel_span,
            config=self._config,
            span_kind=_init_span_kind(instance),
            parent=parent,
            instance=instance,
            span_name=span_name,
            id_=id_,
            parent_id=resolved_parent_id,
        )
        span.process_instance(instance)
        span.process_input(instance, bound_args)
        if (capture := _workflow_run_capture.get()) is not None:
            workflow, prefixes, captured = capture
            if not captured and instance is workflow and id_.startswith(prefixes):
                span._workflow_run = True
                captured.append(span)
        return span

    def prepare_to_exit_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Optional[Any] = None,
        result: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return None
        with self.lock:
            if id_ in self._aliased_spans:
                return None
            span = self.open_spans.get(id_)
        if span and span._workflow_run:
            return self._exit_workflow_run(span, instance, result)
        if span:
            if isinstance(result, (StreamingResponse, AsyncStreamingResponse)):
                span.process_output(instance, result)
                if result.response_gen is not None and result.response_txt is None:
                    span._waiting_for_streaming = span._response_streaming = True
                    stream = result.response_gen
                    if isinstance(stream, _ResponseStream):
                        stream._self_spans.append(span)
                    else:
                        proxy = (
                            _AsyncResponseStream
                            if isinstance(result, AsyncStreamingResponse)
                            else _ResponseStream
                        )
                        result.response_gen = proxy(
                            stream, [span], self._finish_response_children
                        )
                    self._export_queue.put(span)
                    return span
            if isinstance(instance, (BaseLLM, MultiModalLLM)) and (
                isinstance(result, Generator)
                and result.gi_frame is not None
                or isinstance(result, AsyncGenerator)
                and result.ag_frame is not None
            ):
                span._waiting_for_streaming = True
                self._export_queue.put(span)
                if (capture := _stream_capture.get()) is not None:
                    capture.append(span)
                return span
            span.process_output(instance, result)
            span.end()
        else:
            logger.warning(f"Open span is missing for {id_=}")
        return span

    def _finish_response_children(self, span: _Span, error: Optional[BaseException]) -> None:
        # Closing a synthesis generator need not close the LLM generators held
        # inside its frame. Finish only this response's still-pending descendants,
        # including models created lazily after the response was returned.
        with self._export_queue.lock:
            pending = list(self._export_queue.spans.values())
        for child in pending:
            if not child.active:
                continue
            parent = child._parent
            while parent is not None:
                if parent is span:
                    child.finish(error)
                    break
                parent = parent._parent

    def prepare_to_drop_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Optional[Any] = None,
        err: Optional[BaseException] = None,
        **kwargs: Any,
    ) -> Any:
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return None
        with self.lock:
            if id_ in self._aliased_spans:
                return None
            span = self.open_spans.get(id_)
        if span is None:
            span = self._export_queue.find(id_)
        if span:
            if err and isinstance(err, _workflow_done_exceptions):
                span.end()
                return span
            span.finish(err)
            span.notify_parent(_StreamingStatus.FINISHED, err)
        else:
            logger.warning(f"Open span is missing for {id_=}")
        return span

    def _exit_workflow_run(self, span: _Span, instance: Any, result: Any) -> Optional[_Span]:
        """End a run span of Workflows < 2.16 with the run's real outcome.

        Those releases exit the run span with ``result=None`` when the run
        fails, times out or is cancelled, and never drop it. The handler
        returned by ``run()`` still holds the outcome, so read it from there.
        """
        handler = span._run_handler
        if handler is None and _run_outcome_source(result) is not None:
            # Workflows 2.14.0 and 2.14.1 return a handler that is not a
            # Future, so the span exits before the run starts. Keep it open
            # until the run finishes so steps nest under it.
            handler = span._run_handler = result
        source = _run_outcome_source(handler)
        if source is not None and not source.done():
            source.add_done_callback(partial(self._finish_workflow_run, span))
            return None
        exception = _run_outcome_exception(source)
        if exception is None:
            span.process_output(instance, result)
        span.finish(exception)
        return span

    def _finish_workflow_run(self, span: _Span, source: "asyncio.Future[Any]") -> None:
        with self.lock:
            self.open_spans.pop(span.id_, None)
        exception = _run_outcome_exception(source)
        if exception is None:
            span.process_output(None, source.result())
        span.finish(exception)


def _run_outcome_source(handler: Any) -> "Optional[asyncio.Future[Any]]":
    """Return the Future that completes with the workflow run's outcome."""
    for source in (getattr(handler, "_result_task", None), handler):
        if isinstance(source, asyncio.Future):
            return source
    return None


def _run_outcome_exception(source: "Optional[asyncio.Future[Any]]") -> Optional[BaseException]:
    if source is None or not source.done():
        return None
    if source.cancelled():
        return asyncio.CancelledError()
    return source.exception()


# (workflow instance, span id prefixes, captured spans) for the run() call in
# progress, so new_span can tag the run span that call creates.
_RunCapture = Tuple[Any, Tuple[str, ...], List[_Span]]
_workflow_run_capture: "ContextVar[Optional[_RunCapture]]" = ContextVar(
    "traceai_llamaindex_workflow_run_capture", default=None
)


def _wrap_workflow_run(wrapped: Any, instance: Any, args: Any, kwargs: Any) -> Any:
    if instance is None:
        return wrapped(*args, **kwargs)
    captured: List[_Span] = []
    # Standalone Workflows names the span after the subclass ("MyFlow.run-");
    # the class embedded in core before 0.12.43 uses the function's qualname
    # ("Workflow.run-").
    prefixes = (
        f"{type(instance).__name__}.{wrapped.__name__}-",
        f"{wrapped.__qualname__}-",
    )
    token = _workflow_run_capture.set((instance, prefixes, captured))
    try:
        handler = wrapped(*args, **kwargs)
    finally:
        _workflow_run_capture.reset(token)
    if captured and captured[0]._active:
        # The span exits from a done callback, which the event loop runs
        # after this returns, so the handler is attached in time.
        captured[0]._run_handler = handler
    return handler


def _workflows_version() -> Optional[Tuple[int, int]]:
    try:
        match = re.match(r"(\d+)\.(\d+)", version("llama-index-workflows"))
    except PackageNotFoundError:
        return None
    return (int(match.group(1)), int(match.group(2))) if match else None


def _legacy_workflow_classes() -> List[type]:
    """Workflow classes whose run span ignores the run's outcome.

    Workflows 2.16 manages the run span itself and drops it on failure, so
    only older standalone releases and the old core-embedded class need help.
    """
    classes: List[type] = []
    workflows_version = _workflows_version()
    if workflows_version is not None and workflows_version < (2, 16):
        try:
            from workflows.workflow import Workflow
        except ImportError:
            pass
        else:
            classes.append(Workflow)
    try:
        from llama_index.core.workflow.workflow import Workflow as CoreWorkflow
    except ImportError:
        pass
    else:
        if CoreWorkflow not in classes and not CoreWorkflow.__module__.startswith("workflows."):
            classes.append(CoreWorkflow)
    return classes


def _is_run_wrapper(attr: Any) -> bool:
    return isinstance(attr, FunctionWrapper) and attr._self_wrapper is _wrap_workflow_run


def instrument_workflow_runs() -> List[Tuple[type, str]]:
    patched = []
    for cls in _legacy_workflow_classes():
        for name in ("run", "run_from"):
            attr = cls.__dict__.get(name)
            if attr is None or _is_run_wrapper(attr):
                continue
            setattr(cls, name, FunctionWrapper(attr, _wrap_workflow_run))
            patched.append((cls, name))
    return patched


def uninstrument_workflow_runs(patched: Iterable[Tuple[type, str]]) -> None:
    for cls, name in patched:
        attr = cls.__dict__.get(name)
        if _is_run_wrapper(attr):
            setattr(cls, name, attr.__wrapped__)


class EventHandler(BaseEventHandler, extra="allow"):
    _span_handler: _SpanHandler = PrivateAttr()

    def __init__(self, tracer: Tracer, config: Optional[TraceConfig] = None) -> None:
        super().__init__()
        self._span_handler = _SpanHandler(tracer=tracer, config=config)

    def handle(self, event: BaseEvent, **kwargs: Any) -> Any:
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return None
        if not event.span_id:
            return event
        resolved_id = self._span_handler.resolve_span_id(event.span_id)
        span = self._span_handler.open_spans.get(resolved_id) if resolved_id else None
        if span is None and resolved_id:
            span = self._span_handler._export_queue.find(resolved_id)
        if span is None:
            logger.warning(f"Open span is missing for {event.span_id=}, {event.id_=}")
        else:
            try:
                span.process_event(event)
            except Exception:
                logger.exception(
                    f"Error processing event of type {event.__class__.__qualname__}"
                )
        return event


def _progress_output(event: Any, config: TraceConfig) -> Any:
    """What an in-progress LLM event records as output. The event carries the request next to the
    streamed response, so while an input hide setting is on only the response is recorded."""
    if _hides_embedding_text(config) or getattr(config, "hide_input_images", False):
        return getattr(event, "response", None)
    return event


def _hides_embedding_text(config: TraceConfig) -> bool:
    return any(
        getattr(config, name, False)
        for name in ("hide_inputs", "hide_input_messages", "hide_input_text")
    )


def _get_tool_call(tool_call: object) -> Iterator[Tuple[str, Any]]:
    if isinstance(tool_call, dict):
        if tool_call_id := tool_call.get("id"):
            yield TOOL_CALL_ID, tool_call_id
        if name := tool_call.get("name"):
            yield TOOL_CALL_FUNCTION_NAME, name
        if arguments := tool_call.get("input"):
            if isinstance(arguments, str):
                yield TOOL_CALL_FUNCTION_ARGUMENTS_JSON, arguments
            elif isinstance(arguments, dict):
                yield TOOL_CALL_FUNCTION_ARGUMENTS_JSON, safe_json_dumps(arguments)
    elif function := getattr(tool_call, "function", None):
        if tool_call_id := getattr(tool_call, "id", None):
            yield TOOL_CALL_ID, tool_call_id
        if name := getattr(function, "name", None):
            yield TOOL_CALL_FUNCTION_NAME, name
        if arguments := getattr(function, "arguments", None):
            yield TOOL_CALL_FUNCTION_ARGUMENTS_JSON, arguments


def _get_token_counts(usage: Any) -> Iterator[Tuple[str, Any]]:
    return token_counts(usage)


@singledispatch
def _init_span_kind(_: Any) -> Optional[str]:
    return None


def _agent_span_kind(_: Any) -> str:
    return AGENT


for _agent_type in _agent_types:
    _init_span_kind.register(_agent_type, _agent_span_kind)


@_init_span_kind.register
def _(_: BaseLLM) -> str:
    return LLM


@_init_span_kind.register
def _(_: BaseRetriever) -> str:
    return RETRIEVER


@_init_span_kind.register
def _(_: BaseEmbedding) -> str:
    return EMBEDDING


@_init_span_kind.register
def _(_: BaseTool) -> str:
    return TOOL


class _Encoder(json.JSONEncoder):
    def __init__(self, **kwargs: Any) -> None:
        kwargs.pop("default", None)
        super().__init__()

    def default(self, obj: Any) -> Any:
        try:
            return _to_dict(obj)
        except TypeError:
            return str(obj)


def _encoder(obj: Any) -> Any:
    if repr_str := _show_repr_str(obj):
        return repr_str
    if isinstance(obj, QueryBundle):
        d = obj.to_dict()
        if obj.embedding:
            d["embedding"] = f"<{len(obj.embedding)}-dimensional vector>"
        return d
    if dataclasses.is_dataclass(obj):
        return _asdict(obj)
    try:
        return pydantic_encoder(obj)
    except BaseException:
        return repr(obj)


def _show_repr_str(obj: Any) -> Optional[str]:
    if isinstance(obj, (Generator, AsyncGenerator)):
        return f"<{obj.__class__.__qualname__} object>"
    if callable(obj):
        try:
            return f"<{obj.__qualname__}{str(inspect.signature(obj))}>"
        except BaseException:
            return f"<{obj.__class__.__qualname__} object>"
    if isinstance(obj, BaseNode):
        return f"<{obj.__class__.__qualname__}(id_={obj.id_})>"
    if isinstance(obj, NodeWithScore):
        return (
            f"<{obj.__class__.__qualname__}(node={obj.node.__class__.__qualname__}"
            f"(id_={obj.node.id_}), score={obj.score})>"
        )
    return None


def _asdict(obj: Any) -> Any:
    """
    This is a copy of Python's `_asdict_inner` function (linked below) but modified primarily to
    not throw exceptions for objects that cannot be deep-copied, e.g. Generators.
    https://github.com/python/cpython/blob/b134f47574c36e842253266ecf0d144fb6f3b546/Lib/dataclasses.py#L1332
    """  # noqa: E501
    if dataclasses.is_dataclass(obj):
        result = []
        for f in dataclasses.fields(obj):
            value = _asdict(getattr(obj, f.name))
            result.append((f.name, value))
        return dict(result)
    elif isinstance(obj, tuple) and hasattr(obj, "_fields"):
        return type(obj)(*[_asdict(v) for v in obj])
    elif isinstance(obj, (list, tuple)):
        return type(obj)(_asdict(v) for v in obj)
    elif isinstance(obj, dict):
        return type(obj)((_asdict(k), _asdict(v)) for k, v in obj.items())
    else:
        if repr_str := _show_repr_str(obj):
            return repr_str
        try:
            return copy.deepcopy(obj)
        except BaseException:
            return repr(obj)


def _ensure_result_model_is_serializable(result: BaseModel) -> None:
    """
    Some LlamaIndex result types have a `raw` attribute containing the original
    result object, e.g., from the OpenAI Python SDK. OpenAI's Pydantic models
    are configured to defer instantiating model serializers, which can cause
    serialization of the LlamaIndex result object to fail. This method forces
    the OpenAI model to instantiate its serializer to avoid this issue.

    For reference, see:
    - https://github.com/openai/openai-python/issues/1306
    - https://github.com/pydantic/pydantic/issues/7713
    """
    if isinstance(raw := getattr(result, "raw", None), PydanticBaseModel):
        raw.model_rebuild()


T = TypeVar("T", bound=type)


def is_iterable_of(lst: Iterable[object], tp: T) -> bool:
    return isinstance(lst, Iterable) and all(isinstance(x, tp) for x in lst)


def is_base64_url(url: str) -> bool:
    return url.startswith("data:image/") and "base64" in url


def _dump_json_unset(model: Any) -> str:
    """Serialize a Pydantic model without triggering v2 ``.json()`` deprecation warnings."""
    if hasattr(model, "model_dump_json"):
        return model.model_dump_json(exclude_unset=True)
    return model.json(exclude_unset=True)


def _to_dict(obj: Any) -> Any:
    """
    Convert any class instance to a dictionary.
    """
    if isinstance(obj, (StreamingResponse, AsyncStreamingResponse)):
        # dataclasses.asdict deep-copies the live generator; str drains it.
        # Keep only already available data until the consumer reads tokens.
        return {
            "response_txt": obj.response_txt,
            "metadata": _to_dict(obj.metadata),
            "source_nodes": [_show_repr_str(node) for node in obj.source_nodes],
        }
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    elif isinstance(obj, BaseModel):
        try:
            return obj.model_dump() if hasattr(obj, "model_dump") else obj.dict()
        except Exception:
            return str(obj)
    elif hasattr(obj, "__dict__"):
        return {
            key: _to_dict(value)
            for key, value in vars(obj).items()
            if not key.startswith("_")
        }
    elif isinstance(obj, (list, tuple, set)):
        return [_to_dict(item) for item in obj]
    elif isinstance(obj, dict):
        return {key: _to_dict(value) for key, value in obj.items()}
    else:
        return obj


DOCUMENT_CONTENT = DocumentAttributes.DOCUMENT_CONTENT
DOCUMENT_ID = DocumentAttributes.DOCUMENT_ID
DOCUMENT_METADATA = DocumentAttributes.DOCUMENT_METADATA
DOCUMENT_SCORE = DocumentAttributes.DOCUMENT_SCORE
EMBEDDING_EMBEDDINGS = SpanAttributes.EMBEDDING_EMBEDDINGS
EMBEDDING_MODEL_NAME = SpanAttributes.EMBEDDING_MODEL_NAME
EMBEDDING_TEXT = EmbeddingAttributes.EMBEDDING_TEXT
EMBEDDING_VECTOR = EmbeddingAttributes.EMBEDDING_VECTOR
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
INPUT_VALUE = SpanAttributes.INPUT_VALUE
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_PROMPTS = SpanAttributes.GEN_AI_PROMPTS
GEN_AI_PROMPT_TEMPLATE_NAME = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_NAME
GEN_AI_PROMPT_TEMPLATE_VARIABLES = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VARIABLES
GEN_AI_USAGE_OUTPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_TOTAL_TOKENS = SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS
MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_CONTENTS = MessageAttributes.MESSAGE_CONTENTS
MESSAGE_CONTENT_TYPE = MessageContentAttributes.MESSAGE_CONTENT_TYPE
MESSAGE_CONTENT_TEXT = MessageContentAttributes.MESSAGE_CONTENT_TEXT
MESSAGE_CONTENT_IMAGE = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
MESSAGE_CONTENT_AUDIO = MessageContentAttributes.MESSAGE_CONTENT_AUDIO
IMAGE_URL = ImageAttributes.IMAGE_URL
MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON = (
    MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON
)
MESSAGE_FUNCTION_CALL_NAME = MessageAttributes.MESSAGE_FUNCTION_CALL_NAME
MESSAGE_NAME = MessageAttributes.MESSAGE_NAME
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
MESSAGE_TOOL_CALLS = MessageAttributes.MESSAGE_TOOL_CALLS
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
RERANKER_INPUT_DOCUMENTS = RerankerAttributes.RERANKER_INPUT_DOCUMENTS
RERANKER_MODEL_NAME = RerankerAttributes.RERANKER_MODEL_NAME
RERANKER_OUTPUT_DOCUMENTS = RerankerAttributes.RERANKER_OUTPUT_DOCUMENTS
RERANKER_QUERY = RerankerAttributes.RERANKER_QUERY
RERANKER_TOP_K = RerankerAttributes.RERANKER_TOP_K
RETRIEVAL_DOCUMENTS = SpanAttributes.RETRIEVAL_DOCUMENTS
TOOL_CALL_ID = ToolCallAttributes.TOOL_CALL_ID
TOOL_CALL_FUNCTION_ARGUMENTS_JSON = ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON
TOOL_CALL_FUNCTION_NAME = ToolCallAttributes.TOOL_CALL_FUNCTION_NAME
GEN_AI_TOOL_DESCRIPTION = SpanAttributes.GEN_AI_TOOL_DESCRIPTION
GEN_AI_TOOL_NAME = SpanAttributes.GEN_AI_TOOL_NAME
TOOL_PARAMETERS = SpanAttributes.TOOL_PARAMETERS

JSON = FiMimeTypeValues.JSON.value

AGENT = FiSpanKindValues.AGENT.value
CHAIN = FiSpanKindValues.CHAIN.value
EMBEDDING = FiSpanKindValues.EMBEDDING.value
LLM = FiSpanKindValues.LLM.value
RERANKER = FiSpanKindValues.RERANKER.value
RETRIEVER = FiSpanKindValues.RETRIEVER.value
TOOL = FiSpanKindValues.TOOL.value
