package ai.traceai.googlegenai;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import ai.traceai.SemanticConventions;
import ai.traceai.TraceAI;
import com.google.genai.Chat;
import com.google.genai.Client;
import com.google.genai.ResponseStream;
import com.google.genai.types.Content;
import com.google.genai.types.CountTokensConfig;
import com.google.genai.types.CountTokensResponse;
import com.google.genai.types.EmbedContentConfig;
import com.google.genai.types.EmbedContentResponse;
import com.google.genai.types.GenerateContentConfig;
import com.google.genai.types.GenerateContentResponse;
import io.opentelemetry.context.Scope;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.function.BiConsumer;
import java.util.function.Supplier;

/**
 * Traces calls made through this facade on Google GenAI SDK 1.1.0 and later.
 * Supports generation (sync, async, streaming), embeddings, token counting and
 * synchronous chat. The supplied client retains its configuration and ownership.
 * Direct calls to the original client or {@link #unwrap()} are not instrumented.
 *
 * <p>Configure tools, system instructions and structured outputs with the SDK's
 * GenerateContentConfig. Close streams with try-with-resources, including early exits.
 * One span represents one logical SDK call, not each automatic function-call round.
 * Token counts come from the returned SDK response; the SDK does not expose usage
 * from earlier automatic function-calling rounds, so these are not whole-call totals.</p>
 *
 * <p>{@code generateContent}, {@code countTokens} and {@link TracedChat#sendMessage(String)} without a
 * config throw a {@link RuntimeException} with the SDK's exception as its cause. The other methods throw
 * the SDK's exception.</p>
 *
 * <p>Async generation with callable tools runs the SDK's synchronous tool loop on
 * the common pool to propagate context through tool execution. Other async calls
 * use the SDK's async API. Cancellation ends tracing but does not guarantee that
 * in-flight SDK work or tools stop.</p>
 */
public class TracedGenerativeModel {
    private final Client client;
    private final FITracer tracer;
    private final String modelName;

    public TracedGenerativeModel(Client client, FITracer tracer, String modelName) {
        this.client = client;
        this.tracer = tracer;
        this.modelName = modelName;
    }

    public TracedGenerativeModel(Client client, String modelName) {
        this(client, TraceAI.getTracer(), modelName);
    }

    public GenerateContentResponse generateContent(String prompt) {
        return orFail("Google GenAI generate content failed", () -> generateContent(prompt, null));
    }

    public GenerateContentResponse generateContent(String prompt, GenerateContentConfig config) {
        return sync(generation(prompt, config), () -> client.models.generateContent(modelName, prompt, config),
            (op, response) -> op.response(response, false));
    }

    public GenerateContentResponse generateContent(List<Content> contents) {
        return orFail("Google GenAI generate content failed", () -> generateContent(contents, null));
    }

    public GenerateContentResponse generateContent(List<Content> contents, GenerateContentConfig config) {
        return sync(generation(contents, config), () -> client.models.generateContent(modelName, contents, config),
            (op, response) -> op.response(response, false));
    }

    public CompletableFuture<GenerateContentResponse> generateContentAsync(String prompt, GenerateContentConfig config) {
        return asyncGeneration(generation(prompt, config), config,
            () -> client.async.models.generateContent(modelName, prompt, config),
            () -> client.models.generateContent(modelName, prompt, config));
    }

    public CompletableFuture<GenerateContentResponse> generateContentAsync(List<Content> contents, GenerateContentConfig config) {
        return asyncGeneration(generation(contents, config), config,
            () -> client.async.models.generateContent(modelName, contents, config),
            () -> client.models.generateContent(modelName, contents, config));
    }

    public TracedResponseStream generateContentStream(String prompt, GenerateContentConfig config) {
        return stream(generation(prompt, config), () -> client.models.generateContentStream(modelName, prompt, config));
    }

    public TracedResponseStream generateContentStream(List<Content> contents, GenerateContentConfig config) {
        return stream(generation(contents, config), () -> client.models.generateContentStream(modelName, contents, config));
    }

    public CompletableFuture<TracedResponseStream> generateContentStreamAsync(String prompt, GenerateContentConfig config) {
        return asyncStream(generation(prompt, config), () -> client.async.models.generateContentStream(modelName, prompt, config));
    }

    public CompletableFuture<TracedResponseStream> generateContentStreamAsync(List<Content> contents, GenerateContentConfig config) {
        return asyncStream(generation(contents, config), () -> client.async.models.generateContentStream(modelName, contents, config));
    }

    public EmbedContentResponse embedContent(String text, EmbedContentConfig config) {
        return sync(embedding(text), () -> client.models.embedContent(modelName, text, config), GenAiOperation::embeddings);
    }

    public EmbedContentResponse embedContent(List<String> texts, EmbedContentConfig config) {
        return sync(embedding(texts), () -> client.models.embedContent(modelName, texts, config), GenAiOperation::embeddings);
    }

    public CompletableFuture<EmbedContentResponse> embedContentAsync(String text, EmbedContentConfig config) {
        return async(embedding(text), () -> client.async.models.embedContent(modelName, text, config), GenAiOperation::embeddings);
    }

    public CompletableFuture<EmbedContentResponse> embedContentAsync(List<String> texts, EmbedContentConfig config) {
        return async(embedding(texts), () -> client.async.models.embedContent(modelName, texts, config), GenAiOperation::embeddings);
    }

    public CountTokensResponse countTokens(String prompt) {
        return orFail("Google GenAI count tokens failed", () -> countTokens(prompt, null));
    }

    public CountTokensResponse countTokens(String prompt, CountTokensConfig config) {
        GenAiOperation operation = new GenAiOperation(tracer, "Count Tokens", modelName, FISpanKind.LLM, prompt, null);
        // Token counting has its own provider name, which saved filters use.
        operation.span.setAttribute(SemanticConventions.LLM_PROVIDER, "google-genai");
        return sync(operation, () -> client.models.countTokens(modelName, prompt, config), (op, response) ->
                response.totalTokens().ifPresent(total -> op.span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_TOTAL, total.longValue())));
    }

    public TracedChat startChat() {
        return startChat(null);
    }

    public TracedChat startChat(GenerateContentConfig config) {
        return new TracedChat(client.chats.create(modelName, config), tracer, modelName, config);
    }

    /** Returns the original, uninstrumented client. Calls through it do not create facade spans. */
    public Client unwrap() {
        return client;
    }

    public String getModelName() {
        return modelName;
    }

    private GenAiOperation generation(Object input, GenerateContentConfig config) {
        return new GenAiOperation(tracer, "Generate Content", modelName, FISpanKind.LLM, input, config);
    }

    private GenAiOperation embedding(Object input) {
        return new GenAiOperation(tracer, "Embed Content", modelName, FISpanKind.EMBEDDING, input, null);
    }

    /** The error the methods without a config have always thrown. The span keeps the SDK's exception. */
    private static <T> T orFail(String message, Supplier<T> call) {
        try {
            return call.get();
        } catch (Exception e) {
            throw new RuntimeException(message, e);
        }
    }

    private static <T> T sync(GenAiOperation op, Supplier<T> call, BiConsumer<GenAiOperation, T> capture) {
        try (Scope ignored = op.context.makeCurrent()) {
            T response = call.get();
            GenAiOperation.safely(() -> capture.accept(op, response));
            op.finish(null, false, false);
            return response;
        } catch (RuntimeException | Error error) {
            op.finish(error, false, false);
            throw error;
        }
    }

    private static TracedResponseStream stream(GenAiOperation op, Supplier<ResponseStream<GenerateContentResponse>> call) {
        try (Scope ignored = op.context.makeCurrent()) {
            return new TracedResponseStream(call.get(), op);
        } catch (RuntimeException | Error error) {
            op.finish(error, true, false);
            throw error;
        }
    }

    private static CompletableFuture<GenerateContentResponse> asyncGeneration(GenAiOperation op,
        GenerateContentConfig config, Supplier<CompletableFuture<GenerateContentResponse>> asyncCall,
        Supplier<GenerateContentResponse> syncCall) {
        // The SDK's private async workers do not propagate OTel context and have no
        // executor hook on the supported floor. Run its synchronous tool loop in a
        // scoped common-pool task instead. The SDK still owns tool invocation,
        // arguments, history and limits; never reimplement automatic function calling.
        return async(op, () -> {
            boolean callableTools = config != null && config.tools().orElse(List.of()).stream()
                .anyMatch(tool -> !tool.functions().orElse(List.of()).isEmpty());
            if (!callableTools) return asyncCall.get();
            return CompletableFuture.supplyAsync(() -> {
                try (Scope ignored = op.context.makeCurrent()) {
                    return syncCall.get();
                }
            });
        }, (operation, response) -> operation.response(response, false));
    }

    private static <T> CompletableFuture<T> async(GenAiOperation op, Supplier<CompletableFuture<T>> call,
                                                 BiConsumer<GenAiOperation, T> capture) {
        CompletableFuture<T> source;
        try (Scope ignored = op.context.makeCurrent()) {
            source = call.get();
        } catch (RuntimeException | Error error) {
            op.finish(error, false, false);
            throw error;
        }
        CompletableFuture<T> result = new CompletableFuture<>();
        result.whenComplete((value, error) -> {
            if (result.isCancelled()) {
                op.finish(null, false, true);
                source.cancel(true);
            }
        });
        source.whenComplete((value, error) -> {
            try (Scope ignored = op.context.makeCurrent()) {
                if (result.isCancelled()) return;
                if (error == null) GenAiOperation.safely(() -> capture.accept(op, value));
                op.finish(unwrapError(error), false, false);
                complete(op, result, value, unwrapError(error));
            }
        });
        return result;
    }

    static CompletableFuture<TracedResponseStream> asyncStream(GenAiOperation op,
        Supplier<CompletableFuture<ResponseStream<GenerateContentResponse>>> call) {
        CompletableFuture<ResponseStream<GenerateContentResponse>> source;
        try (Scope ignored = op.context.makeCurrent()) {
            source = call.get();
        } catch (RuntimeException | Error error) {
            op.finish(error, true, false);
            throw error;
        }
        CompletableFuture<TracedResponseStream> result = new CompletableFuture<>();
        result.whenComplete((value, error) -> {
            if (result.isCancelled()) {
                // Do not cancel the upstream future: older SDKs discard a late stream
                // on cancellation without closing it. Close it when it eventually arrives.
                op.finish(null, true, true);
            }
        });
        source.whenComplete((value, error) -> {
            try (Scope ignored = op.context.makeCurrent()) {
                if (error != null) {
                    op.finish(unwrapError(error), true, false);
                    complete(op, result, null, unwrapError(error));
                } else {
                    TracedResponseStream wrapped = new TracedResponseStream(value, op);
                    if (!complete(op, result, wrapped, null)) wrapped.close();
                }
            } catch (RuntimeException | Error failure) {
                op.finish(failure, true, false);
                complete(op, result, null, failure);
            }
        });
        return result;
    }

    private static <T> boolean complete(GenAiOperation op, CompletableFuture<T> result, T value, Throwable error) {
        // CompletableFuture runs registered non-async continuations inline. Do not
        // expose the internal generation scope (which may already have ended).
        try (Scope ignored = op.callerContext.makeCurrent()) {
            return error == null ? result.complete(value) : result.completeExceptionally(error);
        }
    }

    private static Throwable unwrapError(Throwable error) {
        return error instanceof CompletionException && error.getCause() != null ? error.getCause() : error;
    }

    /** Stateful synchronous chat, including streaming and per-turn configuration. */
    public static class TracedChat {
        private final Chat chat;
        private final FITracer tracer;
        private final String modelName;
        private final GenerateContentConfig config;

        TracedChat(Chat chat, FITracer tracer, String modelName, GenerateContentConfig config) {
            this.chat = chat;
            this.tracer = tracer;
            this.modelName = modelName;
            this.config = config;
        }

        public GenerateContentResponse sendMessage(String message) {
            return orFail("Google GenAI chat message failed", () -> sendMessage(message, null));
        }

        public GenerateContentResponse sendMessage(String message, GenerateContentConfig config) {
            return sync(operation(message, config), () -> chat.sendMessage(message, config), (op, response) -> op.response(response, false));
        }

        public GenerateContentResponse sendMessage(List<Content> contents, GenerateContentConfig config) {
            return sync(operation(contents, config), () -> chat.sendMessage(contents, config), (op, response) -> op.response(response, false));
        }

        public TracedResponseStream sendMessageStream(String message, GenerateContentConfig config) {
            return stream(operation(message, config), () -> chat.sendMessageStream(message, config));
        }

        public TracedResponseStream sendMessageStream(List<Content> contents, GenerateContentConfig config) {
            return stream(operation(contents, config), () -> chat.sendMessageStream(contents, config));
        }

        private GenAiOperation operation(Object input, GenerateContentConfig config) {
            return new GenAiOperation(tracer, "Chat Message", modelName, FISpanKind.LLM, input,
                config != null ? config : this.config);
        }

        /** Returns the original, uninstrumented chat. */
        public Chat unwrap() {
            return chat;
        }
    }
}
