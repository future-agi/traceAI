import com.anthropic.core.ObjectMappers;
import com.anthropic.core.RequestOptions;
import com.anthropic.core.http.Headers;
import com.anthropic.core.http.HttpClient;
import com.anthropic.core.http.HttpMethod;
import com.anthropic.core.http.HttpRequest;
import com.anthropic.core.http.HttpResponse;
import com.anthropic.core.http.Interceptor;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.json.JsonMapper;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.trace.Span;

import java.io.ByteArrayOutputStream;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Enriches Anthropic Java SDK native {@code anthropic.messages.create} spans with
 * structured server-tool billing counts ({@code web_search_requests} and
 * {@code web_fetch_requests}) without creating a second request span or exporting
 * prompt/response content.
 */
public final class AnthropicServerToolUsageInterceptor implements Interceptor {

    public static final AttributeKey<Long> WEB_SEARCH_REQUESTS =
        AttributeKey.longKey("anthropic.usage.server_tool_use.web_search_requests");

    public static final AttributeKey<Long> WEB_FETCH_REQUESTS =
        AttributeKey.longKey("anthropic.usage.server_tool_use.web_fetch_requests");

    private static final JsonMapper JSON_MAPPER = ObjectMappers.jsonMapper();
    private static final int MAX_JSON_BUFFER_BYTES = 2 * 1024 * 1024;
    private static final int MAX_SSE_LINE_BYTES = 64 * 1024;
    private static final String SERVER_TOOL_USE_MARKER = "server_tool_use";

    private static final AnthropicServerToolUsageInterceptor INSTANCE =
        new AnthropicServerToolUsageInterceptor();

    private AnthropicServerToolUsageInterceptor() {}

    public static AnthropicServerToolUsageInterceptor create() {
        return INSTANCE;
    }

    @Override
    public HttpClient intercept(HttpClient delegate) {
        return new EnrichingHttpClient(delegate);
    }

    private static boolean isMessagesCreateRequest(HttpRequest request) {
        if (request == null || request.method() != HttpMethod.POST) {
            return false;
        }
        List<String> segments = request.pathSegments();
        return !segments.isEmpty() && "messages".equals(segments.get(segments.size() - 1));
    }

    private static boolean isEventStream(Headers headers) {
        if (headers == null) {
            return false;
        }
        for (String value : headers.values("content-type")) {
            if (value != null && value.toLowerCase(Locale.ROOT).contains("text/event-stream")) {
                return true;
            }
        }
        return false;
    }

    private static HttpResponse wrapIfEligible(HttpResponse response, Span span) {
        if (response == null || span == null || !span.isRecording()) {
            return response;
        }
        int status = response.statusCode();
        if (status < 200 || status >= 300) {
            return response;
        }
        return new EnrichingHttpResponse(response, span, isEventStream(response.headers()));
    }

    private static void extractCountsFromServerToolUse(
        JsonNode serverToolUse,
        AtomicReference<Long> webSearch,
        AtomicReference<Long> webFetch
    ) {
        if (serverToolUse == null || !serverToolUse.isObject()) {
            return;
        }
        Long search = readExactLong(serverToolUse.get("web_search_requests"));
        if (search != null) {
            webSearch.set(search);
        }
        Long fetch = readExactLong(serverToolUse.get("web_fetch_requests"));
        if (fetch != null) {
            webFetch.set(fetch);
        }
    }

    private static Long readExactLong(JsonNode node) {
        if (node == null || !node.isIntegralNumber() || !node.canConvertToLong()) {
            return null;
        }
        return node.longValue();
    }

    private static void applyAttributes(Span span, Long webSearch, Long webFetch) {
        if (span == null || !span.isRecording()) {
            return;
        }
        if (webSearch != null) {
            span.setAttribute(WEB_SEARCH_REQUESTS, webSearch);
        }
        if (webFetch != null) {
            span.setAttribute(WEB_FETCH_REQUESTS, webFetch);
        }
    }

    private static final class EnrichingHttpClient implements HttpClient {
        private final HttpClient delegate;

        EnrichingHttpClient(HttpClient delegate) {
            this.delegate = delegate;
        }

        @Override
        public HttpResponse execute(HttpRequest request, RequestOptions requestOptions) {
            if (!isMessagesCreateRequest(request)) {
                return delegate.execute(request, requestOptions);
            }
            Span span = Span.current();
            HttpResponse response = delegate.execute(request, requestOptions);
            return wrapIfEligible(response, span);
        }

        @Override
        public CompletableFuture<HttpResponse> executeAsync(
            HttpRequest request,
            RequestOptions requestOptions
        ) {
            if (!isMessagesCreateRequest(request)) {
                return delegate.executeAsync(request, requestOptions);
            }
            Span span = Span.current();
            return delegate.executeAsync(request, requestOptions)
                .thenApply(response -> wrapIfEligible(response, span));
        }

        @Override
        public void close() {
            delegate.close();
        }
    }

    private static final class EnrichingHttpResponse implements HttpResponse {
        private final HttpResponse delegate;
        private final Span span;
        private final boolean sse;
        private final AtomicBoolean recorded = new AtomicBoolean(false);
        private volatile SniffingStream wrappedBody;

        EnrichingHttpResponse(HttpResponse delegate, Span span, boolean sse) {
            this.delegate = delegate;
            this.span = span;
            this.sse = sse;
        }

        @Override
        public int statusCode() {
            return delegate.statusCode();
        }

        @Override
        public Headers headers() {
            return delegate.headers();
        }

        @Override
        public InputStream body() {
            SniffingStream existing = wrappedBody;
            if (existing != null) {
                return existing;
            }
            synchronized (this) {
                if (wrappedBody == null) {
                    InputStream raw = delegate.body();
                    wrappedBody = sse
                        ? new SseUsageSniffingInputStream(raw, span, recorded)
                        : new JsonUsageSniffingInputStream(raw, span, recorded);
                }
                return wrappedBody;
            }
        }

        @Override
        public void close() {
            SniffingStream stream = wrappedBody;
            if (stream != null) {
                stream.flushCountsOnce();
            }
            delegate.close();
        }
    }

    private abstract static class SniffingStream extends FilterInputStream {
        protected final Span span;
        protected final AtomicBoolean recorded;

        SniffingStream(InputStream in, Span span, AtomicBoolean recorded) {
            super(in);
            this.span = span;
            this.recorded = recorded;
        }

        abstract void flushCountsOnce();
    }

    private static final class JsonUsageSniffingInputStream extends SniffingStream {
        private final ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        private boolean overflow;

        JsonUsageSniffingInputStream(InputStream in, Span span, AtomicBoolean recorded) {
            super(in, span, recorded);
        }

        @Override
        public int read() throws IOException {
            int b = super.read();
            if (b == -1) {
                flushCountsOnce();
            } else if (!overflow) {
                if (buffer.size() < MAX_JSON_BUFFER_BYTES) {
                    buffer.write(b);
                } else {
                    overflow = true;
                    buffer.reset();
                }
            }
            return b;
        }

        @Override
        public int read(byte[] b, int off, int len) throws IOException {
            int n = super.read(b, off, len);
            if (n == -1) {
                flushCountsOnce();
            } else if (n > 0 && !overflow) {
                if (buffer.size() + n <= MAX_JSON_BUFFER_BYTES) {
                    buffer.write(b, off, n);
                } else {
                    overflow = true;
                    buffer.reset();
                }
            }
            return n;
        }

        @Override
        public void close() throws IOException {
            try {
                flushCountsOnce();
            } finally {
                super.close();
            }
        }

        @Override
        void flushCountsOnce() {
            if (!recorded.compareAndSet(false, true) || overflow || buffer.size() == 0) {
                return;
            }
            try {
                String text = buffer.toString(StandardCharsets.UTF_8);
                if (!text.contains(SERVER_TOOL_USE_MARKER)) {
                    return;
                }
                JsonNode root = JSON_MAPPER.readTree(text);
                AtomicReference<Long> webSearch = new AtomicReference<>();
                AtomicReference<Long> webFetch = new AtomicReference<>();
                extractCountsFromServerToolUse(
                    root.path("usage").path(SERVER_TOOL_USE_MARKER),
                    webSearch,
                    webFetch
                );
                applyAttributes(span, webSearch.get(), webFetch.get());
            } catch (Exception ignored) {
                // Enrichment is best-effort and must never fail the SDK call.
            } finally {
                buffer.reset();
            }
        }
    }

    private static final class SseUsageSniffingInputStream extends SniffingStream {
        private final ByteArrayOutputStream lineBuffer = new ByteArrayOutputStream();
        private final AtomicReference<Long> webSearch = new AtomicReference<>();
        private final AtomicReference<Long> webFetch = new AtomicReference<>();
        private boolean lineOverflow;

        SseUsageSniffingInputStream(InputStream in, Span span, AtomicBoolean recorded) {
            super(in, span, recorded);
        }

        @Override
        public int read() throws IOException {
            int b = super.read();
            if (b == -1) {
                processPendingLine();
                flushCountsOnce();
            } else {
                consumeByte((byte) b);
            }
            return b;
        }

        @Override
        public int read(byte[] b, int off, int len) throws IOException {
            int n = super.read(b, off, len);
            if (n == -1) {
                processPendingLine();
                flushCountsOnce();
            } else if (n > 0) {
                for (int i = off; i < off + n; i++) {
                    consumeByte(b[i]);
                }
            }
            return n;
        }

        @Override
        public void close() throws IOException {
            try {
                processPendingLine();
                flushCountsOnce();
            } finally {
                super.close();
            }
        }

        private void consumeByte(byte b) {
            if (b == '\n') {
                processPendingLine();
                return;
            }
            if (b == '\r' || lineOverflow) {
                return;
            }
            if (lineBuffer.size() < MAX_SSE_LINE_BYTES) {
                lineBuffer.write(b);
            } else {
                lineOverflow = true;
                lineBuffer.reset();
            }
        }

        private void processPendingLine() {
            if (lineOverflow) {
                lineOverflow = false;
                lineBuffer.reset();
                return;
            }
            if (lineBuffer.size() == 0) {
                return;
            }
            String line = lineBuffer.toString(StandardCharsets.UTF_8);
            lineBuffer.reset();
            if (!line.startsWith("data:") || !line.contains(SERVER_TOOL_USE_MARKER)) {
                return;
            }
            String payload = line.substring(5).trim();
            if (payload.isEmpty() || "[DONE]".equals(payload)) {
                return;
            }
            try {
                JsonNode root = JSON_MAPPER.readTree(payload);
                extractCountsFromServerToolUse(
                    root.path("message").path("usage").path(SERVER_TOOL_USE_MARKER),
                    webSearch,
                    webFetch
                );
                extractCountsFromServerToolUse(
                    root.path("usage").path(SERVER_TOOL_USE_MARKER),
                    webSearch,
                    webFetch
                );
            } catch (Exception ignored) {
                // Ignore malformed or partial SSE data lines.
            }
        }

        @Override
        void flushCountsOnce() {
            if (!recorded.compareAndSet(false, true)) {
                return;
            }
            applyAttributes(span, webSearch.get(), webFetch.get());
        }
    }
}
