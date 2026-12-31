# Google ADK tracing

Send Google ADK's native agent, model, tool, and workflow spans to Future AGI with FI span kinds and content controls.

## Install

Use Python 3.10–3.12. The package supports ADK 1.2.1 through 2.x and lets ADK select its compatible Google GenAI dependency.

```shell
pip install -U traceai-google-adk
```

Set `FI_API_KEY` and `FI_SECRET_KEY` in your application's environment. For Gemini, also supply your own `GOOGLE_API_KEY` and set `GOOGLE_MODEL` to a model available to your account.

## Configure tracing

Configure once at startup, before running agents. Use this adapter alone: do not combine it with another ADK or Google GenAI instrumentor.

```python
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from traceai_google_adk import GoogleADKInstrumentor

provider = register(
    project_name="google_adk",
    project_type=ProjectType.OBSERVE,
)
GoogleADKInstrumentor().instrument(tracer_provider=provider)
```

`GoogleADKInstrumentor` uses ADK's existing OpenTelemetry spans; it does not wrap agent execution or replace streaming generators. It uses the provider you supply and leaves provider shutdown to your application. Only traces are exported; the adapter does not configure a metrics or logs pipeline.

## Run an agent

Add this after the tracing setup:

```python
import asyncio
import os

from google.adk.agents import Agent
from google.adk.runners import InMemoryRunner
from google.genai import types


def multiply(left: int, right: int) -> int:
    """Multiply two integers."""
    return left * right


async def main():
    agent = Agent(
        name="calculator",
        model=os.environ["GOOGLE_MODEL"],
        instruction="Use the multiply tool for multiplication.",
        tools=[multiply],
    )
    runner = InMemoryRunner(agent=agent, app_name="calculator")
    try:
        await runner.session_service.create_session(
            app_name="calculator", user_id="example-user", session_id="example-session"
        )
        async for event in runner.run_async(
            user_id="example-user",
            session_id="example-session",
            new_message=types.Content(
                role="user", parts=[types.Part(text="What is 7 times 8?")]
            ),
        ):
            if event.is_final_response() and event.content:
                for part in event.content.parts or []:
                    if part.text:
                        print(part.text)
    finally:
        if hasattr(runner, "close"):
            await runner.close()


try:
    asyncio.run(main())
finally:
    provider.force_flush()
    provider.shutdown()
```

In Future AGI, open **Observe > Tracing** and select `google_adk`. Expand the native workflow/agent spans to inspect model calls, tool calls, timing, errors, and token counts supplied by ADK.

## Privacy and content controls

Inputs, outputs, tool payloads, and exception details are captured by default via `TraceConfig()`, matching other traceAI integrations and respecting `FI_HIDE_*` environment variables. This is the default from version 0.2.0 on; 0.1.7 records them only with a `config`. When no setting says what to record, `instrument()` logs one line: they are recorded unless your settings hide them, and `FI_HIDE_INPUTS=true` and `FI_HIDE_OUTPUTS=true` switch it off. `init()` and `fi-instrument` log the same line when your program imports ADK: as a warning from ADK 2.13 on, where the content is new, and with the level INFO before. Native ADK `session_id` and `user_id` are mapped onto all spans (including tool spans); `using_session()` and `using_user()` take precedence independently when set (for example, `using_session()` alone overrides only `session.id` and preserves the native ADK `user_id`).

`GoogleADKInstrumentor().instrument()` does not modify `os.environ` or set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`. On ADK 2.x's default telemetry schema, message and tool payloads are captured inside this adapter for its own spans only, always honoring your `TraceConfig` hiding and redaction settings without enabling content capture for other OpenTelemetry instrumentors or log pipelines.

Explicit ADK and OpenTelemetry opt-outs keep span content off:
- `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false` (for example, deployments configured with `--otel_to_cloud`)
- `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=""` (empty), `NO_CONTENT`, `false`, or any other value that is not listed below; for a value that is not known, such as a typing error, `instrument()` logs one line that names the variable
- Per-invocation `RunConfig(telemetry=TelemetryConfig(capture_message_content=ContentCapturingMode.NO_CONTENT))` or `EVENT_ONLY`. ADK 2.3 to 2.7.1 does not hand it on to an agent that is used as a tool: use one of the two variables there. `ADK_TELEMETRY_IGNORE_RUN_CONFIG=1` switches the per-invocation setting off, as in ADK

They keep the messages and stack traces of errors off too, because these can quote the content; `error.type` and the ERROR status stay. `FI_HIDE_ERROR_DETAILS=false` records them. If you pass a `config`, it decides about errors itself: `TraceConfig(hide_error_details=True)` keeps them off. `init()` and `fi-instrument` always pass one: with them, set `FI_HIDE_ERROR_DETAILS=true` too.

Two groups of values of `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` switch content on:
- `SPAN_ONLY` and `SPAN_AND_EVENT` record it on the spans. In ADK's current telemetry schema (the default from ADK 2.13 on) they win over `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false`.
- `true`, `1`, and `EVENT_ONLY` switch it on for ADK's log events. On the spans you then see what ADK writes there: its legacy spans carry content, its current schema has none, and `instrument()` logs one line about it. To see it there, use `SPAN_AND_EVENT` or leave the variable unset.

To hide inputs, outputs, and exception details via traceAI, set `FI_HIDE_INPUTS=true` / `FI_HIDE_OUTPUTS=true` or pass an explicit `TraceConfig`:

```python
from fi_instrumentation import TraceConfig

GoogleADKInstrumentor().instrument(
    tracer_provider=provider,
    config=TraceConfig(hide_inputs=True, hide_outputs=True),
)
```

Every exporter on the same tracer provider receives these spans with the recorded content, not only the one for Future AGI. The `FI_HIDE_*` variables, `config=` in `instrument()`, and `init(config=...)` keep content out for all of them. `register(trace_config=...)` keeps it out for Future AGI only.

Session and user identifiers, agent/tool names, model names, and token counts remain visible when content is hidden; use non-sensitive names and identifiers. The user ID is on every span, no setting hides it, and the redaction of personal data does not change it: do not use an e-mail address as user ID. Fine-grained input/output hiding conservatively hides the corresponding native JSON payload, rather than leaking content through an unmasked raw attribute. Raw SDK configuration, HTTP headers, and unrecognized ADK attributes are not forwarded.

## Upgrading from the execution-wrapper integration

Keep the same `GoogleADKInstrumentor().instrument(tracer_provider=...)` entry point. Span names and nesting now follow ADK's native schema rather than `invocation [app]` wrappers. Update saved name filters accordingly. On the legacy schema, a `call_llm` container with a native model child is classified as `CHAIN`; model usage is counted only on the model span, not again on its containers.

Use current ADK for streaming and cancellation fixes. The adapter preserves upstream execution and cleanup behavior rather than patching older ADK generators. Initialize and uninstrument between runs, not during an active invocation. `GoogleADKInstrumentor().uninstrument()` restores ADK's original tracer bindings without shutting down your provider.
