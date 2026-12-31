package ai.traceai.vertexai;

import ai.traceai.FITracer;
import ai.traceai.OpenStreams;
import ai.traceai.SemanticConventions;
import com.google.cloud.vertexai.api.Candidate;
import com.google.cloud.vertexai.api.GenerateContentResponse;
import com.google.cloud.vertexai.generativeai.ResponseStream;
import com.google.cloud.vertexai.generativeai.ResponseStreamIteratorWithHistory;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Scope;

import java.lang.ref.Reference;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;
import java.util.stream.Stream;

/** Keeps the SDK's single-consumer/history semantics and adds a close hook. */
final class TracedResponseStream extends ResponseStream<GenerateContentResponse> {
    private final Reader reader;

    private TracedResponseStream(Reader reader) {
        super(new ResponseStreamIteratorWithHistory<GenerateContentResponse>(reader));
        this.reader = reader;
    }

    static ResponseStream<GenerateContentResponse> wrap(
            ResponseStream<GenerateContentResponse> source, Span span, FITracer tracer) {
        Capture capture = new Capture(span, tracer);
        Reader reader = new Reader(source.iterator(), capture);
        OpenStreams.opened(reader, capture);
        return new TracedResponseStream(reader);
    }

    @Override
    public Stream<GenerateContentResponse> stream() {
        // The SDK has no cancellation API. Closing ends tracing, not the RPC.
        return super.stream().onClose(() -> reader.finish(false, null));
    }

    /** What the application reads. Its span may end before it, when TraceAI shuts down. */
    private static final class Reader implements Iterator<GenerateContentResponse> {
        private final Iterator<GenerateContentResponse> source;
        private final Capture capture;
        private boolean ended;

        Reader(Iterator<GenerateContentResponse> source, Capture capture) {
            this.source = source;
            this.capture = capture;
        }

        @Override
        public boolean hasNext() {
            if (ended) return false;
            try (Scope ignored = capture.span.makeCurrent()) {
                boolean more = source.hasNext();
                if (!more) finish(true, null);
                return more;
            } catch (RuntimeException e) {
                finish(false, e);
                throw e;
            } finally {
                Reference.reachabilityFence(this);
            }
        }

        @Override
        public GenerateContentResponse next() {
            if (ended) throw new NoSuchElementException();
            try (Scope ignored = capture.span.makeCurrent()) {
                // Also handle callers who use next() without hasNext().
                if (!hasNext()) throw new NoSuchElementException();
                GenerateContentResponse response = source.next();
                capture.capture(response);
                return response;
            } catch (RuntimeException e) {
                finish(false, e);
                throw e;
            } finally {
                Reference.reachabilityFence(this);
            }
        }

        void finish(boolean complete, RuntimeException error) {
            ended = true;
            capture.finish(complete, error, null);
        }
    }

    /** The span and what goes into it. It must not refer to the reader, see {@link OpenStreams}. */
    private static final class Capture implements Runnable {
        // Bound telemetry separately from the SDK's own response history.
        private static final int LIMIT = 32000;
        private final Span span;
        private final FITracer tracer;
        private final StringBuilder text = new StringBuilder();
        private final List<Map<String, Object>> toolCalls = new ArrayList<>();
        private int toolCallLength;
        private final JsonArray raw = new JsonArray();
        private int rawLength = 2;
        private boolean rawFull;
        private boolean textFull;
        private boolean ended;
        private Instant lastRead = Instant.now();

        Capture(Span span, FITracer tracer) {
            this.span = span;
            this.tracer = tracer;
        }

        /** Nobody reads the stream any more, so the span ends with the last part that was read. */
        @Override
        public synchronized void run() {
            finish(false, null, lastRead);
        }

        synchronized void capture(GenerateContentResponse response) {
            if (ended) return;
            lastRead = Instant.now();
            if (response.getCandidatesCount() > 0) {
                Candidate candidate = response.getCandidates(0);
                if (!tracer.getConfig().isHideOutputs() && candidate.hasContent() && !textFull) {
                    String delta = TracedGenerativeModel.extractContentText(candidate.getContent());
                    int end = Math.min(delta.length(), LIMIT - text.length());
                    if (end > 0 && end < delta.length()
                            && Character.isHighSurrogate(delta.charAt(end - 1))
                            && Character.isLowSurrogate(delta.charAt(end))) {
                        end--;
                    }
                    text.append(delta, 0, end);
                    // Once any text is omitted, later chunks must not fill the gap.
                    textFull = end < delta.length() || text.length() == LIMIT;
                }
                if (!tracer.getConfig().isHideOutputs() && candidate.hasContent()) {
                    for (Map<String, Object> call : TracedGenerativeModel.toolCalls(candidate.getContent())) {
                        toolCallLength += call.toString().length();
                        if (toolCallLength > LIMIT) {
                            span.setAttribute("fi.stream.tool_calls_truncated", true);
                            break;
                        }
                        toolCalls.add(call);
                    }
                }
                if (candidate.getFinishReasonValue() != 0) {
                    span.setAttribute(SemanticConventions.LLM_RESPONSE_FINISH_REASON, candidate.getFinishReason().name());
                }
            }
            if (response.hasUsageMetadata()) {
                GenerateContentResponse.UsageMetadata usage = response.getUsageMetadata();
                tracer.setTokenCounts(span, usage.getPromptTokenCount(),
                    usage.getCandidatesTokenCount(), usage.getTotalTokenCount());
            }
            if (!tracer.getConfig().isHideOutputs() && !rawFull) {
                JsonElement json = TracedGenerativeModel.protobufJson(response);
                if (json != null) {
                    int length = json.toString().length() + (raw.size() == 0 ? 0 : 1);
                    if (rawLength + length <= LIMIT) {
                        raw.add(json);
                        rawLength += length;
                    } else {
                        rawFull = true;
                        span.setAttribute("fi.stream.raw_output_truncated", true);
                    }
                }
            }
        }

        /** @param end when the span ended, or null for now */
        synchronized void finish(boolean complete, RuntimeException error, Instant end) {
            if (ended) return;
            ended = true;
            OpenStreams.closed(this);
            try {
                if (!tracer.getConfig().isHideOutputs()) {
                    tracer.setOutputMessage(span, FITracer.toolCallMessage("model", text.toString(), toolCalls));
                    tracer.setBoundedRawOutput(span, raw);
                }
                if (error != null) {
                    tracer.setError(span, error);
                } else if (complete) {
                    span.setStatus(StatusCode.OK);
                } else {
                    span.setAttribute("fi.stream.incomplete", true);
                }
            } finally {
                if (end == null) span.end();
                else span.end(end);
            }
        }
    }
}
