# @traceai/fi-instrumentation-vertexai

Trace generation, chat, streaming responses and token-count requests from the legacy `@google-cloud/vertexai` SDK in Future AGI.

Google has deprecated this SDK in favor of [`@google/genai`](https://github.com/googleapis/js-genai). Use this adapter for existing Vertex AI SDK applications; it does not instrument the modern Google Gen AI SDK. See Google's [migration guide](https://cloud.google.com/vertex-ai/generative-ai/docs/deprecations/genai-vertexai-sdk) when moving an application.

## Install

Use Node.js 18.19+ on the 18.x line, or Node.js 20.6+ (a maintained Node.js release is recommended).

```sh
npm install @traceai/fi-instrumentation-vertexai @traceai/fi-core @google-cloud/vertexai@"^1.0.0" @opentelemetry/api@"^1.9.0" @opentelemetry/context-async-hooks@"^2.0.1"
```

Configure Google Application Default Credentials and set `GOOGLE_CLOUD_PROJECT` for the Google project where Vertex AI is enabled. Set `FI_API_KEY` and `FI_SECRET_KEY` for Future AGI. Keep credentials outside your source code.

## Trace a request

Save this as `vertex.cjs`. Manual instrumentation works when the SDK is already loaded, so the example does not depend on import order.

```javascript
const { context } = require("@opentelemetry/api");
const { AsyncLocalStorageContextManager } = require("@opentelemetry/context-async-hooks");
const { register, ProjectType } = require("@traceai/fi-core");
const { VertexAIInstrumentation } = require("@traceai/fi-instrumentation-vertexai");
const vertexai = require("@google-cloud/vertexai");

// In an application with an existing OTel SDK, reuse its context manager.
context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
const provider = register({ projectName: "vertexai-app", projectType: ProjectType.OBSERVE });
const instrumentation = new VertexAIInstrumentation();
instrumentation.setTracerProvider(provider);
instrumentation.manuallyInstrument(vertexai);

async function main() {
  try {
    const vertex = new vertexai.VertexAI({
      project: process.env.GOOGLE_CLOUD_PROJECT,
      location: process.env.GOOGLE_CLOUD_LOCATION || "us-central1",
    });
    const model = vertex.getGenerativeModel({ model: "gemini-2.5-flash" });
    const result = await model.generateContent("Explain why the sky looks blue in one sentence.");
    console.log(result.response.candidates?.[0]?.content?.parts);
  } finally {
    instrumentation.disable();
    await provider.shutdown();
  }
}

main().catch(console.error);
```

Run `node vertex.cjs`, then open the **vertexai-app** project in Future AGI to inspect the request and response. `register()` exports standard OTLP to `https://api.futureagi.com/tracer/v1/traces` using your Future AGI credentials.

CommonJS applications can alternatively register the instrumentation before requiring the SDK to use automatic module hooks. For native ESM, import the SDK namespace and pass it to `manuallyInstrument()`; do not rely on static import ordering for automatic hooks.

## Capture and privacy

The adapter covers the stable and preview `GenerativeModel` and `ChatSession` APIs in SDK versions `>=1.0.0 <2.0.0`. It records model, generation settings, chat history, text and tool content, finish reasons, and usage returned by the SDK. It does not add embedding or cached-content management APIs that these generation hooks do not implement.

Streaming spans finish when the SDK's existing `response` promise settles. You can consume `result.stream`, await `result.response`, or do both; the adapter does not consume your iterator or replace either object. Breaking out of iteration does not cancel the SDK's independent aggregation. Configure the SDK's request timeout when you need to limit request duration.

`input.value` holds the request of the call as JSON, with media, file addresses and the resource names of retrieval tools replaced or left out, and `output.value` holds the text of the first candidate. Both are complete up to the text limit of `fi-core`. When request and answer are both very long, the limit covers them together: with 400,000 characters of plain text each everything arrives, with 500,000 or more each the span can arrive without any attribute, so also without model and token counts. Text with many quotes, line breaks or other escaped characters, such as code or JSON, reaches the limit earlier, at about 200,000 characters each. The message lists `gen_ai.input.messages` and `gen_ai.output.messages` hold every turn, tool and candidate. `raw.input` holds the request of `generateContent` and `generateContentStream`, and `raw.output` holds the whole response, both without media and file addresses. A message list or raw value of more than about 120,000 characters (less with many escaped characters, about 25,000 for JSON text) would cost the whole span its attributes. The list is then bounded, with `vertexai.capture.truncated` as the mark, and the raw value is left out. Media bytes and file URIs are not exported. This covers the SDK's own names (`fileData`). A part written as `file_data` keeps its address in `input.value`. Text, function arguments and function results may still contain sensitive information. To disable content capture, construct the instrumentation with:

```javascript
const instrumentation = new VertexAIInstrumentation({
  traceConfig: { hideInputs: true, hideOutputs: true },
});
```

The shared FI controls also support input/output message hiding, text hiding, PII redaction, and the corresponding `FI_HIDE_*` environment variables. Any of the hide settings for inputs or outputs also leaves `raw.input` and `raw.output` out and hides the reason of a failed call.

A failed call is recorded with its reason: the message in the span status, and an `exception` event with the type, message and stack of the error. The login and the query of an `http` or `https` address in these texts are left out; the rest is the text of Google's answer, which can quote the prompt or the address of a file. `traceConfig: { hideErrorDetails: true }` keeps only the type of the error.

Calling `disable()` restores this instance's automatic and manual hooks, and `enable()` sets them again, also for a module that was passed to `manuallyInstrument()`. Requests already in progress still complete their spans. Do not register an additional instrumentor for the same SDK methods.

## Troubleshooting

- **No spans:** pass the provider returned by `register()` to `setTracerProvider()` and pass the actual SDK module to `manuallyInstrument()` before making requests.
- **Authentication or model errors:** check your Google credentials, project, regional model availability and SDK response. Provider errors retain their original behavior in your application, and the span of the failed call has the reason.
- **Missing stream spans at shutdown:** await the SDK's `result.response` before shutting down the tracer provider.

## License

Apache-2.0.
