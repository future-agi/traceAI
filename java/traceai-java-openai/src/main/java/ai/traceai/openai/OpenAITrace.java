package ai.traceai.openai;

import ai.traceai.ContentKeys;
import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import ai.traceai.SemanticConventions;
import ai.traceai.privacy.KnownSecrets;
import ai.traceai.privacy.RequestFields;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.context.Scope;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

/** Bounded, best-effort wire metadata. Never changes an SDK payload or throws parsing errors. */
final class OpenAITrace {
    static final ContextKey<Boolean> LEGACY = ContextKey.named("traceai-openai-legacy");
    static final ContextKey<Map<String, String>> FI_ATTRIBUTES = ContextKey.named("traceai-openai-fi-attributes");
    static final int LIMIT = 64 * 1024;
    final FITracer tracer;
    final Span span;
    final Context context;
    private final AtomicBoolean ended = new AtomicBoolean();
    private final StringBuilder text = new StringBuilder();
    private final StreamedToolCalls toolCalls = new StreamedToolCalls();
    private final ResponsesToolTrace tools;
    private boolean failed;
    private boolean complete;

    OpenAITrace(FITracer tracer, String operation) {
        this.tracer = tracer;
        Context parent = Context.current();
        Map<String, String> attributes = parent.get(FI_ATTRIBUTES);
        if (attributes == null) attributes = ai.traceai.ContextAttributes.getAttributesFromContext();
        span = tracer.startSpan("OpenAI " + operation,
            "embeddings".equals(operation) ? FISpanKind.EMBEDDING : FISpanKind.LLM, parent, attributes);
        span.setAttribute(SemanticConventions.LLM_PROVIDER, "openai");
        span.setAttribute(SemanticConventions.GEN_AI_OPERATION_NAME, operation);
        context = parent.with(span);
        tools = new ResponsesToolTrace(tracer, span, context, attributes);
    }

    Scope makeCurrent() { return context.makeCurrent(); }

    synchronized void request(byte[] bytes) {
        safely(() -> {
            JsonObject json = JsonParser.parseString(new String(bytes, StandardCharsets.UTF_8)).getAsJsonObject();
            redactCredentials(json);
            attribute(json, "model", SemanticConventions.LLM_MODEL_NAME);
            attribute(json, "model", SemanticConventions.LLM_REQUEST_MODEL);
            if (json.has("messages")) {
                if (!tracer.getConfig().isHideInputs() && !tracer.getConfig().isHideInputMessages()) {
                    tracer.setRawInput(span, RequestFields.withoutCredentials(json.toString()));
                    tracer.setInputMessages(span, messages(json.get("messages")));
                    tracer.setInputValue(span, inputValue(tracer, json.get("messages")));
                }
            } else if (!tracer.getConfig().isHideInputMessages()) {
                tracer.setRawInput(span, RequestFields.withoutCredentials(json.toString()));
                if (json.has("input")) tracer.setInputValue(span, inputValue(tracer, json.get("input")));
            }
        });
    }

    synchronized boolean response(byte[] bytes) {
        if (bytes == null || ended.get()) return false;
        try {
            json(JsonParser.parseString(new String(bytes, StandardCharsets.UTF_8)).getAsJsonObject(), true);
            return true;
        } catch (RuntimeException ignored) {
            // A partial or invalid capture cannot establish a successful response.
            span.setAttribute("traceai.capture.skipped", true);
            return false;
        }
    }

    synchronized void event(String data) {
        if (ended.get()) return;
        if ("[DONE]".equals(data)) {
            complete = true;
            return;
        }
        safely(() -> {
            JsonObject event = JsonParser.parseString(data).getAsJsonObject();
            String type = string(event, "type");
            if ("response.output_text.delta".equals(type)) append(string(event, "delta"));
            if ("error".equals(type) || "response.failed".equals(type)) {
                failed = true;
                span.setStatus(StatusCode.ERROR);
                span.setAttribute(SemanticConventions.ERROR_TYPE, "openai.stream_error");
            }
            if ("response.incomplete".equals(type)) incomplete();
            boolean terminal = "response.completed".equals(type) || "response.failed".equals(type) || "response.incomplete".equals(type);
            if (terminal) complete = true;
            json(event.has("response") && event.get("response").isJsonObject()
                ? event.getAsJsonObject("response") : event, terminal);
        });
    }

    private void incomplete() {
        failed = true;
        span.setStatus(StatusCode.ERROR);
        span.setAttribute(SemanticConventions.ERROR_TYPE, "openai.response_incomplete");
    }

    private void json(JsonObject json, boolean terminal) {
        attribute(json, "model", SemanticConventions.LLM_RESPONSE_MODEL);
        attribute(json, "id", SemanticConventions.LLM_RESPONSE_ID);
        if ("incomplete".equals(string(json, "status"))) incomplete();
        if ("failed".equals(string(json, "status")) || (json.has("error") && !json.get("error").isJsonNull())) {
            failed = true;
            span.setStatus(StatusCode.ERROR);
            span.setAttribute(SemanticConventions.ERROR_TYPE, "openai.api_error");
        }
        // Failed/incomplete responses can still be billed. Metadata is independent of content
        // capture, and malformed optional telemetry must not mask the response's error status.
        safely(() -> usage(json));
        if (terminal) safely(() -> tools.record(json));
        if (failed) return;
        // These trees were parsed from a telemetry-only byte capture, not the SDK response.
        // Echoed request fields keep their input policy even inside raw output.
        redactCredentials(json);
        if (tracer.getConfig().isHideInputs() || tracer.getConfig().isHideInputMessages()) {
            json.remove("instructions");
        }
        // Error payloads are never model output. Apply tool privacy to parent capture as well.
        output(tools.redact(json));
    }

    /** Authentication in MCP tool definitions is never content, including echoed definitions. */
    private static void redactCredentials(JsonElement value) {
        if (value.isJsonArray()) {
            for (JsonElement child : value.getAsJsonArray()) redactCredentials(child);
        } else if (value.isJsonObject()) {
            JsonObject object = value.getAsJsonObject();
            if ("mcp".equals(string(object, "type"))) {
                if (object.has("authorization")) object.addProperty("authorization", KnownSecrets.PLACEHOLDER);
                // Header names are user-defined, so every value is replaced; that also covers custom auth.
                if (object.has("headers") && !object.get("headers").isJsonNull()) {
                    JsonObject headers = new JsonObject();
                    if (object.get("headers").isJsonObject()) {
                        for (String header : object.getAsJsonObject("headers").keySet()) headers.addProperty(header, KnownSecrets.PLACEHOLDER);
                    }
                    object.add("headers", headers);
                }
            }
            for (Map.Entry<String, JsonElement> field : object.entrySet()) redactCredentials(field.getValue());
        }
    }

    private void usage(JsonObject json) {
        if (json.has("usage") && json.get("usage").isJsonObject()) {
            JsonObject usage = json.getAsJsonObject("usage");
            count(usage, "prompt_tokens", SemanticConventions.LLM_TOKEN_COUNT_PROMPT);
            count(usage, "input_tokens", SemanticConventions.LLM_TOKEN_COUNT_PROMPT);
            count(usage, "completion_tokens", SemanticConventions.LLM_TOKEN_COUNT_COMPLETION);
            count(usage, "output_tokens", SemanticConventions.LLM_TOKEN_COUNT_COMPLETION);
            count(usage, "total_tokens", SemanticConventions.LLM_TOKEN_COUNT_TOTAL);
            // These are subsets of aggregate usage, not extra tokens to add to totals.
            detail(usage, "prompt_tokens_details", "cached_tokens", SemanticConventions.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ);
            detail(usage, "input_tokens_details", "cached_tokens", SemanticConventions.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ);
            detail(usage, "completion_tokens_details", "reasoning_tokens", SemanticConventions.GEN_AI_USAGE_OUTPUT_TOKENS_REASONING);
            detail(usage, "output_tokens_details", "reasoning_tokens", SemanticConventions.GEN_AI_USAGE_OUTPUT_TOKENS_REASONING);
        }
    }

    private void output(JsonObject json) {
        if (json.has("choices") && json.get("choices").isJsonArray()) {
            List<Map<String, Object>> output = new ArrayList<>();
            for (JsonElement item : json.getAsJsonArray("choices")) {
                JsonObject choice = item.getAsJsonObject();
                attribute(choice, "finish_reason", SemanticConventions.LLM_RESPONSE_FINISH_REASON);
                if (choice.has("message")) output.add(message(choice.getAsJsonObject("message")));
                // Primary text is bounded across all deltas; raw chunks are never retained.
                if (choice.has("delta") && (!choice.has("index") || choice.get("index").getAsInt() == 0)) {
                    JsonObject delta = choice.getAsJsonObject("delta");
                    append(string(delta, "content"));
                    if (capturesOutput() && !toolCalls.add(delta.get("tool_calls"))) {
                        span.setAttribute("traceai.capture.truncated", true);
                    }
                }
            }
            outputMessages(tracer, span, output);
        }
        if (json.has("output") && !tracer.getConfig().isHideOutputMessages()) {
            tracer.setOutputValue(span, json.get("output").toString());
        }
        if (!json.has("type") && !"chat.completion.chunk".equals(string(json, "object"))
                && !tracer.getConfig().isHideOutputMessages()) {
            tracer.setRawOutput(span, RequestFields.withoutCredentials(json.toString())); // it can echo the request
        }
    }

    private boolean capturesOutput() {
        return !tracer.getConfig().isHideOutputs() && !tracer.getConfig().isHideOutputMessages();
    }

    private void append(String value) {
        if (value != null && capturesOutput()) {
            int available = 32000 - text.length();
            text.append(value, 0, Math.min(value.length(), available));
            if (value.length() > available) span.setAttribute("traceai.capture.truncated", true);
        }
    }

    synchronized void status(int status) {
        span.setAttribute("http.response.status_code", status);
        if (status >= 400) {
            failed = true;
            span.setStatus(StatusCode.ERROR);
            span.setAttribute(SemanticConventions.ERROR_TYPE, "http." + status);
        }
    }

    synchronized void error(Throwable error) {
        if (ended.get()) return;
        failed = true;
        safely(() -> tracer.setError(span, error));
    }

    synchronized void end(boolean exhausted) {
        if (!ended.compareAndSet(false, true)) return;
        try {
            if (text.length() > 0 || !toolCalls.isEmpty()) {
                outputMessages(tracer, span, List.of(streamedMessage(text.toString(), toolCalls)));
            }
            if (!failed && (exhausted || complete)) span.setStatus(StatusCode.OK);
            if (!exhausted && !complete) span.setAttribute("traceai.response.closed_early", true);
        } finally {
            span.end();
        }
    }

    private void attribute(JsonObject json, String field, String key) {
        String value = string(json, field);
        if (value != null) tracer.setAttribute(span, key, value);
    }

    private void count(JsonObject json, String field, String key) {
        if (json.has(field) && json.get(field).isJsonPrimitive()) {
            span.setAttribute(AttributeKey.longKey(key), json.get(field).getAsLong());
        }
    }

    private void detail(JsonObject usage, String group, String field, String key) {
        JsonElement details = usage.get(group);
        if (details == null || !details.isJsonObject()) return;
        JsonElement value = details.getAsJsonObject().get(field);
        if (value != null && value.isJsonPrimitive() && value.getAsJsonPrimitive().isNumber()) {
            count(details.getAsJsonObject(), field, key);
        }
    }

    static String string(JsonObject json, String key) {
        JsonElement value = json.get(key);
        return value != null && value.isJsonPrimitive() ? value.getAsString() : null;
    }

    /** The request messages or items as text. Any content hide setting also hides the arguments of the tool calls in them. */
    static String inputValue(FITracer tracer, JsonElement input) {
        var config = tracer.getConfig();
        boolean hides = config.isHideInputs() || config.isHideOutputs()
            || config.isHideInputMessages() || config.isHideOutputMessages();
        if (!hides || !input.isJsonArray()) return input.toString();
        JsonElement visible = input.deepCopy();
        for (JsonElement item : visible.getAsJsonArray()) {
            if (!item.isJsonObject()) continue;
            JsonObject message = item.getAsJsonObject();
            if (message.has("tool_calls")) {
                message.add("tool_calls", JsonParser.parseString(tracer.toolCallsJson(message.get("tool_calls"))));
            }
            if (message.has("function_call") && message.get("function_call").isJsonObject()) {
                hideArguments(message.getAsJsonObject("function_call"));
            }
            String type = string(message, "type");
            if (type != null && type.endsWith("_call")) hideArguments(message);
        }
        return visible.toString();
    }

    private static void hideArguments(JsonObject call) {
        for (String field : List.of("arguments", "input", "action", "queries", "code")) {
            if (call.has(field)) call.addProperty(field, ContentKeys.REDACTED);
        }
    }

    static List<Map<String, Object>> messages(JsonElement value) {
        List<Map<String, Object>> result = new ArrayList<>();
        if (value.isJsonArray()) for (JsonElement item : value.getAsJsonArray()) result.add(message(item.getAsJsonObject()));
        return result;
    }

    private static Map<String, Object> message(JsonObject value) {
        JsonElement content = value.get("content");
        Map<String, Object> message = new LinkedHashMap<>(FITracer.message(string(value, "role"),
            content == null || content.isJsonNull() ? null
                : content.isJsonPrimitive() ? content.getAsString() : content.toString()));
        for (String field : List.of("tool_calls", "tool_call_id")) {
            if (value.has(field) && !value.get(field).isJsonNull()) message.put(field, value.get(field));
        }
        return message;
    }

    /** Output messages, and the first one's text (or its tool calls when it has no text) as the output value. */
    static void outputMessages(FITracer tracer, Span span, List<Map<String, Object>> messages) {
        if (messages.isEmpty() || tracer.getConfig().isHideOutputMessages()) return;
        tracer.setOutputMessage(span, messages.get(0));
        if (messages.size() > 1) tracer.setOutputMessages(span, messages);
    }

    static Map<String, Object> streamedMessage(String text, StreamedToolCalls toolCalls) {
        Map<String, Object> message = new LinkedHashMap<>(FITracer.message("assistant",
            text.isEmpty() && !toolCalls.isEmpty() ? null : text));
        if (!toolCalls.isEmpty()) message.put("tool_calls", toolCalls.toJson());
        return message;
    }

    // Kotlin SDK interfaces can throw checked failures through Java methods without throws clauses.
    @SuppressWarnings("unchecked")
    static <E extends Throwable> RuntimeException propagate(Throwable failure) throws E {
        throw (E) failure;
    }

    private void safely(Runnable action) {
        try { action.run(); }
        catch (RuntimeException ignored) {
            // Fail open without logging payload-bearing exceptions outside TraceConfig's privacy policy.
            span.setAttribute("traceai.capture.skipped", true);
        }
    }

    /** Reject oversized JSON rather than parsing a truncated, misleading document. */
    static final class Capture extends ByteArrayOutputStream {
        private boolean overflow;
        @Override public synchronized void write(int b) {
            if (count < LIMIT) super.write(b); else overflow = true;
        }
        @Override public synchronized void write(byte[] b, int off, int len) {
            int remaining = LIMIT - count;
            super.write(b, off, Math.min(remaining, len));
            if (len > remaining) overflow = true;
        }
        byte[] completeBytes() { return overflow ? null : toByteArray(); }
        @Override public synchronized void reset() { super.reset(); overflow = false; }
    }
}
