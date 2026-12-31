# Instructor tracing

Trace structured-output requests in Future AGI with `InstructorInstrumentor`.

## Install

Use Python 3.10–3.13 and Instructor 1.0 or later. For per-call validation and usage hooks, use Instructor 1.17 or later.

```bash
pip install traceAI-instructor traceAI-openai 'instructor>=1.17' openai
```

Set `FI_API_KEY`, `FI_SECRET_KEY`, and `OPENAI_API_KEY` in your application environment or secret manager.

## Trace an extraction

```python
import instructor
from openai import OpenAI
from pydantic import BaseModel

from fi_instrumentation import TraceConfig, register
from fi_instrumentation.fi_types import ProjectType
from traceai_instructor import InstructorInstrumentor
from traceai_openai import OpenAIInstrumentor

provider = register(project_type=ProjectType.OBSERVE, project_name="Instructor")
privacy = TraceConfig(hide_inputs=True, hide_outputs=True)
OpenAIInstrumentor().instrument(tracer_provider=provider, config=privacy)
InstructorInstrumentor().instrument(tracer_provider=provider, config=privacy)

class Person(BaseModel):
    name: str
    age: int

with OpenAI() as openai_client:
    client = instructor.from_openai(openai_client)
    person = client.create(
        model="gpt-4o-mini",
        response_model=Person,
        messages=[{"role": "user", "content": "Ada is 37 years old."}],
    )
    print(person.model_dump())

provider.force_flush()
```

Open the **Instructor** project in Future AGI. Each extraction is a `CHAIN` span; the OpenAI integration supplies its model-call children. The example hides prompts, structured results, and error details. Use `TraceConfig()` on both instrumentors only when your data policy permits content capture.

## Supported request paths

- Synchronous and asynchronous `create`, `create_with_completion`, `create_partial`, and `create_iterable`.
- Legacy `instructor.patch(client=...)` and `instructor.patch(create=...)`, including generated v2 callables. Instrument before constructing patched clients. Client construction does not emit spans or serialize SDK clients.
- Cache hits still emit request spans without inventing provider usage. Provider spans and extraction usage describe the same tokens; do not sum both levels.
- Where per-call hooks are supported, attempt and validation-error counts are recorded without registering listeners on shared clients. Existing application hooks keep running.
- Lazy streams are the Python generators that Instructor returns. Their spans finish on exhaustion, error, `close()` / `aclose()`, or when Python cleans up a dropped stream, and at the latest when the program ends. Consume or close them before you flush or shut down the provider yourself. The span of a stream that was left early has `instructor.stream.closed_early`. Their output is the last parsed item, with `instructor.stream.chunks` recording the item count; telemetry does not accumulate the stream.
- A call with `stream=True` and without a response model returns the stream object of the provider SDK, with its attributes and its `with` or `async with` block. Its span ends in the same cases, and at the end of the block.

The SDK's own return values and exceptions are preserved. Partial streaming needs Instructor 1.3.5 or later: earlier releases raise an error of their own with this package's required Pydantic version. An application's own hooks keep running in every release; Instructor 1.6.0 to 1.7.2 cannot combine hooks, so a call to a patched function with its own `hooks` has no attempt count there. Eager SDK results remain eager.

See the [Instructor integration guide](https://docs.futureagi.com/docs/integrations/traceai/instructor) for setup details.

## Upgrade Notes

- **Action:** Instructor request wrapper spans now emit `gen_ai.span.kind = "CHAIN"` (previously `TOOL`) with `fi.usage.contribution = "none"` so nested LLM spans remain the sole source of token/cost totals. Update any saved filters or alerts targeting Instructor wrapper spans from `TOOL` to `CHAIN`.
- **Action:** Span names are now `instructor.create`, `instructor.create_with_completion`, `instructor.create_partial` and `instructor.create_iterable` instead of the wrapped function's module path (such as `instructor.client.create`), and `patch()` client construction no longer gets its own span. Update span-name filters, dashboards and alerts to the new names.
- **Action:** This release requires Python 3.10 or later and `fi-instrumentation-otel>=1.2.2` (was `>=1.0.0`). Upgrade it if your environment pins an earlier version. `instructor>=1.0.0` is still enough.
