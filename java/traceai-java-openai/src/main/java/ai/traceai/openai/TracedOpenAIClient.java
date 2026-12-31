package ai.traceai.openai;

import ai.traceai.*;
import com.google.gson.JsonElement;
import com.openai.client.OpenAIClient;
import com.openai.models.*;
import com.openai.core.http.StreamResponse;
import io.opentelemetry.context.Context;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Scope;

import java.util.ArrayList;
import java.util.List;

/**
 * Legacy facade for OpenAI Java 0.8 chat completions and embeddings.
 * New integrations should use {@link TracingHttpClient} with the SDK's native services; this
 * facade retains its original model types and method descriptors for existing customers.
 *
 * <p>Usage:</p>
 * <pre>
 * // existingClient and params use the OpenAI Java 0.8 API.
 * TracedOpenAIClient traced = new TracedOpenAIClient(existingClient);
 * ChatCompletion response = traced.createChatCompletion(params);
 * </pre>
 */
public class TracedOpenAIClient {

    private final OpenAIClient client;
    private final FITracer tracer;

    public TracedOpenAIClient(OpenAIClient client, FITracer tracer) {
        this.client = client;
        this.tracer = tracer;
    }

    public TracedOpenAIClient(OpenAIClient client) {
        this(client, TraceAI.getTracer());
    }

    /**
     * Creates a chat completion with tracing.
     */
    public ChatCompletion createChatCompletion(ChatCompletionCreateParams params) {
        Span span = tracer.startSpan("OpenAI Chat Completion", FISpanKind.LLM);

        try (Scope scope = Context.current().with(span).with(OpenAITrace.LEGACY, true).makeCurrent()) {
            LegacyOpenAITrace.request(tracer, span, params, false);

            // Execute request
            ChatCompletion result = client.chat().completions().create(params);

            // Set response model
            if (result.model() != null) {
                span.setAttribute(SemanticConventions.LLM_RESPONSE_MODEL, result.model());
            }

            // Set response ID
            if (result.id() != null) {
                span.setAttribute(SemanticConventions.LLM_RESPONSE_ID, result.id());
            }

            // Capture output messages as JSON blob
            if (result.choices() != null && !result.choices().isEmpty()) {
                List<ChatCompletionMessage> messages = new ArrayList<>();
                for (ChatCompletion.Choice choice : result.choices()) {
                    if (choice.message() != null) {
                        messages.add(choice.message());
                        if (choice.finishReason() != null) {
                            span.setAttribute(SemanticConventions.LLM_RESPONSE_FINISH_REASON,
                                choice.finishReason().toString());
                        }
                    }
                }
                JsonElement json = LegacyOpenAITrace.wireJson(span, messages);
                if (json != null) LegacyOpenAITrace.outputMessages(tracer, span, OpenAITrace.messages(json));
            }

            // Token usage — usage() returns Optional<CompletionUsage>
            result.usage().ifPresent(usage -> LegacyOpenAITrace.usage(tracer, span, usage));

            LegacyOpenAITrace.output(tracer, span, result);
            span.setStatus(StatusCode.OK);
            return result;

        } catch (Exception e) {
            tracer.setError(span, e);
            throw e;
        } finally {
            span.end();
        }
    }

    /**
     * Creates an embedding with tracing.
     */
    public CreateEmbeddingResponse createEmbedding(EmbeddingCreateParams params) {
        Span span = tracer.startSpan("OpenAI Embedding", FISpanKind.EMBEDDING);

        try (Scope scope = Context.current().with(span).with(OpenAITrace.LEGACY, true).makeCurrent()) {
            span.setAttribute(SemanticConventions.LLM_PROVIDER, "openai");
            span.setAttribute(SemanticConventions.LLM_REQUEST_MODEL, params.model().toString());
            span.setAttribute(SemanticConventions.EMBEDDING_MODEL_NAME, params.model().toString());
            span.setAttribute(SemanticConventions.GEN_AI_OPERATION_NAME, "embeddings");

            LegacyOpenAITrace.input(tracer, span, params);

            CreateEmbeddingResponse result = client.embeddings().create(params);

            if (result.data() != null) {
                span.setAttribute(SemanticConventions.EMBEDDING_VECTOR_COUNT, (long) result.data().size());
                if (!result.data().isEmpty()) {
                    span.setAttribute(
                        SemanticConventions.EMBEDDING_DIMENSIONS,
                        (long) result.data().get(0).embedding().size()
                    );
                }
            }

            if (result.usage() != null) {
                span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_PROMPT,
                    result.usage().promptTokens());
                span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_TOTAL,
                    result.usage().totalTokens());
            }

            LegacyOpenAITrace.output(tracer, span, result);
            span.setStatus(StatusCode.OK);
            return result;

        } catch (Exception e) {
            tracer.setError(span, e);
            throw e;
        } finally {
            span.end();
        }
    }

    /**
     * Returns a lazy, single-use iterable. Complete iteration closes the response.
     * @deprecated Use {@link #streamChatCompletionResponse} in try-with-resources so breaking out
     *     of iteration also closes the response. The return type is retained for binary compatibility.
     */
    @Deprecated
    public Iterable<ChatCompletionChunk> streamChatCompletion(ChatCompletionCreateParams params) throws Exception {
        return (LegacyChatStream) streamChatCompletionResponse(params);
    }

    /**
     * Creates a lazy, closeable streaming response for the legacy OpenAI Java 0.8 API.
     * Always close it, including when taking only the first chunk or cancelling generation.
     * For current SDK clients, install {@link TracingHttpClient} and use the SDK's own stream API.
     * @param params the chat completion request
     * @return the response, owned by the caller
     */
    public StreamResponse<ChatCompletionChunk> streamChatCompletionResponse(ChatCompletionCreateParams params) {
        Span span = tracer.startSpan("OpenAI Chat Completion (Stream)", FISpanKind.LLM);
        try (Scope scope = Context.current().with(span).with(OpenAITrace.LEGACY, true).makeCurrent()) {
            LegacyOpenAITrace.request(tracer, span, params, true);
            return new LegacyChatStream(client.chat().completions().createStreaming(params), span, tracer);
        } catch (Throwable error) {
            tracer.setError(span, error);
            span.end();
            throw OpenAITrace.propagate(error);
        }
    }

    public OpenAIClient unwrap() {
        return client;
    }
}
