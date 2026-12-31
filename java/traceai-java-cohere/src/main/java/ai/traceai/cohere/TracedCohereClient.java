package ai.traceai.cohere;

import ai.traceai.*;
import ai.traceai.privacy.RequestFields;
import com.cohere.api.Cohere;
import com.cohere.api.requests.*;
import com.cohere.api.types.*;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Scope;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * Instrumentation wrapper for Cohere Java client.
 * Traces v1 chat, embed, rerank and chat streams, plus the same operations through
 * {@link #v2()}. Calls made directly on {@link #unwrap()} are not traced.
 *
 * <p>Usage:</p>
 * <pre>
 * Cohere cohere = Cohere.builder().token("api-key").build();
 * TracedCohereClient traced = new TracedCohereClient(cohere);
 *
 * NonStreamedChatResponse response = traced.chat(ChatRequest.builder()
 *     .message("Hello!")
 *     .build());
 * </pre>
 */
public class TracedCohereClient {

    private final Cohere client;
    private final FITracer tracer;

    /**
     * Creates a new traced Cohere client with the given client and tracer.
     *
     * @param client the Cohere client to wrap
     * @param tracer the FITracer for instrumentation
     */
    public TracedCohereClient(Cohere client, FITracer tracer) {
        this.client = client;
        this.tracer = tracer;
    }

    /**
     * Creates a new traced Cohere client using the global TraceAI tracer.
     *
     * @param client the Cohere client to wrap
     */
    public TracedCohereClient(Cohere client) {
        this(client, TraceAI.getTracer());
    }

    /**
     * Sends a chat request with tracing.
     *
     * @param request the chat request
     * @return the chat response
     */
    public NonStreamedChatResponse chat(ChatRequest request) {
        Span span = tracer.startSpan("Cohere Chat", FISpanKind.LLM);

        try (Scope scope = span.makeCurrent()) {
            // Set system attributes
            span.setAttribute(SemanticConventions.LLM_SYSTEM, "cohere");
            span.setAttribute(SemanticConventions.LLM_PROVIDER, "cohere");

            // Set model if specified
            request.getModel().ifPresent(model -> {
                span.setAttribute(SemanticConventions.LLM_MODEL_NAME, model);
                span.setAttribute(SemanticConventions.LLM_REQUEST_MODEL, model);
            });

            // Set request parameters
            request.getTemperature().ifPresent(temp ->
                span.setAttribute(SemanticConventions.LLM_REQUEST_TEMPERATURE, temp.doubleValue()));
            request.getMaxTokens().ifPresent(maxTokens ->
                span.setAttribute(SemanticConventions.LLM_REQUEST_MAX_TOKENS, maxTokens.longValue()));

            // Capture input message
            tracer.setInputValue(span, request.getMessage());
            List<Map<String, String>> inputMessages = new ArrayList<>();
            request.getPreamble().ifPresent(preamble -> inputMessages.add(FITracer.message("system", preamble)));

            // The history comes before the new message, as the model reads it.
            request.getChatHistory().ifPresent(history -> {
                for (Message msg : history) {
                    String role = extractMessageRole(msg);
                    String content = extractMessageContent(msg);
                    inputMessages.add(FITracer.message(role, content));
                }
            });
            inputMessages.add(FITracer.message("user", request.getMessage()));
            tracer.setInputMessages(span, inputMessages);

            // Capture preamble/system prompt if present
            if (!tracer.getConfig().isHideInputs() && !tracer.getConfig().isHideInputMessages()) {
                request.getPreamble().ifPresent(preamble ->
                    span.setAttribute("cohere.preamble", preamble));
            }

            // Use the same credential-safe tracing copy as the streaming path.
            new CohereAttributes(tracer, span).rawInput(request);

            // Execute request
            NonStreamedChatResponse response = client.chat(request);

            // Capture output
            if (response.getText() != null) {
                List<Map<String, Object>> toolCalls = new ArrayList<>();
                response.getToolCalls().ifPresent(calls -> calls.forEach(call -> toolCalls.add(
                    FITracer.toolCall(null, call.getName(), tracer.toJson(call.getParameters())))));
                tracer.setOutputMessage(span, FITracer.toolCallMessage("assistant", response.getText(), toolCalls));
            }

            // Capture finish reason
            response.getFinishReason().ifPresent(reason ->
                span.setAttribute(SemanticConventions.LLM_RESPONSE_FINISH_REASON, reason.toString()));

            // Capture response ID
            response.getGenerationId().ifPresent(genId ->
                span.setAttribute(SemanticConventions.LLM_RESPONSE_ID, genId));

            // Token usage
            response.getMeta().ifPresent(meta ->
                meta.getTokens().ifPresent(tokens -> {
                    double inputTokens = tokens.getInputTokens().orElse(0.0);
                    double outputTokens = tokens.getOutputTokens().orElse(0.0);
                    tracer.setTokenCounts(span, (int) inputTokens, (int) outputTokens,
                        (int) (inputTokens + outputTokens));
                }));

            // Capture tool calls if present
            if (!tracer.getConfig().isHideOutputs() && !tracer.getConfig().isHideOutputMessages()) {
                response.getToolCalls().ifPresent(toolCalls -> {
                    for (int i = 0; i < toolCalls.size(); i++) {
                        ToolCall toolCall = toolCalls.get(i);
                        span.setAttribute(SemanticConventions.MESSAGE_TOOL_CALLS + "." + i + "."
                            + SemanticConventions.TOOL_CALL_FUNCTION_NAME, toolCall.getName());
                        tracer.setAttribute(span, SemanticConventions.MESSAGE_TOOL_CALLS + "." + i + "."
                            + SemanticConventions.TOOL_CALL_FUNCTION_ARGUMENTS,
                            tracer.toJson(toolCall.getParameters()));
                    }
                });
            }

            setRawOutputUnlessHidden(span, response);
            span.setStatus(StatusCode.OK);
            return response;

        } catch (Exception e) {
            tracer.setError(span, e);
            throw new RuntimeException("Cohere chat failed", e);
        } finally {
            span.end();
        }
    }

    /**
     * Records a raw response only while no hide setting is on. A response can echo the request (the chat history,
     * the embedded texts, the returned documents) and may carry fields added by later SDK versions, so under any
     * hide setting it is not recorded; the dedicated attributes still carry the operational data. Every raw-output
     * write in this class goes through here.
     */
    private void setRawOutputUnlessHidden(Span span, Object response) {
        TraceConfig config = tracer.getConfig();
        if (config.isHideInputs() || config.isHideInputMessages()
            || config.isHideOutputs() || config.isHideOutputMessages()) {
            return;
        }
        tracer.setRawOutput(span, response);
    }

    /**
     * Creates embeddings with tracing.
     *
     * @param request the embed request
     * @return the embed response
     */
    public EmbedResponse embed(EmbedRequest request) {
        Span span = tracer.startSpan("Cohere Embed", FISpanKind.EMBEDDING);

        try (Scope scope = span.makeCurrent()) {
            // Set system attributes
            span.setAttribute(SemanticConventions.LLM_SYSTEM, "cohere");
            span.setAttribute(SemanticConventions.LLM_PROVIDER, "cohere");

            // Set model
            request.getModel().ifPresent(model -> {
                span.setAttribute(SemanticConventions.LLM_REQUEST_MODEL, model);
                span.setAttribute(SemanticConventions.EMBEDDING_MODEL_NAME, model);
            });

            // Capture input texts
            request.getTexts().ifPresent(texts -> {
                span.setAttribute(SemanticConventions.EMBEDDING_VECTOR_COUNT, (long) texts.size());

                StringBuilder inputBuilder = new StringBuilder();
                int maxTexts = Math.min(texts.size(), 5);
                for (int i = 0; i < maxTexts; i++) {
                    if (i > 0) inputBuilder.append("\n---\n");
                    inputBuilder.append(texts.get(i));
                }
                if (texts.size() > 5) {
                    inputBuilder.append("\n... and ").append(texts.size() - 5).append(" more");
                }
                tracer.setInputValue(span, inputBuilder.toString());
            });

            // Capture embedding type
            request.getInputType().ifPresent(inputType ->
                span.setAttribute("cohere.input_type", inputType.toString()));

            tracer.setRawInput(span, RequestFields.withoutCredentials(tracer.toJson(request)));

            // Execute request
            EmbedResponse response = client.embed(request);

            // Capture output using the visitor pattern for the union type
            response.visit(new EmbedResponse.Visitor<Void>() {
                @Override
                public Void visitEmbeddingsFloats(EmbedFloatsResponse floatsResponse) {
                    List<List<Double>> embeddings = floatsResponse.getEmbeddings();
                    if (embeddings != null && !embeddings.isEmpty()) {
                        span.setAttribute(SemanticConventions.EMBEDDING_VECTOR_COUNT, (long) embeddings.size());
                        span.setAttribute(SemanticConventions.EMBEDDING_DIMENSIONS, (long) embeddings.get(0).size());
                    }
                    // Token usage from float response meta
                    floatsResponse.getMeta().ifPresent(meta ->
                        meta.getBilledUnits().ifPresent(units ->
                            units.getInputTokens().ifPresent(inputTokens ->
                                span.setAttribute(SemanticConventions.LLM_TOKEN_COUNT_PROMPT,
                                    inputTokens.longValue()))));
                    return null;
                }

                @Override
                public Void visitEmbeddingsByType(EmbedByTypeResponse byTypeResponse) {
                    // Handle by-type response
                    return null;
                }

                @Override
                public Void _visitUnknown(Object unknown) {
                    return null;
                }
            });

            setRawOutputUnlessHidden(span, response);
            span.setStatus(StatusCode.OK);
            return response;

        } catch (Exception e) {
            tracer.setError(span, e);
            throw new RuntimeException("Cohere embed failed", e);
        } finally {
            span.end();
        }
    }

    /**
     * Reranks documents with tracing.
     *
     * @param request the rerank request
     * @return the rerank response
     */
    public RerankResponse rerank(RerankRequest request) {
        Span span = tracer.startSpan("Cohere Rerank", FISpanKind.RERANKER);

        try (Scope scope = span.makeCurrent()) {
            // Set system attributes
            span.setAttribute(SemanticConventions.LLM_SYSTEM, "cohere");
            span.setAttribute(SemanticConventions.LLM_PROVIDER, "cohere");

            // Set model
            request.getModel().ifPresent(model ->
                span.setAttribute(SemanticConventions.LLM_MODEL_NAME, model));

            // Capture query
            tracer.setInputValue(span, request.getQuery());
            if (!tracer.getConfig().isHideInputs()) {
                span.setAttribute(SemanticConventions.GEN_AI_RERANKER_QUERY, request.getQuery());
            }

            // Capture documents count
            if (request.getDocuments() != null) {
                span.setAttribute(SemanticConventions.GEN_AI_RERANKER_INPUT_DOCUMENTS, (long) request.getDocuments().size());
            }

            // Capture top_n
            request.getTopN().ifPresent(topN ->
                span.setAttribute(SemanticConventions.GEN_AI_RERANKER_TOP_N, topN.longValue()));

            tracer.setRawInput(span, RequestFields.withoutCredentials(tracer.toJson(request)));

            // Execute request
            RerankResponse response = client.rerank(request);

            // Capture output
            if (response.getResults() != null) {
                span.setAttribute(SemanticConventions.GEN_AI_RERANKER_OUTPUT_DOCUMENTS, (long) response.getResults().size());

                // Capture top result
                if (!response.getResults().isEmpty()) {
                    RerankResponseResultsItem topResult = response.getResults().get(0);
                    span.setAttribute("cohere.rerank.top_score", (double) topResult.getRelevanceScore());
                    span.setAttribute("cohere.rerank.top_index", (long) topResult.getIndex());
                }
            }

            // Token usage
            response.getMeta().ifPresent(meta ->
                meta.getBilledUnits().ifPresent(units ->
                    units.getSearchUnits().ifPresent(searchUnits ->
                        span.setAttribute("cohere.rerank.search_units", searchUnits.longValue()))));

            setRawOutputUnlessHidden(span, response);
            span.setStatus(StatusCode.OK);
            return response;

        } catch (Exception e) {
            tracer.setError(span, e);
            throw new RuntimeException("Cohere rerank failed", e);
        } finally {
            span.end();
        }
    }

    /**
     * Returns a typed traced facade for v2 chat, embed, rerank and chat streaming.
     * @return the traced v2 client
     */
    public TracedCohereV2Client v2() {
        return new TracedCohereV2Client(client.v2(), tracer);
    }

    /**
     * Opens a traced v1 chat stream. Always use try-with-resources when consuming it.
     * @param request the stream request
     * @return the closeable stream of unchanged SDK events
     */
    public TracedCohereStream<StreamedChatResponse> chatStream(ChatStreamRequest request) {
        return chatStream(request, null);
    }

    /**
     * Opens a traced v1 chat stream with SDK request options.
     * @param request the stream request
     * @param options the SDK request options, or null for defaults
     * @return the closeable stream of unchanged SDK events
     */
    public TracedCohereStream<StreamedChatResponse> chatStream(
            ChatStreamRequest request, com.cohere.api.core.RequestOptions options) {
        Span span = tracer.startSpan("Cohere Chat Stream", FISpanKind.LLM);
        CohereAttributes attributes = new CohereAttributes(tracer, span);
        try (Scope ignored = span.makeCurrent()) {
            request.getModel().ifPresent(attributes::model);
            request.getTemperature().ifPresent(value ->
                span.setAttribute(SemanticConventions.LLM_REQUEST_TEMPERATURE, value.doubleValue()));
            request.getMaxTokens().ifPresent(value ->
                span.setAttribute(SemanticConventions.LLM_REQUEST_MAX_TOKENS, value.longValue()));
            attributes.chatInput(request);
            return new TracedCohereStream<>(client.chatStream(request, options), tracer, span,
                attributes::v1Event, attributes::streamOutput);
        } catch (RuntimeException | Error error) {
            tracer.setError(span, error);
            span.end();
            throw error;
        }
    }

    /**
     * Gets the underlying, untraced Cohere client. Calls through this escape hatch
     * bypass instrumentation; use {@link #v2()} for supported v2 operations.
     *
     * @return the original SDK client, without tracing
     */
    public Cohere unwrap() {
        return client;
    }

    private String extractMessageRole(Message message) {
        if (message.isUser()) return "user";
        if (message.isChatbot()) return "chatbot";
        if (message.isSystem()) return "system";
        if (message.isTool()) return "tool";
        return "unknown";
    }

    private String extractMessageContent(Message message) {
        return message.visit(new Message.Visitor<String>() {
            @Override
            public String visitUser(ChatMessage userMessage) {
                return userMessage.getMessage();
            }

            @Override
            public String visitChatbot(ChatMessage chatbotMessage) {
                return chatbotMessage.getMessage();
            }

            @Override
            public String visitSystem(ChatMessage systemMessage) {
                return systemMessage.getMessage();
            }

            @Override
            public String visitTool(ChatToolMessage toolMessage) {
                return toolMessage.getToolResults()
                    .map(results -> tracer.toJson(results))
                    .orElse("");
            }

            @Override
            public String _visitUnknown(Object unknown) {
                return unknown != null ? unknown.toString() : "";
            }
        });
    }
}
