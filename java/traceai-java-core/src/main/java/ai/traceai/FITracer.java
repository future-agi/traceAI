package ai.traceai;

import ai.traceai.privacy.CredentialText;
import ai.traceai.privacy.ErrorEvents;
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
    /** Message texts are not cut below this length to make room for later messages. */
    private static final int SHORTEST_TEXT = 200;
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
        JsonElement result = change.apply(gson.toJsonTree(calls));
        if (result == null) {
            changed.remove("tool_calls");
        } else {
            changed.put("tool_calls", result);
        }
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
        setError(span, error, config.isHideErrorDetails(), true);
    }

    /**
     * Records a failure of a call whose content is recorded, as the zero-code agent does: the type and the message of the exception.
     * The stack trace is left out, because it repeats the messages of all causes. The message may hold the call's arguments or
     * result, so it is withheld while {@link #hidesErrorText()}.
     * @param span the span
     * @param error the error
     */
    public void setContentError(Span span, Throwable error) {
        setError(span, error, hidesErrorText(), false);
    }

    /**
     * Whether the text of a failed call is withheld: by {@code hideErrorDetails} and by any content hide setting (hideInputs,
     * hideOutputs, hideInputMessages, hideOutputMessages), as in the zero-code agent.
     */
    public boolean hidesErrorText() {
        return config.isHideErrorDetails() || hidesAnyContent();
    }

    private void setError(Span span, Throwable error, boolean hideDetails, boolean stackTrace) {
        if (!span.isRecording()) return;
        span.setAttribute(SemanticConventions.ERROR_TYPE, error.getClass().getName());
        if (hideDetails) {
            span.setStatus(StatusCode.ERROR);
            span.addEvent("exception", Attributes.of(
                AttributeKey.stringKey("exception.type"), error.getClass().getName()));
        } else {
            String message = CredentialText.replace(error.getMessage());
            span.setStatus(StatusCode.ERROR, message);
            if (stackTrace) {
                ErrorEvents.record(span, error, Attributes.empty());
            } else {
                span.addEvent("exception", Attributes.builder().put("exception.type", error.getClass().getName())
                    .put("exception.message", message).build());
            }
            span.setAttribute(SemanticConventions.ERROR_MESSAGE, message);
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

    /**
     * The messages as JSON within the attribute limit; the hide settings mask their tool calls. Tool calls never cost a message
     * its place: they get the room that the texts leave. When the texts alone are too large, long ones are cut to one length, so
     * that the later messages are kept. Counts serialized characters, never cuts JSON, and never mutates callers.
     */
    private String boundedMessagesJson(Span span, List<? extends Map<String, ?>> messages) {
        List<Map<String, ?>> recorded = new ArrayList<>(messages);
        if (hidesAnyContent()) {
            recorded.replaceAll(message -> withToolCalls(message, FITracer::maskedToolCalls));
        }
        String whole = wholeJson(recorded);
        if (whole != null) {
            return whole;
        }
        List<Map<String, ?>> texts = new ArrayList<>(recorded);
        texts.replaceAll(message -> withToolCalls(message, calls -> null));
        List<JsonElement> calls = new ArrayList<>();
        long shortCalls = 0;
        for (Map<String, ?> message : recorded) {
            JsonElement tree = message == null || message.get("tool_calls") == null ? null : gson.toJsonTree(message.get("tool_calls"));
            calls.add(tree);
            shortCalls += tree == null ? 0 : callsSize(shortened(tree));
        }
        TextSizes sizes = new TextSizes(texts);
        int length = Integer.MAX_VALUE;
        if (sizes.total(length) > ATTRIBUTE_LIMIT) {
            // The texts are cut in any case, so the tool calls may have a part of the room.
            length = sizes.longestThatFits((int) (ATTRIBUTE_LIMIT - Math.min(ATTRIBUTE_LIMIT / 4, shortCalls)));
            if (length < 0) {
                length = sizes.longestThatFits(ATTRIBUTE_LIMIT);
            }
        }
        if (length < 0) {
            if (shortCalls > 0) {
                span.setAttribute(TOOL_CALLS_TRUNCATED, true);
            }
            return firstMessagesJson(texts);
        }
        if (fitToolCalls(calls, ATTRIBUTE_LIMIT - sizes.total(length))) {
            span.setAttribute(TOOL_CALLS_TRUNCATED, true);
        }
        List<Map<String, ?>> fitting = new ArrayList<>();
        for (int i = 0; i < recorded.size(); i++) {
            JsonElement kept = calls.get(i);
            Map<String, ?> message = withToolCalls(recorded.get(i), ignored -> kept);
            if (message != null && message.get("content") instanceof String content && content.length() > length) {
                Map<String, Object> cut = new LinkedHashMap<>(message);
                cut.put("content", cutText(content, length));
                message = cut;
            }
            fitting.add(message);
        }
        return gson.toJson(fitting);
    }

    /** The JSON of all messages as they are, or null when it is over the limit. */
    private String wholeJson(List<Map<String, ?>> messages) {
        StringBuilder json = new StringBuilder("[");
        for (Map<String, ?> message : messages) {
            if (message != null && message.get("content") instanceof String content && content.length() > ATTRIBUTE_LIMIT) {
                return null;
            }
            json.append(json.length() > 1 ? "," : "").append(gson.toJson(message));
            if (json.length() >= ATTRIBUTE_LIMIT) {
                return null;
            }
        }
        return json.append(']').toString();
    }

    /** The room that "tool_calls" takes in a message. */
    private int callsSize(JsonElement calls) {
        return gson.toJson(calls).length() + ",\"tool_calls\":".length();
    }

    /**
     * Cuts the tool calls until they fit: first their long texts, then all but id and name, then the calls themselves. Each step
     * begins with the oldest message and ends as soon as the rest fits.
     * @return true when something was cut
     */
    private boolean fitToolCalls(List<JsonElement> calls, long room) {
        int[] sizes = new int[calls.size()];
        long total = 0;
        for (int i = 0; i < sizes.length; i++) {
            sizes[i] = calls.get(i) == null ? 0 : callsSize(calls.get(i));
            total += sizes[i];
        }
        boolean cut = false;
        for (UnaryOperator<JsonElement> step : List.<UnaryOperator<JsonElement>>of(FITracer::shortened, FITracer::namesOnly, dropped -> null)) {
            for (int i = 0; i < sizes.length && total > room; i++) {
                if (calls.get(i) == null) {
                    continue;
                }
                JsonElement smaller = step.apply(calls.get(i));
                int size = smaller == null ? 0 : callsSize(smaller);
                if (size < sizes[i]) {
                    total += size - sizes[i];
                    calls.set(i, smaller);
                    sizes[i] = size;
                    cut = true;
                }
            }
        }
        return cut;
    }

    /** The calls with their id, type and name only. */
    private static JsonElement namesOnly(JsonElement value) {
        if (value.isJsonArray()) {
            JsonArray result = new JsonArray();
            value.getAsJsonArray().forEach(call -> result.add(namesOnly(call)));
            return result;
        }
        if (!value.isJsonObject()) {
            return new JsonPrimitive(TRUNCATION_MARKER);
        }
        JsonObject result = new JsonObject();
        for (Map.Entry<String, JsonElement> field : value.getAsJsonObject().entrySet()) {
            if (READABLE_IN_A_CALL.contains(field.getKey()) && !field.getValue().isJsonArray() && !field.getValue().isJsonObject()) {
                result.add(field.getKey(), field.getValue());
            } else if (DETAILS_OF_A_CALL.contains(field.getKey()) && field.getValue().isJsonObject()) {
                result.add(field.getKey(), namesOnly(field.getValue()));
            }
        }
        return result;
    }

    private static String cutText(String text, int length) {
        return text.length() <= length + TRUNCATION_MARKER.length() ? text : prefix(text, length) + TRUNCATION_MARKER;
    }

    /** The JSON size of a list of messages when every text is cut to a given length. */
    private final class TextSizes {
        private final List<String> contents = new ArrayList<>();
        private long rest = 1; // the brackets and commas, and everything but the texts

        TextSizes(List<Map<String, ?>> messages) {
            for (Map<String, ?> message : messages) {
                if (message != null && message.get("content") instanceof String content) {
                    Map<String, Object> envelope = new LinkedHashMap<>(message);
                    envelope.put("content", "");
                    rest += gson.toJson(envelope).length() - 1; // without the two quotes, with a comma
                    contents.add(content);
                } else {
                    rest += gson.toJson(message).length() + 1;
                }
            }
        }

        long total(int length) {
            long total = rest;
            for (String content : contents) {
                String cut = length > ATTRIBUTE_LIMIT ? content : cutText(content, length);
                total += cut.length() > 2 * ATTRIBUTE_LIMIT ? cut.length() : gson.toJson(cut).length();
            }
            return total;
        }

        /** The longest text length with which the list fits, or -1 when texts of {@link #SHORTEST_TEXT} are too long. */
        int longestThatFits(int limit) {
            if (total(SHORTEST_TEXT) > limit) {
                return -1;
            }
            int low = SHORTEST_TEXT;
            int high = ATTRIBUTE_LIMIT;
            while (low < high) {
                int mid = low + (high - low + 1) / 2;
                if (total(mid) <= limit) {
                    low = mid;
                } else {
                    high = mid - 1;
                }
            }
            return low;
        }
    }

    /** Keeps the first messages, shortening the last content to fit its JSON envelope. */
    private String firstMessagesJson(List<? extends Map<String, ?>> messages) {
        StringBuilder json = new StringBuilder("[");
        for (Map<String, ?> message : messages) {
            int separator = json.length() > 1 ? 1 : 0;
            int budget = ATTRIBUTE_LIMIT - json.length() - separator - 1; // closing bracket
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
