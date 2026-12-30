package ai.traceai;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanBuilder;
import io.opentelemetry.api.trace.SpanKind;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.Scope;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Supplier;
import java.util.function.UnaryOperator;

/**
 * Main tracer class for TraceAI instrumentation.
 * Provides methods to create and manage spans for AI operations.
 */
public class FITracer {

    private static final int ATTRIBUTE_LIMIT = 32000;
    private static final String TRUNCATION_MARKER = "...[truncated]";
    /** Set when tool calls in the recorded messages were cut to leave room for the other messages. */
    private static final String TOOL_CALLS_TRUNCATED = "traceai.messages.tool_calls_truncated";
    private static final int SHORT_TOOL_TEXT = 1000;
    private static final Set<String> READABLE_IN_A_CALL = Set.of("id", "type", "index", "name");
    private static final Set<String> DETAILS_OF_A_CALL = Set.of("function", "custom");

    private final Tracer tracer;
    private final TraceConfig config;
    private final Gson gson;

    /**
     * Creates a new FITracer with the given OpenTelemetry tracer and configuration.
     * @param tracer the OpenTelemetry tracer
     * @param config the trace configuration
     */
    public FITracer(Tracer tracer, TraceConfig config) {
        this.tracer = tracer;
        this.config = config != null ? config : TraceConfig.builder().build();
        this.gson = new GsonBuilder()
            .serializeNulls()
            .disableHtmlEscaping()
            .create();
    }

    /**
     * Creates a new FITracer with the given OpenTelemetry tracer and default configuration.
     * @param tracer the OpenTelemetry tracer
     */
    public FITracer(Tracer tracer) {
        this(tracer, null);
    }

    /**
     * Starts a new span with the given name and span kind.
     * @param name the span name
     * @param kind the FI span kind
     * @return the started span
     */
    public Span startSpan(String name, FISpanKind kind) {
        SpanBuilder builder = tracer.spanBuilder(name)
            .setSpanKind(SpanKind.INTERNAL);

        Span span = builder.startSpan();
        span.setAttribute(SemanticConventions.FI_SPAN_KIND, kind.getValue());
        span.setAttribute(SemanticConventions.GEN_AI_SPAN_KIND, kind.getValue().toLowerCase());
        applyContextAttributes(span);

        return span;
    }

    /**
     * Starts a new span with the given name, span kind, and parent context.
     * @param name the span name
     * @param kind the FI span kind
     * @param parent the parent context
     * @return the started span
     */
    public Span startSpan(String name, FISpanKind kind, Context parent) {
        return startSpan(name, kind, parent, ContextAttributes.getAttributesFromContext());
    }

    /**
     * Starts a span with an explicit parent and a complete FI attribute snapshot.
     * Unlike the other overloads, this does not inherit the consuming thread's FI attributes.
     * Capture {@link ContextAttributes#getAttributesFromContext()} when scheduling deferred work;
     * an empty snapshot intentionally means no caller identity attributes.
     *
     * @param name the span name
     * @param kind the FI span kind
     * @param parent the parent context
     * @param contextAttributes the caller's complete FI attribute snapshot, not null
     * @return the started span
     */
    public Span startSpan(String name, FISpanKind kind, Context parent, Map<String, String> contextAttributes) {
        java.util.Objects.requireNonNull(contextAttributes, "contextAttributes");
        SpanBuilder builder = tracer.spanBuilder(name)
            .setSpanKind(SpanKind.INTERNAL)
            .setParent(parent);

        Span span = builder.startSpan();
        span.setAttribute(SemanticConventions.FI_SPAN_KIND, kind.getValue());
        span.setAttribute(SemanticConventions.GEN_AI_SPAN_KIND, kind.getValue().toLowerCase());
        contextAttributes.forEach(span::setAttribute);
        return span;
    }

    /**
     * Sets the input value on a span if not configured to hide inputs.
     * @param span the span
     * @param value the input value
     */
    public void setInputValue(Span span, String value) {
        if (!config.isHideInputs() && value != null) {
            setAttribute(span, SemanticConventions.INPUT_VALUE, value); // the message flags redact it too
        }
    }

    /**
     * Sets the output value on a span if not configured to hide outputs.
     * @param span the span
     * @param value the output value
     */
    public void setOutputValue(Span span, String value) {
        if (!config.isHideOutputs() && value != null) {
            setAttribute(span, SemanticConventions.OUTPUT_VALUE, value); // the message flags redact it too
        }
    }

    private boolean hidesAnyContent() {
        return config.isHideInputs() || config.isHideOutputs()
            || config.isHideInputMessages() || config.isHideOutputMessages();
    }

    /**
     * Sets the raw input JSON on a span. Nothing is recorded while any hide setting is on: the raw request
     * can carry content that every one of those settings covers.
     * @param span the span
     * @param value the raw input object (will be serialized to JSON)
     */
    public void setRawInput(Span span, Object value) {
        if (!hidesAnyContent() && value != null) {
            setAttribute(span, SemanticConventions.RAW_INPUT, toJson(value)); // the message flags redact it too
        }
    }

    /**
     * Sets the raw input JSON on a span, omitting oversized payloads with a truncation marker flag.
     * @param span the span
     * @param value the raw input object
     */
    public void setBoundedRawInput(Span span, Object value) {
        if (!hidesAnyContent() && value != null) {
            setBoundedRawJson(span, SemanticConventions.RAW_INPUT, "fi.raw_input_truncated", value);
        }
    }

    /**
     * Sets the raw output JSON on a span. Nothing is recorded while any hide setting is on: a raw response
     * can echo the request, so every one of those settings covers it.
     * @param span the span
     * @param value the raw output object (will be serialized to JSON)
     */
    public void setRawOutput(Span span, Object value) {
        if (!hidesAnyContent() && value != null) {
            setAttribute(span, SemanticConventions.RAW_OUTPUT, toJson(value)); // the message flags redact it too
        }
    }

    /**
     * Sets the raw output JSON on a span, omitting oversized payloads with a truncation marker flag.
     * @param span the span
     * @param value the raw output object
     */
    public void setBoundedRawOutput(Span span, Object value) {
        if (!hidesAnyContent() && value != null) {
            setBoundedRawJson(span, SemanticConventions.RAW_OUTPUT, "fi.raw_output_truncated", value);
        }
    }

    /**
     * Omits oversized raw payloads rather than cutting through their JSON structure.
     * The flag distinguishes a size-limited omission from absent or hidden content.
     */
    private void setBoundedRawJson(Span span, String key, String truncatedKey, Object value) {
        String masked = config.maskAttribute(key, toJson(value));
        if (masked == null) {
            return;
        }
        if (masked.length() > ATTRIBUTE_LIMIT) {
            span.setAttribute(truncatedKey, true);
        } else {
            span.setAttribute(key, truncateIfNeeded(masked));
        }
    }

    /**
     * Sets a string attribute on a span, applying the hide settings to content keys (see
     * {@link ContentKeys}). Use this for any attribute that may carry prompt, response or tool
     * content; keys that are not content are set as given.
     * @param span the span
     * @param key the attribute key
     * @param value the attribute value
     */
    public void setAttribute(Span span, String key, String value) {
        String masked = config.maskAttribute(key, value);
        if (masked != null) {
            span.setAttribute(key, truncateIfNeeded(masked));
        }
    }

    /**
     * Sets a string-array attribute on a span, applying the hide settings to content keys. A masked
     * array is replaced by the single redaction placeholder, as Python does.
     * @param span the span
     * @param key the attribute key
     * @param values the attribute values
     */
    public void setAttribute(Span span, String key, List<String> values) {
        if (key == null || values == null) {
            return;
        }
        switch (ContentKeys.actionFor(key, config)) {
            case OMIT:
                return;
            case REDACT:
                span.setAttribute(key, ContentKeys.REDACTED);
                return;
            default:
                span.setAttribute(AttributeKey.stringArrayKey(key), values);
        }
    }

    /**
     * Sets a long attribute, applying the hide settings to content keys by key like the string
     * setter. A masked value is written as the string placeholder {@link ContentKeys#REDACTED}, or
     * dropped when the key is omitted under the flag. Keys that are not content are set as given.
     * @param span the span
     * @param key the attribute key
     * @param value the attribute value
     */
    public void setAttribute(Span span, String key, long value) {
        writeTyped(span, key, value, AttributeKey.longKey(key));
    }

    /** Sets a double attribute; see {@link #setAttribute(Span, String, long)}. */
    public void setAttribute(Span span, String key, double value) {
        writeTyped(span, key, value, AttributeKey.doubleKey(key));
    }

    /** Sets a boolean attribute; see {@link #setAttribute(Span, String, long)}. */
    public void setAttribute(Span span, String key, boolean value) {
        writeTyped(span, key, value, AttributeKey.booleanKey(key));
    }

    /** Sets a long-array attribute; see {@link #setAttribute(Span, String, long)}. */
    public void setAttribute(Span span, String key, long[] values) {
        if (values == null) return;
        List<Long> list = new java.util.ArrayList<>(values.length);
        for (long v : values) list.add(v);
        writeTyped(span, key, list, AttributeKey.longArrayKey(key));
    }

    /** Sets a double-array attribute; see {@link #setAttribute(Span, String, long)}. */
    public void setAttribute(Span span, String key, double[] values) {
        if (values == null) return;
        List<Double> list = new java.util.ArrayList<>(values.length);
        for (double v : values) list.add(v);
        writeTyped(span, key, list, AttributeKey.doubleArrayKey(key));
    }

    /** Sets a boolean-array attribute; see {@link #setAttribute(Span, String, long)}. */
    public void setAttribute(Span span, String key, boolean[] values) {
        if (values == null) return;
        List<Boolean> list = new java.util.ArrayList<>(values.length);
        for (boolean v : values) list.add(v);
        writeTyped(span, key, list, AttributeKey.booleanArrayKey(key));
    }

    private <T> void writeTyped(Span span, String key, T value, AttributeKey<T> typedKey) {
        if (key == null) return;
        Object masked = config.maskTypedAttribute(key, value);
        if (masked == null) return;
        if (masked == value) {
            span.setAttribute(typedKey, value);
        } else {
            span.setAttribute(key, ContentKeys.REDACTED);
        }
    }

    /**
     * Sets token count attributes on a span.
     * @param span the span
     * @param prompt the prompt token count
     * @param completion the completion token count
     * @param total the total token count
     */
    public void setTokenCounts(Span span, int prompt, int completion, int total) {
        span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_PROMPT, prompt);
        span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_COMPLETION, completion);
        span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_TOTAL, total);
    }

    /**
     * Sets token count attributes on a span using long values.
     * @param span the span
     * @param prompt the prompt token count
     * @param completion the completion token count
     * @param total the total token count
     */
    public void setTokenCounts(Span span, long prompt, long completion, long total) {
        span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_PROMPT, prompt);
        span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_COMPLETION, completion);
        span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_TOTAL, total);
    }

    /**
     * Sets input messages on a span as a JSON blob.
     * Each message should be a Map with "role" and "content" keys, and may hold "tool_calls"
     * and "tool_call_id" in the shape of the OpenAI chat API.
     * @param span the span
     * @param messages the list of message maps
     */
    public void setInputMessages(Span span, List<? extends Map<String, ?>> messages) {
        if (!config.isHideInputs() && !config.isHideInputMessages() && messages != null && !messages.isEmpty()) {
            span.setAttribute(SemanticConventions.LLM_INPUT_MESSAGES,
                truncateIfNeeded(boundedMessagesJson(span, messages)));
        }
    }

    /**
     * Sets output messages on a span as a JSON blob.
     * Each message should be a Map with "role" and "content" keys, and may hold "tool_calls"
     * in the shape of the OpenAI chat API; see {@link #toolCallMessage}.
     * @param span the span
     * @param messages the list of message maps
     */
    public void setOutputMessages(Span span, List<? extends Map<String, ?>> messages) {
        if (!config.isHideOutputs() && !config.isHideOutputMessages() && messages != null && !messages.isEmpty()) {
            span.setAttribute(SemanticConventions.LLM_OUTPUT_MESSAGES,
                truncateIfNeeded(boundedMessagesJson(span, messages)));
        }
    }

    /**
     * Creates a message map with role and content.
     * Convenience helper for building message lists.
     * @param role the message role
     * @param content the message content
     * @return a map with role and content entries
     */
    public static Map<String, String> message(String role, String content) {
        Map<String, String> msg = new LinkedHashMap<>();
        msg.put("role", role);
        if (content != null) {
            msg.put("content", content);
        }
        return msg;
    }

    /**
     * Creates a message map for a model turn that calls tools.
     * @param role the message role
     * @param content the message text, or null when the turn has none
     * @param toolCalls the calls, built with {@link #toolCall}; when empty the message has no "tool_calls"
     * @return a map for {@link #setInputMessages} or {@link #setOutputMessages}
     */
    public static Map<String, Object> toolCallMessage(String role, String content, List<Map<String, Object>> toolCalls) {
        Map<String, Object> msg = new LinkedHashMap<>(message(role, content));
        if (!toolCalls.isEmpty()) {
            msg.put("tool_calls", toolCalls);
        }
        return msg;
    }

    /**
     * Sets the message as the only output message, and its text as the output value. The output
     * value of a message without text is its tool calls.
     * @param span the span
     * @param message a map from {@link #toolCallMessage}
     */
    public void setOutputMessage(Span span, Map<String, Object> message) {
        Object text = message.get("content");
        boolean hasText = text != null && !text.toString().isEmpty();
        setOutputValue(span, hasText || !message.containsKey("tool_calls")
            ? (String) text : toolCallsJson(message.get("tool_calls")));
        setOutputMessages(span, List.of(message));
    }

    /**
     * Tool calls as JSON text. While any content hide setting is on, only the id, type and name of each
     * call are readable, whatever the kind of the call.
     * @param toolCalls the "tool_calls" of a message, as maps or JSON elements
     * @return the JSON text
     */
    public String toolCallsJson(Object toolCalls) {
        return gson.toJson(hidesAnyContent() ? maskedToolCalls(gson.toJsonTree(toolCalls)) : toolCalls);
    }

    private static JsonElement maskedToolCalls(JsonElement calls) {
        if (!calls.isJsonArray()) {
            return new JsonPrimitive(ContentKeys.REDACTED);
        }
        JsonArray masked = new JsonArray();
        for (JsonElement call : calls.getAsJsonArray()) {
            masked.add(maskedToolCall(call, true));
        }
        return masked;
    }

    private static JsonElement maskedToolCall(JsonElement value, boolean call) {
        if (!value.isJsonObject()) {
            return new JsonPrimitive(ContentKeys.REDACTED);
        }
        JsonObject masked = new JsonObject();
        for (Map.Entry<String, JsonElement> field : value.getAsJsonObject().entrySet()) {
            boolean details = call && DETAILS_OF_A_CALL.contains(field.getKey());
            boolean readable = READABLE_IN_A_CALL.contains(field.getKey()) && !field.getValue().isJsonArray()
                && !field.getValue().isJsonObject();
            masked.add(field.getKey(), readable ? field.getValue()
                : details ? maskedToolCall(field.getValue(), false) : new JsonPrimitive(ContentKeys.REDACTED));
        }
        return masked;
    }

    private Map<String, ?> withToolCalls(Map<String, ?> message, UnaryOperator<JsonElement> change) {
        Object calls = message == null ? null : message.get("tool_calls");
        if (calls == null) {
            return message;
        }
        Map<String, Object> changed = new LinkedHashMap<>(message);
        changed.put("tool_calls", change.apply(gson.toJsonTree(calls)));
        return changed;
    }

    /** Copies the value with every long text in it cut, so that a large call leaves room for the other messages. */
    private static JsonElement shortened(JsonElement value) {
        if (value.isJsonArray()) {
            JsonArray result = new JsonArray();
            value.getAsJsonArray().forEach(item -> result.add(shortened(item)));
            return result;
        }
        if (value.isJsonObject()) {
            JsonObject result = new JsonObject();
            value.getAsJsonObject().entrySet().forEach(field -> result.add(field.getKey(), shortened(field.getValue())));
            return result;
        }
        if (value.isJsonPrimitive() && value.getAsJsonPrimitive().isString()
                && value.getAsString().length() > SHORT_TOOL_TEXT) {
            return new JsonPrimitive(prefix(value.getAsString(), SHORT_TOOL_TEXT) + TRUNCATION_MARKER);
        }
        return value;
    }

    /**
     * Creates one entry of a message's "tool_calls".
     * @param id the provider's call id, or null when it has none
     * @param name the tool name
     * @param arguments the arguments as JSON text
     * @return a map in the shape of the OpenAI chat API
     */
    public static Map<String, Object> toolCall(String id, String name, String arguments) {
        Map<String, Object> function = new LinkedHashMap<>();
        function.put("name", name);
        function.put("arguments", arguments);
        Map<String, Object> call = new LinkedHashMap<>();
        if (id != null) {
            call.put("id", id);
        }
        call.put("type", "function");
        call.put("function", function);
        return call;
    }

    /**
     * Sets error information on a span.
     * @param span the span
     * @param error the error
     */
    public void setError(Span span, Throwable error) {
        setError(span, error, config.isHideErrorDetails());
    }

    /**
     * Records a failure of a call whose content is recorded: the exception message and stack trace may hold the call's
     * arguments or result, so any content hide setting (hideInputs, hideOutputs, hideInputMessages, hideOutputMessages)
     * withholds them, as {@code hideErrorDetails} does, matching the zero-code agent.
     * @param span the span
     * @param error the error
     */
    public void setContentError(Span span, Throwable error) {
        setError(span, error, config.isHideErrorDetails() || hidesAnyContent());
    }

    private void setError(Span span, Throwable error, boolean hideDetails) {
        span.setAttribute(SemanticConventions.ERROR_TYPE, error.getClass().getName());
        if (hideDetails) {
            span.setStatus(StatusCode.ERROR);
            span.addEvent("exception", Attributes.of(
                AttributeKey.stringKey("exception.type"), error.getClass().getName()));
        } else {
            span.setStatus(StatusCode.ERROR, error.getMessage());
            span.recordException(error);
            span.setAttribute(SemanticConventions.ERROR_MESSAGE, error.getMessage());
        }
    }

    /**
     * Executes an operation within a traced span.
     * @param name the span name
     * @param kind the span kind
     * @param operation the operation to execute
     * @param <T> the return type
     * @return the operation result
     */
    public <T> T trace(String name, FISpanKind kind, Supplier<T> operation) {
        Span span = startSpan(name, kind);
        try (Scope scope = span.makeCurrent()) {
            T result = operation.get();
            span.setStatus(StatusCode.OK);
            return result;
        } catch (Exception e) {
            setError(span, e);
            throw e;
        } finally {
            span.end();
        }
    }

    /**
     * Executes an operation within a traced span (no return value).
     * @param name the span name
     * @param kind the span kind
     * @param operation the operation to execute
     */
    public void trace(String name, FISpanKind kind, Runnable operation) {
        Span span = startSpan(name, kind);
        try (Scope scope = span.makeCurrent()) {
            operation.run();
            span.setStatus(StatusCode.OK);
        } catch (Exception e) {
            setError(span, e);
            throw e;
        } finally {
            span.end();
        }
    }

    /**
     * Converts an object to JSON string.
     * @param obj the object to serialize
     * @return the JSON string
     */
    public String toJson(Object obj) {
        if (obj == null) {
            return null;
        }
        if (obj instanceof String) {
            return (String) obj;
        }
        try {
            return gson.toJson(obj);
        } catch (Exception e) {
            // Some SDK classes (e.g., Azure SDK) have conflicting field names in their
            // class hierarchy that cause Gson serialization to fail. Fall back to toString().
            return obj.toString();
        }
    }

    /**
     * Gets the underlying OpenTelemetry tracer.
     * @return the tracer
     */
    public Tracer getTracer() {
        return tracer;
    }

    /**
     * Gets the trace configuration.
     * @return the configuration
     */
    public TraceConfig getConfig() {
        return config;
    }

    /**
     * Truncates a string if it exceeds the maximum length.
     * @param value the value to potentially truncate
     * @return the potentially truncated value
     */
    private String truncateIfNeeded(String value) {
        // Known secrets are replaced in the whole value before it is cut.
        return ai.traceai.privacy.KnownSecrets.cap(value, ATTRIBUTE_LIMIT); // OpenTelemetry attribute value limit
    }

    /** The messages with their tool calls as they may be recorded: masked by the hide settings, cut when too large. */
    private List<Map<String, ?>> withBoundedToolCalls(Span span, List<? extends Map<String, ?>> messages) {
        List<Map<String, ?>> result = new ArrayList<>(messages);
        if (messages.stream().noneMatch(message -> message != null && message.get("tool_calls") != null)) {
            return result;
        }
        if (hidesAnyContent()) {
            result.replaceAll(message -> withToolCalls(message, FITracer::maskedToolCalls));
        }
        long size = 1;
        for (Map<String, ?> message : result) {
            size += gson.toJson(message).length() + 1;
        }
        if (size > ATTRIBUTE_LIMIT) {
            result.replaceAll(message -> withToolCalls(message, FITracer::shortened));
            span.setAttribute(TOOL_CALLS_TRUNCATED, true);
        }
        return result;
    }

    /** Leaves the tool calls out of a message that would not fit even with an empty text. */
    private Map<String, ?> withoutOversizedToolCalls(Map<String, ?> message, int budget) {
        if (message == null || message.get("tool_calls") == null) {
            return message;
        }
        Map<String, Object> envelope = new LinkedHashMap<>(message);
        envelope.computeIfPresent("content", (key, content) -> TRUNCATION_MARKER);
        if (gson.toJson(envelope).length() <= budget) {
            return message;
        }
        Map<String, Object> text = new LinkedHashMap<>(message);
        text.remove("tool_calls");
        return text;
    }

    /**
     * Keeps a prefix of messages, shortening the last content to fit its JSON envelope.
     * Counts serialized characters (including escaping), never cuts JSON, and never mutates callers.
     */
    private String boundedMessagesJson(Span span, List<? extends Map<String, ?>> messages) {
        StringBuilder json = new StringBuilder("[");
        for (Map<String, ?> original : withBoundedToolCalls(span, messages)) {
            int separator = json.length() > 1 ? 1 : 0;
            int budget = ATTRIBUTE_LIMIT - json.length() - separator - 1; // closing bracket
            Map<String, ?> message = withoutOversizedToolCalls(original, budget);
            String encoded = gson.toJson(message);
            boolean truncated = encoded.length() > budget;
            if (truncated) {
                if (message == null || !(message.get("content") instanceof String)) break;
                Map<String, Object> bounded = new LinkedHashMap<>(message);
                String content = (String) message.get("content");
                bounded.put("content", TRUNCATION_MARKER);
                encoded = gson.toJson(bounded);
                if (encoded.length() > budget) break; // even the envelope cannot fit
                int low = 0;
                int high = Math.min(content.length(), budget);
                while (low < high) {
                    int mid = low + (high - low + 1) / 2;
                    bounded.put("content", prefix(content, mid) + TRUNCATION_MARKER);
                    String candidate = gson.toJson(bounded);
                    if (candidate.length() <= budget) {
                        low = mid;
                        encoded = candidate;
                    } else {
                        high = mid - 1;
                    }
                }
            }
            if (separator > 0) json.append(',');
            json.append(encoded);
            if (truncated) break;
        }
        return json.append(']').toString();
    }

    private static String prefix(String value, int length) {
        if (length > 0 && length < value.length()
                && Character.isHighSurrogate(value.charAt(length - 1))
                && Character.isLowSurrogate(value.charAt(length))) {
            length--;
        }
        return value.substring(0, length);
    }

    /**
     * Applies thread-local context attributes (session, user, metadata, tags) to a span.
     * @param span the span to apply attributes to
     */
    private void applyContextAttributes(Span span) {
        for (Map.Entry<String, String> entry : ContextAttributes.getAttributesFromContext().entrySet()) {
            span.setAttribute(entry.getKey(), entry.getValue());
        }
    }
}
