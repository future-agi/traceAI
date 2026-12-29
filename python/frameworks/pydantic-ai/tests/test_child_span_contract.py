"""Regression tests for TH-16785: child LLM and tool span kinds and I/O."""

import asyncio
from contextlib import asynccontextmanager
import inspect
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from traceai_pydantic_ai import PydanticAIInstrumentor, wrap_tool_function


PRIVACY_ENV_VARS = (
    "HIDE_INPUTS",
    "HIDE_OUTPUTS",
    "HIDE_INPUT_MESSAGES",
    "HIDE_OUTPUT_MESSAGES",
    "HIDE_INPUT_TEXT",
    "HIDE_OUTPUT_TEXT",
    "HIDE_INPUT_IMAGES",
    "HIDE_ERROR_DETAILS",
    "HIDE_LLM_INVOCATION_PARAMETERS",
    "HIDE_EMBEDDING_VECTORS",
    "PII_REDACTION",
    "BASE64_IMAGE_MAX_LENGTH",
)


@pytest.fixture
def clear_privacy_env(monkeypatch):
    for env_name in PRIVACY_ENV_VARS:
        monkeypatch.delenv("FI_" + env_name, raising=False)


@pytest.fixture(params=["modern", "legacy"])
def fake_sdk(request, monkeypatch, clear_privacy_env):
    modern = request.param == "modern"

    class ModelRetry(Exception):
        pass

    class Model:
        model_name = "local-test-model"
        system = "test"

        async def request(self, messages, model_settings, model_request_parameters):
            raise NotImplementedError

    class LocalModel(Model):
        def __init__(self, responses=None, stream_response=None, failure=None):
            self.responses = list(responses or [])
            self.stream_response = stream_response
            self.failure = failure
            self.calls = []

        async def request(self, messages, model_settings, model_request_parameters):
            self.calls.append(messages)
            if self.failure is not None:
                raise self.failure
            if self.responses:
                return self.responses.pop(0)
            return SimpleNamespace(
                kind="response",
                parts=[SimpleNamespace(part_kind="text", content="default reply")],
                usage=SimpleNamespace(input_tokens=4, output_tokens=2, total_tokens=6),
            )

        @asynccontextmanager
        async def request_stream(self, messages, model_settings, model_request_parameters):
            self.calls.append(messages)
            if self.failure is not None:
                raise self.failure
            stream = self.stream_response
            if stream is None:
                stream = SimpleNamespace(
                    get=lambda: SimpleNamespace(
                        kind="response",
                        parts=[SimpleNamespace(part_kind="text", content="stream reply")],
                    ),
                    usage=lambda: SimpleNamespace(
                        input_tokens=5, output_tokens=3, total_tokens=8
                    ),
                )
            yield stream

    class FunctionToolset:
        async def call_tool(self, name, tool_args, ctx, tool):
            result = tool.function(**tool_args)
            return await result if inspect.isawaitable(result) else result

    class Tool:
        def __init__(self, function, name="local_tool", description="Tool description."):
            self.function = function
            self.name = name
            self.description = description
            self.current_retry = 0

        async def run(self, message, run_context):
            try:
                result = self.function(**message.args)
                if inspect.isawaitable(result):
                    result = await result
                return SimpleNamespace(part_kind="tool-return", content=result)
            except ModelRetry as exc:
                self.current_retry += 1
                return SimpleNamespace(part_kind="retry-prompt", content=str(exc))

    class Agent:
        def __init__(self, model):
            self.model = model

        async def run(self, user_prompt):
            return SimpleNamespace(output="done", new_messages=lambda: [])

        def run_sync(self, user_prompt):
            return asyncio.run(self.run(user_prompt))

    package = ModuleType("pydantic_ai")
    package.__path__ = []
    package.Agent = Agent
    models = ModuleType("pydantic_ai.models")
    models.Model = Model
    usage = ModuleType("pydantic_ai.usage")
    usage.RequestUsage = SimpleNamespace
    package.models, package.usage = models, usage
    toolsets = ModuleType("pydantic_ai.toolsets")
    toolsets.__path__ = []
    function = ModuleType("pydantic_ai.toolsets.function")
    function.FunctionToolset = FunctionToolset
    tools = ModuleType("pydantic_ai.tools")
    tools.Tool = Tool
    for module_name, module in {
        "pydantic_ai": package,
        "pydantic_ai.models": models,
        "pydantic_ai.usage": usage,
        "pydantic_ai.toolsets": toolsets,
        "pydantic_ai.toolsets.function": function if modern else None,
        "pydantic_ai.tools": tools,
    }.items():
        monkeypatch.setitem(sys.modules, module_name, module)

    monkeypatch.setattr(PydanticAIInstrumentor, "_instance", None)
    monkeypatch.setattr(PydanticAIInstrumentor, "_is_instrumented", False)
    monkeypatch.setattr(PydanticAIInstrumentor, "_is_instrumented_by_opentelemetry", False)
    instrumentor = PydanticAIInstrumentor()
    monkeypatch.setattr(instrumentor, "instrumentation_dependencies", lambda: [])
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    def enable(config=None):
        instrumentor.instrument(tracer_provider=provider, config=config)

    async def invoke_tool(tool, tool_args, tool_call_id="call_1", retry=0):
        ctx = SimpleNamespace(retry=retry, tool_call_id=tool_call_id)
        if modern:
            return await FunctionToolset().call_tool(
                name=tool.name, tool_args=tool_args, ctx=ctx, tool=tool
            )
        message = SimpleNamespace(args=tool_args, tool_call_id=tool_call_id)
        return await tool.run(message, ctx)

    try:
        yield SimpleNamespace(
            modern=modern,
            LocalModel=LocalModel,
            Tool=Tool,
            ModelRetry=ModelRetry,
            instrumentor=instrumentor,
            exporter=exporter,
            enable=enable,
            invoke_tool=invoke_tool,
        )
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def spans_by_prefix(exporter, prefix):
    return [span for span in exporter.get_finished_spans() if span.name.startswith(prefix)]


def test_model_request_sets_llm_kind_and_structured_messages(fake_sdk):
    model_request = SimpleNamespace(
        kind="request",
        instructions="Be concise.",
        parts=[
            SimpleNamespace(part_kind="user-prompt", content="Look up ACC-77"),
        ],
    )
    model_response = SimpleNamespace(
        kind="response",
        parts=[
            SimpleNamespace(
                part_kind="tool-call",
                tool_name="fetch_account",
                args={"account_id": "ACC-77"},
                tool_call_id="call_42",
            )
        ],
        usage=SimpleNamespace(input_tokens=10, output_tokens=5, total_tokens=15),
    )
    model = fake_sdk.LocalModel(responses=[model_response])
    fake_sdk.enable()

    returned = asyncio.run(model.request([model_request], None, None))
    assert returned is model_response

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    attributes = span.attributes
    assert attributes["pydantic_ai.span_kind"] == "model_request"
    assert attributes["gen_ai.span.kind"] == "LLM"
    assert attributes["input.mime_type"] == "application/json"
    assert attributes["output.mime_type"] == "application/json"
    assert json.loads(attributes["input.value"]) == [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Look up ACC-77"},
    ]
    assert attributes["gen_ai.input.messages.0.message.role"] == "system"
    assert attributes["gen_ai.input.messages.0.message.content"] == "Be concise."
    assert attributes["gen_ai.input.messages.1.message.role"] == "user"
    assert attributes["gen_ai.input.messages.1.message.content"] == "Look up ACC-77"
    assert attributes["gen_ai.output.messages.0.message.role"] == "assistant"
    assert (
        attributes["gen_ai.output.messages.0.message.tool_calls.0.tool_call.id"]
        == "call_42"
    )
    assert (
        attributes["gen_ai.output.messages.0.message.tool_calls.0.tool_call.function.name"]
        == "fetch_account"
    )
    assert (
        json.loads(
            attributes[
                "gen_ai.output.messages.0.message.tool_calls.0.tool_call.function.arguments"
            ]
        )
        == {"account_id": "ACC-77"}
    )
    parsed_output = json.loads(attributes["output.value"])
    assert parsed_output["role"] == "assistant"
    assert parsed_output["tool_calls"][0]["function"]["name"] == "fetch_account"


def test_model_request_handles_legacy_tuple_and_history_messages(fake_sdk):
    history = [
        SimpleNamespace(
            kind="request",
            parts=[
                SimpleNamespace(part_kind="system-prompt", content="System rules"),
                SimpleNamespace(
                    part_kind="user-prompt",
                    content=[
                        "Check image",
                        SimpleNamespace(data=b"\x89PNG\r\n", media_type="image/png"),
                    ],
                ),
            ],
        ),
        SimpleNamespace(
            kind="response",
            parts=[
                SimpleNamespace(
                    part_kind="tool-call",
                    tool_name="fetch_account",
                    args_as_json_str=lambda: '{"account_id": "ACC-77"}',
                    tool_call_id="call_1",
                )
            ],
        ),
        SimpleNamespace(
            kind="request",
            parts=[
                SimpleNamespace(
                    part_kind="tool-return",
                    tool_name="fetch_account",
                    tool_call_id="call_1",
                    content={"status": "active"},
                )
            ],
        ),
    ]
    legacy_response = (
        SimpleNamespace(
            kind="response",
            parts=[SimpleNamespace(part_kind="text", content="Account is active.")],
        ),
        SimpleNamespace(request_tokens=20, response_tokens=4, total_tokens=24),
    )
    model = fake_sdk.LocalModel(responses=[legacy_response])
    fake_sdk.enable()

    returned = asyncio.run(model.request(messages=history, model_settings=None, model_request_parameters=None))
    assert returned is legacy_response

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    attributes = span.attributes
    assert attributes["gen_ai.span.kind"] == "LLM"
    assert attributes["input.mime_type"] == "application/json"
    assert isinstance(json.loads(attributes["input.value"]), list)
    assert attributes["gen_ai.input.messages.0.message.role"] == "system"
    assert attributes["gen_ai.input.messages.1.message.role"] == "user"
    assert "<image/png>" in attributes["gen_ai.input.messages.1.message.content"]
    assert "\\x89PNG" not in attributes["gen_ai.input.messages.1.message.content"]
    assert attributes["gen_ai.input.messages.2.message.role"] == "assistant"
    assert (
        attributes["gen_ai.input.messages.2.message.tool_calls.0.tool_call.function.name"]
        == "fetch_account"
    )
    assert attributes["gen_ai.input.messages.3.message.role"] == "tool"
    assert attributes["gen_ai.input.messages.3.message.name"] == "fetch_account"
    assert attributes["gen_ai.input.messages.3.message.tool_call_id"] == "call_1"
    assert attributes["gen_ai.output.messages.0.message.role"] == "assistant"
    assert attributes["gen_ai.output.messages.0.message.content"] == "Account is active."
    assert attributes["output.value"] == "Account is active."
    assert attributes["output.mime_type"] == "text/plain"


def test_model_request_stream_records_output_when_populated_and_omits_when_empty(fake_sdk):
    fake_sdk.enable()
    populated_model = fake_sdk.LocalModel()
    prompt_message = SimpleNamespace(
        kind="request",
        parts=[SimpleNamespace(part_kind="user-prompt", content="Stream question")],
    )

    async def consume_populated():
        async with populated_model.request_stream([prompt_message], None, None):
            pass

    asyncio.run(consume_populated())
    (populated_span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    assert populated_span.attributes["gen_ai.span.kind"] == "LLM"
    assert populated_span.attributes["input.value"]
    assert populated_span.attributes["output.value"] == "stream reply"
    assert populated_span.attributes["output.mime_type"] == "text/plain"
    assert (
        populated_span.attributes["gen_ai.output.messages.0.message.content"]
        == "stream reply"
    )

    fake_sdk.exporter.clear()
    empty_stream = SimpleNamespace(
        get=lambda: SimpleNamespace(kind="response", parts=[]),
        usage=lambda: SimpleNamespace(input_tokens=1, output_tokens=0, total_tokens=1),
    )
    abandoned_model = fake_sdk.LocalModel(stream_response=empty_stream)

    async def consume_empty():
        async with abandoned_model.request_stream([prompt_message], None, None):
            pass

    asyncio.run(consume_empty())
    (empty_span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    assert empty_span.attributes["gen_ai.span.kind"] == "LLM"
    assert "input.value" in empty_span.attributes
    assert "output.value" not in empty_span.attributes
    assert "output.mime_type" not in empty_span.attributes


def test_model_request_handles_none_and_unreadable_payloads(fake_sdk):
    class BrokenObject:
        @property
        def kind(self):
            raise RuntimeError("unreadable kind")

        @property
        def parts(self):
            raise RuntimeError("unreadable parts")

        def __str__(self):
            raise RuntimeError("unprintable")

    broken_response = BrokenObject()
    model = fake_sdk.LocalModel(responses=[broken_response, broken_response])
    fake_sdk.enable()

    assert asyncio.run(model.request(None, None, None)) is broken_response
    assert asyncio.run(model.request([BrokenObject()], None, None)) is broken_response

    none_span, broken_span = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    assert none_span.attributes["gen_ai.span.kind"] == "LLM"
    assert "input.value" not in none_span.attributes
    assert "output.value" not in none_span.attributes
    assert broken_span.attributes["gen_ai.span.kind"] == "LLM"
    assert broken_span.status.status_code is StatusCode.OK


def test_failed_model_request_sets_llm_kind_and_input_without_inventing_output(fake_sdk):
    error = RuntimeError("provider unavailable")
    model = fake_sdk.LocalModel(failure=error)
    fake_sdk.enable()

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(model.request(["hello"], None, None))

    assert caught.value is error
    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["gen_ai.span.kind"] == "LLM"
    assert span.attributes["input.value"] == '["hello"]'
    assert span.attributes["input.mime_type"] == "application/json"
    assert "output.value" not in span.attributes
    assert "output.mime_type" not in span.attributes


def test_model_request_long_instructions_preserves_newest_turn_and_valid_json(fake_sdk):
    long_instructions = "SYSTEM_INSTRUCTION " * 150
    assert len(long_instructions) > 2500
    user_prompt = "What is the status of ACC-99?"
    large_tool_return = {"details": "D" * 2600, "status": "verified"}
    long_answer = "ANSWER_START " + ("A" * 2600) + " ANSWER_END"

    history = [
        SimpleNamespace(
            kind="request",
            instructions=long_instructions,
            parts=[SimpleNamespace(part_kind="user-prompt", content=user_prompt)],
        ),
        SimpleNamespace(
            kind="response",
            parts=[
                SimpleNamespace(
                    part_kind="tool-call",
                    tool_name="fetch_account",
                    args_as_json_str=lambda: '{"account_id": "ACC-99"}',
                    tool_call_id="call_99",
                )
            ],
        ),
        SimpleNamespace(
            kind="request",
            instructions=long_instructions,
            parts=[
                SimpleNamespace(
                    part_kind="tool-return",
                    tool_name="fetch_account",
                    tool_call_id="call_99",
                    content=large_tool_return,
                )
            ],
        ),
    ]
    model_response = SimpleNamespace(
        kind="response",
        parts=[SimpleNamespace(part_kind="text", content=long_answer)],
        usage=SimpleNamespace(input_tokens=400, output_tokens=300, total_tokens=700),
    )
    model = fake_sdk.LocalModel(responses=[model_response])
    fake_sdk.enable()

    assert asyncio.run(model.request(history, None, None)) is model_response

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    attributes = span.attributes
    assert attributes["input.mime_type"] == "application/json"
    parsed_input = json.loads(attributes["input.value"])
    assert len(parsed_input) == 4
    assert parsed_input[0] == {"role": "system", "content": long_instructions}
    assert parsed_input[1] == {"role": "user", "content": user_prompt}
    assert parsed_input[3]["role"] == "tool"
    assert json.loads(parsed_input[3]["content"]) == large_tool_return
    assert attributes["gen_ai.input.messages.0.message.content"] == long_instructions
    assert attributes["gen_ai.input.messages.1.message.content"] == user_prompt
    assert attributes["gen_ai.input.messages.3.message.name"] == "fetch_account"
    assert json.loads(attributes["gen_ai.input.messages.3.message.content"]) == large_tool_return
    assert attributes["output.mime_type"] == "text/plain"
    assert attributes["output.value"] == long_answer
    assert attributes["gen_ai.output.messages.0.message.content"] == long_answer


def test_model_request_long_system_prompt_keeps_user_prompt_in_input_value(fake_sdk):
    long_system_prompt = "POLICY_RULE " * 250
    assert len(long_system_prompt) > 2500
    user_prompt = "Check refund eligibility for order ORD-55."
    model_request = SimpleNamespace(
        kind="request",
        parts=[
            SimpleNamespace(part_kind="system-prompt", content=long_system_prompt),
            SimpleNamespace(part_kind="user-prompt", content=user_prompt),
        ],
    )
    model = fake_sdk.LocalModel()
    fake_sdk.enable()

    asyncio.run(model.request([model_request], None, None))

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    attributes = span.attributes
    assert attributes["input.mime_type"] == "application/json"
    parsed_input = json.loads(attributes["input.value"])
    assert parsed_input == [
        {"role": "system", "content": long_system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    assert attributes["gen_ai.input.messages.0.message.content"] == long_system_prompt
    assert attributes["gen_ai.input.messages.1.message.content"] == user_prompt


def test_model_request_large_tool_arguments_remain_valid_json(fake_sdk):
    large_sql_payload = {
        "sql": "SELECT " + ", ".join(f"column_{index}" for index in range(300)) + " FROM accounts",
        "filters": {"region": "us-east", "active": True},
    }
    raw_json_arguments = json.dumps(large_sql_payload)
    assert len(raw_json_arguments) > 2500

    fallback_payload = {"document": "X" * 2600, "format": "markdown"}

    def broken_args_as_json_str():
        raise RuntimeError("encoder failed")

    history = [
        SimpleNamespace(
            kind="request",
            parts=[SimpleNamespace(part_kind="user-prompt", content="Run the report.")],
        ),
        SimpleNamespace(
            kind="response",
            parts=[
                SimpleNamespace(
                    part_kind="tool-call",
                    tool_name="run_sql",
                    args_as_json_str=lambda: raw_json_arguments,
                    tool_call_id="call_history_big",
                )
            ],
        ),
    ]
    model_response = SimpleNamespace(
        kind="response",
        parts=[
            SimpleNamespace(
                part_kind="tool-call",
                tool_name="run_sql",
                args_as_json_str=lambda: raw_json_arguments,
                tool_call_id="call_output_big",
            ),
            SimpleNamespace(
                part_kind="tool-call",
                tool_name="store_doc",
                args_as_json_str=broken_args_as_json_str,
                args=fallback_payload,
                tool_call_id="call_output_fallback",
            ),
        ],
        usage=SimpleNamespace(input_tokens=100, output_tokens=200, total_tokens=300),
    )
    model = fake_sdk.LocalModel(responses=[model_response])
    fake_sdk.enable()

    assert asyncio.run(model.request(history, None, None)) is model_response

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    attributes = span.attributes
    assert attributes["input.mime_type"] == "application/json"
    assert attributes["output.mime_type"] == "application/json"

    history_args_attr = attributes[
        "gen_ai.input.messages.1.message.tool_calls.0.tool_call.function.arguments"
    ]
    assert history_args_attr == raw_json_arguments
    assert json.loads(history_args_attr) == large_sql_payload

    output_args_attr = attributes[
        "gen_ai.output.messages.0.message.tool_calls.0.tool_call.function.arguments"
    ]
    assert output_args_attr == raw_json_arguments
    assert json.loads(output_args_attr) == large_sql_payload

    fallback_args_attr = attributes[
        "gen_ai.output.messages.0.message.tool_calls.1.tool_call.function.arguments"
    ]
    assert json.loads(fallback_args_attr) == fallback_payload

    parsed_input = json.loads(attributes["input.value"])
    assert json.loads(parsed_input[1]["tool_calls"][0]["function"]["arguments"]) == large_sql_payload

    parsed_output = json.loads(attributes["output.value"])
    assert json.loads(parsed_output["tool_calls"][0]["function"]["arguments"]) == large_sql_payload
    assert json.loads(parsed_output["tool_calls"][1]["function"]["arguments"]) == fallback_payload


def test_model_request_delegates_to_core_message_helpers_and_sets_message_name(
    fake_sdk, monkeypatch
):
    from traceai_pydantic_ai import _execution_wrappers

    assert not hasattr(_execution_wrappers, "_message_attributes")

    calls = {"input": 0, "output": 0}
    real_input_helper = _execution_wrappers.get_llm_input_message_attributes
    real_output_helper = _execution_wrappers.get_llm_output_message_attributes

    def spy_input(messages):
        calls["input"] += 1
        return real_input_helper(messages)

    def spy_output(messages):
        calls["output"] += 1
        return real_output_helper(messages)

    monkeypatch.setattr(_execution_wrappers, "get_llm_input_message_attributes", spy_input)
    monkeypatch.setattr(_execution_wrappers, "get_llm_output_message_attributes", spy_output)

    request_message = SimpleNamespace(
        kind="request",
        parts=[
            SimpleNamespace(
                part_kind="tool-return",
                tool_name="fetch_account",
                tool_call_id="call_7",
                content={"ok": True},
            )
        ],
    )
    model = fake_sdk.LocalModel()
    fake_sdk.enable()

    asyncio.run(model.request([request_message], None, None))

    assert calls == {"input": 1, "output": 1}
    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.model.request")
    assert span.attributes["gen_ai.input.messages.0.message.role"] == "tool"
    assert span.attributes["gen_ai.input.messages.0.message.name"] == "fetch_account"
    assert span.attributes["gen_ai.input.messages.0.message.tool_call_id"] == "call_7"
    assert span.attributes["gen_ai.output.messages.0.message.role"] == "assistant"
    assert span.attributes["gen_ai.output.messages.0.message.content"] == "default reply"


def test_tool_call_sets_tool_kind_and_canonical_io(fake_sdk):
    def fetch_account(account_id):
        return {"account_id": account_id, "plan": "Enterprise"}

    tool = fake_sdk.Tool(
        fetch_account,
        name="fetch_account",
        description="Fetch account profile details.",
    )
    fake_sdk.enable()

    asyncio.run(fake_sdk.invoke_tool(tool, {"account_id": "ACC-77"}, tool_call_id="call_99"))

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.tool.call.")
    attributes = span.attributes
    assert attributes["pydantic_ai.span_kind"] == "tool_call"
    assert attributes["gen_ai.span.kind"] == "TOOL"
    assert attributes["pydantic_ai.tool.name"] == "fetch_account"
    assert attributes["gen_ai.tool.name"] == "fetch_account"
    assert attributes["gen_ai.tool.description"] == "Fetch account profile details."
    assert attributes["gen_ai.tool.call.id"] == "call_99"
    assert attributes["input.value"] == '{"account_id": "ACC-77"}'
    assert attributes["input.mime_type"] == "text/plain"
    assert attributes["output.value"] == '{"account_id": "ACC-77", "plan": "Enterprise"}'
    assert attributes["output.mime_type"] == "text/plain"
    assert attributes["pydantic_ai.tool.args"] == attributes["input.value"]
    assert attributes["pydantic_ai.tool.result"] == attributes["output.value"]


@pytest.mark.parametrize(
    "returned, expected",
    [
        pytest.param(None, None, id="none"),
        pytest.param("", "", id="empty-string"),
        pytest.param(0, "0", id="zero"),
        pytest.param(False, "False", id="false"),
    ],
)
def test_tool_call_boundary_results(fake_sdk, returned, expected):
    tool = fake_sdk.Tool(lambda value: returned)
    fake_sdk.enable()

    asyncio.run(fake_sdk.invoke_tool(tool, {"value": 1}))

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.tool.call.")
    assert span.attributes["gen_ai.span.kind"] == "TOOL"
    assert span.attributes["input.value"] == '{"value": 1}'
    if expected is None:
        assert "output.value" not in span.attributes
        assert "output.mime_type" not in span.attributes
    else:
        assert span.attributes["output.value"] == expected
        assert span.attributes["output.mime_type"] == "text/plain"


def test_failed_tool_call_sets_tool_kind_and_input_without_inventing_output(fake_sdk):
    error = RuntimeError("Refund limit exceeded")

    def trigger_refund(amount):
        raise error

    tool = fake_sdk.Tool(trigger_refund, name="trigger_refund")
    fake_sdk.enable()

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(fake_sdk.invoke_tool(tool, {"amount": 5000}))

    assert caught.value is error
    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.tool.call.")
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["gen_ai.span.kind"] == "TOOL"
    assert span.attributes["gen_ai.tool.name"] == "trigger_refund"
    assert span.attributes["input.value"] == '{"amount": 5000}'
    assert "output.value" not in span.attributes
    assert "output.mime_type" not in span.attributes


def test_retry_tool_call_does_not_invent_output(fake_sdk):
    retry = fake_sdk.ModelRetry("try again")

    def flaky_tool(value):
        raise retry

    tool = fake_sdk.Tool(flaky_tool, name="flaky_tool")
    fake_sdk.enable()

    if fake_sdk.modern:
        with pytest.raises(fake_sdk.ModelRetry):
            asyncio.run(fake_sdk.invoke_tool(tool, {"value": 1}))
    else:
        part = asyncio.run(fake_sdk.invoke_tool(tool, {"value": 1}))
        assert part.part_kind == "retry-prompt"

    (span,) = spans_by_prefix(fake_sdk.exporter, "pydantic_ai.tool.call.")
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["gen_ai.span.kind"] == "TOOL"
    assert span.attributes["input.value"] == '{"value": 1}'
    assert "output.value" not in span.attributes


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_wrap_tool_function_sets_tool_kind_and_canonical_io(asynchronous, clear_privacy_env):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)

    def sync_tool(ctx, query, limit=5):
        return {"query": query, "limit": limit}

    async def async_tool(ctx, query, limit=5):
        return sync_tool(ctx, query, limit=limit)

    wrapped = wrap_tool_function(
        async_tool if asynchronous else sync_tool,
        tracer,
        "search_docs",
        tool_description="Search documentation.",
    )
    try:
        call = wrapped(SimpleNamespace(), "spans", limit=3)
        result = asyncio.run(call) if asynchronous else call
        assert result == {"query": "spans", "limit": 3}

        (span,) = exporter.get_finished_spans()
        attributes = span.attributes
        assert attributes["pydantic_ai.span_kind"] == "tool_call"
        assert attributes["gen_ai.span.kind"] == "TOOL"
        assert attributes["pydantic_ai.tool.name"] == "search_docs"
        assert attributes["gen_ai.tool.name"] == "search_docs"
        assert attributes["gen_ai.tool.description"] == "Search documentation."
        assert "spans" in attributes["input.value"]
        assert '"limit": 3' in attributes["input.value"]
        assert attributes["input.mime_type"] == "text/plain"
        assert attributes["pydantic_ai.tool.args"] == attributes["input.value"]
        assert attributes["output.value"] == '{"query": "spans", "limit": 3}'
        assert attributes["output.mime_type"] == "text/plain"
        assert attributes["pydantic_ai.tool.result"] == attributes["output.value"]
    finally:
        provider.shutdown()


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_wrap_tool_function_failure_and_none_omit_output(asynchronous, clear_privacy_env):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)

    def none_tool(ctx):
        return None

    async def async_none_tool(ctx):
        return None

    def failing_tool(ctx, amount):
        raise ValueError("limit exceeded")

    async def async_failing_tool(ctx, amount):
        raise ValueError("limit exceeded")

    try:
        wrapped_none = wrap_tool_function(
            async_none_tool if asynchronous else none_tool, tracer, "noop_tool"
        )
        call = wrapped_none(SimpleNamespace())
        assert (asyncio.run(call) if asynchronous else call) is None

        (none_span,) = exporter.get_finished_spans()
        assert none_span.attributes["gen_ai.span.kind"] == "TOOL"
        assert "input.value" not in none_span.attributes
        assert "output.value" not in none_span.attributes

        exporter.clear()
        wrapped_fail = wrap_tool_function(
            async_failing_tool if asynchronous else failing_tool, tracer, "refund_tool"
        )
        with pytest.raises(ValueError, match="limit exceeded"):
            call = wrapped_fail(SimpleNamespace(), 500)
            if asynchronous:
                asyncio.run(call)

        (fail_span,) = exporter.get_finished_spans()
        assert fail_span.status.status_code is StatusCode.ERROR
        assert fail_span.attributes["gen_ai.span.kind"] == "TOOL"
        assert "500" in fail_span.attributes["input.value"]
        assert "output.value" not in fail_span.attributes
    finally:
        provider.shutdown()


@pytest.mark.parametrize(
    "flag",
    [
        "hide_inputs",
        "hide_input_messages",
        "hide_input_text",
        "hide_outputs",
        "hide_output_messages",
        "hide_output_text",
    ],
)
def test_child_spans_obey_directional_privacy_flags(fake_sdk, flag):
    input_secret = "SECRET_CHILD_INPUT"
    input_tool_arg = "SECRET_HISTORY_TOOL_ARG"
    description_secret = "SECRET_TOOL_DESCRIPTION"
    output_secret = "SECRET_CHILD_OUTPUT"
    output_tool_arg = "SECRET_OUTPUT_TOOL_ARG"

    fake_sdk.enable(config=TraceConfig(**{flag: True}))

    history = [
        SimpleNamespace(
            kind="request",
            parts=[SimpleNamespace(part_kind="user-prompt", content=input_secret)],
        ),
        SimpleNamespace(
            kind="response",
            parts=[
                SimpleNamespace(
                    part_kind="tool-call",
                    tool_name="fetch_account",
                    args={"account_id": input_tool_arg},
                    tool_call_id="call_prev",
                )
            ],
        ),
    ]
    model_response = SimpleNamespace(
        kind="response",
        parts=[
            SimpleNamespace(part_kind="text", content=output_secret),
            SimpleNamespace(
                part_kind="tool-call",
                tool_name="fetch_account",
                args={"account_id": output_tool_arg},
                tool_call_id="call_next",
            ),
        ],
        usage=SimpleNamespace(input_tokens=5, output_tokens=5, total_tokens=10),
    )
    model = fake_sdk.LocalModel(responses=[model_response])
    asyncio.run(model.request(history, None, None))

    tool = fake_sdk.Tool(
        lambda query: output_secret,
        name="fetch_account",
        description=description_secret,
    )
    asyncio.run(fake_sdk.invoke_tool(tool, {"query": input_secret}))

    wrapped_sync = wrap_tool_function(
        lambda ctx, query: output_secret,
        fake_sdk.instrumentor._tracer,
        "manual_tool",
        tool_description=description_secret,
    )
    assert wrapped_sync(None, query=input_secret) == output_secret

    spans = fake_sdk.exporter.get_finished_spans()
    assert len(spans) == 3
    assert [span.attributes["gen_ai.span.kind"] for span in spans] == ["LLM", "TOOL", "TOOL"]
    exported = "\n".join(span.to_json() for span in spans)

    if flag.startswith("hide_input"):
        assert input_secret not in exported
        assert input_tool_arg not in exported
        assert description_secret not in exported
        assert output_secret in exported
        assert output_tool_arg in exported
    else:
        assert input_secret in exported
        assert input_tool_arg in exported
        assert description_secret in exported
        assert output_secret not in exported
        assert output_tool_arg not in exported


@pytest.mark.parametrize("mode", ["run", "run_sync", "run_stream"])
def test_real_pydantic_ai_agent_emits_llm_and_tool_child_contracts(
    monkeypatch, clear_privacy_env, mode
):
    pydantic_ai = pytest.importorskip("pydantic_ai")
    from pydantic_ai import models
    from pydantic_ai.models.test import TestModel

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    monkeypatch.setattr(PydanticAIInstrumentor, "_instance", None)
    monkeypatch.setattr(PydanticAIInstrumentor, "_is_instrumented", False)
    monkeypatch.setattr(PydanticAIInstrumentor, "_is_instrumented_by_opentelemetry", False)
    monkeypatch.setattr(PydanticAIInstrumentor, "instrumentation_dependencies", lambda self: ())

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = PydanticAIInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        agent = pydantic_ai.Agent(
            TestModel(custom_output_text="Final summary", call_tools="all"),
            system_prompt="Always call fetch_account first.",
        )

        @agent.tool_plain
        def fetch_account(account_id: str) -> dict:
            """Fetch account details."""
            return {"account_id": account_id, "status": "active"}

        prompt = "Check account ACC-77"
        if mode == "run":
            result = asyncio.run(agent.run(prompt))
            assert result.output == "Final summary"
        elif mode == "run_sync":
            result = agent.run_sync(prompt)
            assert result.output == "Final summary"
        else:
            async def execute_stream():
                async with agent.run_stream(prompt) as stream:
                    return "".join([chunk async for chunk in stream.stream_text(delta=True)])

            assert asyncio.run(execute_stream()) == "Final summary"

        model_spans = spans_by_prefix(exporter, "pydantic_ai.model.request")
        tool_spans = spans_by_prefix(exporter, "pydantic_ai.tool.call.")

        assert len(model_spans) >= 2
        assert len(tool_spans) == 1

        for model_span in model_spans:
            assert model_span.attributes["gen_ai.span.kind"] == "LLM"
            assert model_span.attributes["pydantic_ai.span_kind"] == "model_request"
            assert "input.value" in model_span.attributes
            assert model_span.attributes["input.mime_type"] == "application/json"
            assert isinstance(json.loads(model_span.attributes["input.value"]), list)
            assert "output.value" in model_span.attributes
            assert model_span.attributes["output.mime_type"] in ("text/plain", "application/json")

        assert model_spans[0].attributes["output.mime_type"] == "application/json"
        assert isinstance(json.loads(model_spans[0].attributes["output.value"]), dict)
        assert model_spans[0].attributes["gen_ai.input.messages.0.message.role"] == "system"
        assert (
            model_spans[0].attributes["gen_ai.input.messages.0.message.content"]
            == "Always call fetch_account first."
        )
        assert model_spans[0].attributes["gen_ai.input.messages.1.message.role"] == "user"
        assert model_spans[0].attributes["gen_ai.input.messages.1.message.content"] == prompt
        assert any(
            prompt in span.attributes["input.value"] for span in model_spans
        )
        assert model_spans[-1].attributes["output.mime_type"] == "text/plain"
        assert model_spans[-1].attributes["output.value"] == "Final summary"
        assert (
            model_spans[-1].attributes["gen_ai.output.messages.0.message.content"]
            == "Final summary"
        )

        tool_span = tool_spans[0]
        assert tool_span.attributes["gen_ai.span.kind"] == "TOOL"
        assert tool_span.attributes["pydantic_ai.span_kind"] == "tool_call"
        assert tool_span.attributes["gen_ai.tool.name"] == "fetch_account"
        assert tool_span.attributes["pydantic_ai.tool.name"] == "fetch_account"
        assert "account_id" in tool_span.attributes["input.value"]
        assert tool_span.attributes["input.mime_type"] == "text/plain"
        assert '"status": "active"' in tool_span.attributes["output.value"]
        assert tool_span.attributes["output.mime_type"] == "text/plain"
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
