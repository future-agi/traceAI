package ai.traceai;

import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.ProxySelector;
import java.net.SocketAddress;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.time.Duration;
import java.util.Collection;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.concurrent.Flow;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * The single decision every key-carrying send goes through. It judges the target as written and the
 * host that would actually be connected, and refuses before any key header is attached.
 *
 * <ul>
 *   <li>Literal loopback ({@code localhost}, {@code 127.0.0.1}, {@code ::1}, exactly as written) may use plaintext.</li>
 *   <li>Future AGI hosts (the written host, one trailing dot ignored) are always sent to over https: an http address
 *       on the default port is used as https, one on another port is refused.</li>
 *   <li>A written host that differs from the parsed host, a backslash, an escaped host or an empty authority is refused.</li>
 *   <li>User information in front of the host is left out: it is never sent and never logged. A user name that reads like a loopback or
 *       Future AGI host is refused.</li>
 *   <li>Any other host may use plaintext, with one warning per process. {@code FI_ALLOW_INSECURE_HTTP=1} or the
 *       explicit option leaves the warning out, {@code FI_ALLOW_INSECURE_HTTP=0} refuses plaintext.</li>
 *   <li>A redirect never takes the keys to another host: see {@link #redirect}. Requests use the proxy of the JVM, except to loopback, and
 *       HTTP/1.1 over plaintext.</li>
 * </ul>
 * Only the JDK is used, so the class can be bundled with the agent.
 */
public final class KeyTransport {
    /** The setting for plaintext http to hosts other than loopback and Future AGI: 1 leaves the warning out, 0 refuses it. */
    public static final String ALLOW_INSECURE_SETTING = "FI_ALLOW_INSECURE_HTTP";
    private static final AtomicBoolean WARNED = new AtomicBoolean();
    private static final ProxySelector NO_PROXY = new ProxySelector() {
        @Override public List<java.net.Proxy> select(URI uri) { return List.of(java.net.Proxy.NO_PROXY); }
        @Override public void connectFailed(URI uri, SocketAddress address, IOException failure) { }
    };

    private KeyTransport() { }

    /** A refusal. The message never contains the target or any key. */
    public static final class Refused extends IllegalArgumentException {
        Refused(String reason) { super("Key-carrying export refused: " + reason); }
    }

    /** An approved target. */
    public static final class Target {
        private final String scheme, host, path;
        private final int port;
        private final boolean plaintext, loopback;
        Target(String scheme, String host, int port, String path, boolean plaintext, boolean loopback) {
            this.scheme = scheme; this.host = host; this.port = port; this.path = path; this.plaintext = plaintext; this.loopback = loopback;
        }
        public boolean plaintext() { return plaintext; }
        /** Whether the host is one of Future AGI, which accepts the API key only together with the secret key. */
        boolean futureAgi() { return KeyTransport.futureAgi(host); }
        /** The endpoint for {@code suffix} (starting with "/"), on exactly the approved host. */
        public URI endpoint(String suffix) {
            try { return new URI(scheme + "://" + host + (port < 0 ? "" : ":" + port) + path + suffix); }
            catch (URISyntaxException e) { throw new Refused("the target is not a valid URL"); }
        }
    }

    /**
     * Decides whether keys may be sent to {@code url}.
     *
     * @param url the target as written
     * @param completePair false refuses every target; a caller that passes true for the API key alone sends only when {@link Target#futureAgi} is false
     * @param settings the settings to read FI_ALLOW_INSECURE_HTTP from (normally the environment); may be null
     * @param explicitInsecure the explicit option form of FI_ALLOW_INSECURE_HTTP=1; it comes before the setting
     * @throws Refused when the target may not receive keys
     */
    public static Target check(String url, boolean completePair, Map<String, String> settings, boolean explicitInsecure) {
        if (!completePair) throw new Refused("the key pair is incomplete");
        if (url == null || url.isEmpty()) throw new Refused("no target URL");
        String lower = url.toLowerCase(Locale.ROOT);
        boolean tls;
        int start;
        if (lower.startsWith("https://")) { tls = true; start = 8; }
        else if (lower.startsWith("http://")) { tls = false; start = 7; }
        else throw new Refused("the target scheme is not http or https");
        int end = url.length();
        for (int i = start; i < url.length(); i++) {
            char c = url.charAt(i);
            if (c == '/' || c == '?' || c == '#') { end = i; break; }
        }
        String authority = url.substring(start, end);
        // What stands in front of the last '@' is left out, and never sent.
        int at = authority.lastIndexOf('@');
        if (at >= 0) {
            if (readsLikeAHost(authority.substring(0, at))) throw new Refused("the target host is ambiguous");
            authority = authority.substring(at + 1);
            url = url.substring(0, start) + authority + url.substring(end);
            end = start + authority.length();
        }
        if (authority.isEmpty()) throw new Refused("the target has an empty authority");
        String written;
        if (authority.startsWith("[")) {
            int close = authority.indexOf(']');
            if (close < 0) throw new Refused("the target host is ambiguous");
            written = authority.substring(1, close);
            checkBracketedHost(written);
            checkPort(authority.substring(close + 1));
        } else {
            for (int i = 0; i < authority.length(); i++) {
                char c = authority.charAt(i);
                if (c == '\\' || c == '%' || c <= ' ' || c >= 0x7f) throw new Refused("the target host is ambiguous");
            }
            int colon = authority.indexOf(':');
            written = colon < 0 ? authority : authority.substring(0, colon);
            checkPort(colon < 0 ? "" : authority.substring(colon));
        }
        // After the authority an '@', a backslash or an escaped backslash can make another parser read a different host.
        String rest = url.substring(end);
        if (rest.indexOf('@') >= 0 || rest.indexOf('\\') >= 0 || rest.toLowerCase(Locale.ROOT).contains("%5c")) throw new Refused("the target path or query is ambiguous");
        if (written.isEmpty()) throw new Refused("the target has an empty host");
        URI parsed;
        try { parsed = new URI(url); } catch (URISyntaxException e) { throw new Refused("the target is not a valid URL"); }
        String parsedHost = parsed.getHost();
        int port = parsed.getPort();
        // java.net.URI reads no host from a name with an underscore (a common Docker Compose service name). The name is plain text that
        // every parser reads the same way, so the written form is used.
        if (parsedHost == null && plainNameWithUnderscore(written) && authority.equals(parsed.getRawAuthority())) {
            parsedHost = written;
            port = authority.length() > written.length() + 1 ? Integer.parseInt(authority.substring(written.length() + 1)) : -1;
        }
        if (parsedHost == null || parsed.getRawUserInfo() != null) throw new Refused("the target host is ambiguous");
        if (parsedHost.startsWith("[") && parsedHost.endsWith("]")) parsedHost = parsedHost.substring(1, parsedHost.length() - 1);
        if (!parsedHost.equalsIgnoreCase(written)) throw new Refused("the written and parsed hosts differ");
        boolean loopback = written.equals("localhost") || written.equals("127.0.0.1") || written.equals("::1");
        if (!tls && futureAgi(written)) {
            if (port != -1 && port != 80) throw new Refused("plaintext http to a Future AGI host is not allowed");
            tls = true; port = -1;
            warnOnce("The Future AGI address starts with http://. It is used as https://, so the keys and traces are encrypted. "
                + "Write https:// in your settings.");
        } else if (!tls && !loopback) {
            String setting = settings == null || settings.get(ALLOW_INSECURE_SETTING) == null ? "" : settings.get(ALLOW_INSECURE_SETTING).trim().toLowerCase(Locale.ROOT);
            if (!explicitInsecure && List.of("0", "false", "no", "off").contains(setting)) throw new Refused("plaintext http is switched off by " + ALLOW_INSECURE_SETTING);
            if (!explicitInsecure && !setting.equals("1")) {
                warnOnce("The trace collector address starts with http://, so your Future AGI keys and traces travel without encryption. "
                    + "Use https:// if your collector supports it; a later version may refuse http://. "
                    + "Set " + ALLOW_INSECURE_SETTING + "=1 to hide this warning, or =0 to refuse http://.");
            }
        }
        String host = written.indexOf(':') >= 0 ? "[" + written + "]" : written;
        String path = parsed.getRawPath() == null ? "" : parsed.getRawPath().replaceAll("/+$", "");
        return new Target(tls ? "https" : "http", host, port, path, !tls, loopback);
    }

    private static void warnOnce(String message) {
        if (WARNED.compareAndSet(false, true)) System.err.println("[traceai] " + message);
    }

    private static boolean futureAgi(String host) {
        String name = host.toLowerCase(Locale.ROOT);
        if (name.endsWith(".")) name = name.substring(0, name.length() - 1);
        return name.equals("futureagi.com") || name.endsWith(".futureagi.com");
    }

    /**
     * User information that a person or another parser can take for the host: a user name that is a loopback or Future AGI host, or a
     * backslash (also escaped), bracket, space or control character anywhere.
     */
    private static boolean readsLikeAHost(String user) {
        if (user.toLowerCase(Locale.ROOT).contains("%5c")) return true;
        for (int i = 0; i < user.length(); i++) {
            char c = user.charAt(i);
            if (c <= ' ' || c == 0x7f || c == '\\' || c == '[' || c == ']') return true;
        }
        int colon = user.indexOf(':');
        String name = decodeLenient(colon < 0 ? user : user.substring(0, colon));
        return futureAgi(name) || name.equalsIgnoreCase("localhost") || name.equals("127.0.0.1");
    }

    private static boolean plainNameWithUnderscore(String host) {
        for (int i = 0; i < host.length(); i++) {
            char c = host.charAt(i);
            if (!(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '.' || c == '_' || c == '-')) return false;
        }
        return host.indexOf('_') >= 0;
    }

    /**
     * The inside of an IPv6 literal. A zone is written {@code %25<zone>} and is the only percent escape allowed; the written host keeps it
     * exactly as the URL parser does. A zoned address is link-local and never loopback.
     */
    private static void checkBracketedHost(String inner) {
        int percent = inner.indexOf('%');
        String address = percent < 0 ? inner : inner.substring(0, percent);
        if (address.isEmpty()) throw new Refused("the target host is ambiguous");
        for (int i = 0; i < address.length(); i++) {
            char c = address.charAt(i);
            if (!(c == ':' || c == '.' || Character.digit(c, 16) >= 0)) throw new Refused("the target host is ambiguous");
        }
        if (percent < 0) return;
        if (!inner.startsWith("%25", percent) || inner.length() == percent + 3) throw new Refused("the target host is ambiguous");
        for (int i = percent + 3; i < inner.length(); i++) {
            char c = inner.charAt(i);
            if (!(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '.' || c == '_' || c == '-' || c == '~')) throw new Refused("the target host is ambiguous");
        }
    }

    private static void checkPort(String rest) {
        if (rest.isEmpty()) return;
        if (rest.charAt(0) != ':' || rest.length() > 6) throw new Refused("the target port is invalid");
        for (int i = 1; i < rest.length(); i++) if (rest.charAt(i) < '0' || rest.charAt(i) > '9') throw new Refused("the target port is invalid");
    }

    /** A client for key-carrying sends: never follows redirects, and uses the proxy of the JVM except to loopback. */
    public static HttpClient client(Target target, Duration connectTimeout) { return client(target, connectTimeout, null); }

    /** As {@link #client(Target, Duration)}, running on {@code executor} (which the caller shuts down with the exporter), when given. */
    public static HttpClient client(Target target, Duration connectTimeout, java.util.concurrent.Executor executor) {
        HttpClient.Builder builder = HttpClient.newBuilder().connectTimeout(connectTimeout).followRedirects(HttpClient.Redirect.NEVER);
        // Over plaintext the JDK client offers an upgrade to HTTP/2 with the first request, and some servers then drop its body.
        if (target.plaintext()) builder.version(HttpClient.Version.HTTP_1_1);
        if (target.plaintext() && target.loopback) builder.proxy(NO_PROXY);
        if (executor != null) builder.executor(executor);
        return builder.build();
    }

    /**
     * Posts {@code body} to an approved endpoint and gives the status code. When the collector closes a connection it kept open just as
     * the request arrives on it, the request is sent once more on a new connection (see {@link Send#again}). The JDK client cannot
     * address a host name with an underscore; such a request goes through {@link #postByName}, on {@code executor}.
     */
    public static CompletableFuture<Integer> post(HttpClient client, Executor executor, URI endpoint, Duration timeout, Map<String, String> headers, byte[] body) {
        return ask(client, executor, endpoint, timeout, headers, body).thenApply(Answer::status);
    }

    /**
     * What a collector answered; {@code location} is its Location header, or null, and {@code body} holds the first bytes of an answer that
     * is not a success, and is empty for a success.
     */
    record Answer(int status, String location, byte[] body) { }

    /** As {@link #post}, and gives the whole answer. */
    static CompletableFuture<Answer> ask(HttpClient client, Executor executor, URI endpoint, Duration timeout, Map<String, String> headers, byte[] body) {
        if (endpoint.getHost() == null) {
            return CompletableFuture.supplyAsync(() -> {
                try { return askByName(endpoint, timeout, headers, body, true); } catch (IOException failure) { throw new java.io.UncheckedIOException(failure); }
            }, executor);
        }
        Send first = new Send(client, endpoint, timeout, headers, body);
        return client.sendAsync(first.request, first).exceptionallyCompose(failure -> {
            Send again = first.again(failure instanceof java.util.concurrent.CompletionException && failure.getCause() != null ? failure.getCause() : failure);
            return again == null ? CompletableFuture.failedFuture(failure) : client.sendAsync(again.request, again);
        }).thenApply(answer -> new Answer(answer.statusCode(), answer.headers().firstValue("Location").orElse(null), answer.body()));
    }

    /**
     * The address to send to after a redirect. Only 307 and 308 are followed, because they keep the method and the body, and only on the same
     * host, on any port, never from https to http. The host is copied from {@code from}, not from the answer, so no difference between two
     * URL parsers can take the keys to another host.
     *
     * @throws Refused when the redirect is not followed; the message says why
     */
    static URI redirect(URI from, Answer answer) {
        String redirect = "the redirect (HTTP " + answer.status() + ") ";
        if (answer.status() != 307 && answer.status() != 308) throw new Refused(redirect + "is not followed, only 307 and 308 are");
        String location = answer.location() == null ? "" : answer.location();
        if (location.isEmpty()) throw new Refused(redirect + "names no valid address");
        // URI.resolve drops the last part of the path when the reference is only a query.
        if (location.startsWith("?")) location = from.getRawPath() + location;
        URI to;
        try { to = from.resolve(new URI(location)); }
        catch (URISyntaxException e) { throw new Refused(redirect + "names no valid address"); }
        String host = hostOf(from.getRawAuthority()), authority = to.getRawAuthority();
        boolean tls = "https".equalsIgnoreCase(to.getScheme());
        if (authority == null || !tls && !"http".equalsIgnoreCase(to.getScheme())) throw new Refused(redirect + "names no valid address");
        if (!hostOf(authority).equalsIgnoreCase(host)) throw new Refused(redirect + "leads to another host");
        if (!tls && from.getScheme().equals("https")) throw new Refused(redirect + "leads from https to http");
        String port = authority.substring(host.length());
        checkPort(port);
        return URI.create((tls ? "https://" : "http://") + host + port + (to.getRawPath().isEmpty() ? "/" : to.getRawPath())
            + (to.getRawQuery() == null ? "" : "?" + to.getRawQuery()));
    }

    private static String hostOf(String authority) {
        int colon = authority.lastIndexOf(':');
        return colon > authority.lastIndexOf(']') ? authority.substring(0, colon) : authority;
    }

    private static final byte[] NO_BYTES = new byte[0];
    private static final int MAX_BODY = 64 * 1024;

    private static boolean success(int status) { return status >= 200 && status < 300; }

    /**
     * Reads the first bytes of a body. The timeout of a request ends with the headers of its answer, so a body that stops half way has a
     * limit of its own.
     */
    private static final class FirstBytes implements HttpResponse.BodySubscriber<byte[]> {
        private final CompletableFuture<byte[]> body = new CompletableFuture<>();
        private final java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
        private Flow.Subscription subscription;
        @Override public CompletableFuture<byte[]> getBody() { return body; }
        @Override public synchronized void onSubscribe(Flow.Subscription given) {
            subscription = given;
            CompletableFuture.delayedExecutor(5, TimeUnit.SECONDS).execute(this::stop);
            given.request(Long.MAX_VALUE);
        }
        @Override public synchronized void onNext(List<ByteBuffer> parts) {
            for (ByteBuffer part : parts) {
                byte[] read = new byte[Math.min(part.remaining(), MAX_BODY - bytes.size())];
                part.get(read);
                bytes.writeBytes(read);
            }
            if (bytes.size() == MAX_BODY) stop();
        }
        @Override public void onError(Throwable failure) { onComplete(); }
        @Override public synchronized void onComplete() { body.complete(bytes.toByteArray()); }
        private synchronized void stop() {
            if (body.isDone()) return;
            subscription.cancel();
            onComplete();
        }
    }

    /** As {@link #post}, on the calling thread. */
    public static int postNow(HttpClient client, URI endpoint, Duration timeout, Map<String, String> headers, byte[] body) throws IOException, InterruptedException {
        if (endpoint.getHost() == null) return postByName(endpoint, timeout, headers, body);
        Send first = new Send(client, endpoint, timeout, headers, body);
        try {
            return client.send(first.request, first).statusCode();
        } catch (IOException failure) {
            Send again = first.again(failure);
            if (again == null) throw failure;
            return client.send(again.request, again).statusCode();
        }
    }

    /** The clients whose last request was answered: their next request may go out on a connection that was kept open. */
    private static final java.util.Set<HttpClient> ANSWERED = java.util.Collections.synchronizedSet(java.util.Collections.newSetFromMap(new java.util.WeakHashMap<>()));

    /** One request on its way. It is its own body handler, which the client calls once the status of the answer is there. */
    private static final class Send implements HttpResponse.BodyHandler<byte[]> {
        private final HttpClient client;
        private final URI endpoint;
        private final Map<String, String> headers;
        private final byte[] body;
        private final long end;
        private final boolean mayUseAKeptConnection;
        private volatile boolean answered;
        final HttpRequest request;

        Send(HttpClient client, URI endpoint, Duration timeout, Map<String, String> headers, byte[] body) {
            this.client = client; this.endpoint = endpoint; this.headers = headers; this.body = body;
            this.end = System.nanoTime() + timeout.toNanos();
            this.mayUseAKeptConnection = ANSWERED.contains(client);
            HttpRequest.Builder builder = HttpRequest.newBuilder(endpoint).timeout(timeout).POST(HttpRequest.BodyPublishers.ofByteArray(body));
            headers.forEach(builder::header);
            this.request = builder.build();
        }

        @Override public HttpResponse.BodySubscriber<byte[]> apply(HttpResponse.ResponseInfo answer) {
            answered = true;
            ANSWERED.add(client);
            return success(answer.statusCode()) ? HttpResponse.BodySubscribers.replacing(NO_BYTES) : new FirstBytes();
        }

        /**
         * The second and last send of the same request in the time that is left, or null when there is none. The JDK client repeats only
         * GET and HEAD after a kept connection was closed; the HTTP client of the OpenTelemetry exporter repeats a POST too. As there, a
         * request on a new connection, a timeout, a failure to connect and a started answer do not lead to a repeat.
         */
        Send again(Throwable failure) {
            ANSWERED.remove(client);
            long left = end - System.nanoTime();
            boolean closed = failure instanceof IOException && !(failure instanceof java.net.http.HttpTimeoutException)
                && !(failure instanceof java.net.ConnectException) && !(failure instanceof javax.net.ssl.SSLException);
            return closed && mayUseAKeptConnection && !answered && left > 0 ? new Send(client, endpoint, Duration.ofNanos(left), headers, body) : null;
        }
    }

    /** One POST with the JDK's URL connection: no redirect is followed and nothing is sent twice. It uses the proxy of the JVM. */
    public static int postByName(URI endpoint, Duration timeout, Map<String, String> headers, byte[] body) throws IOException {
        return askByName(endpoint, timeout, headers, body, false).status();
    }

    private static Answer askByName(URI endpoint, Duration timeout, Map<String, String> headers, byte[] body, boolean readBody) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) endpoint.toURL().openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout((int) timeout.toMillis());
            connection.setReadTimeout((int) timeout.toMillis());
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setFixedLengthStreamingMode(body.length);
            headers.forEach(connection::setRequestProperty);
            try (java.io.OutputStream out = connection.getOutputStream()) { out.write(body); }
            int status = connection.getResponseCode();
            return new Answer(status, connection.getHeaderField("Location"), readBody && !success(status) ? firstBytes(connection) : NO_BYTES);
        } finally { connection.disconnect(); }
    }

    private static byte[] firstBytes(HttpURLConnection connection) {
        // The error stream is there from status 400 on.
        try (java.io.InputStream in = connection.getErrorStream()) { return in == null ? NO_BYTES : in.readNBytes(MAX_BODY); }
        catch (IOException unreadable) { return NO_BYTES; }
    }

    /** A daemon executor for one exporter's client. */
    public static java.util.concurrent.ExecutorService newExecutor() {
        java.util.concurrent.atomic.AtomicInteger count = new java.util.concurrent.atomic.AtomicInteger();
        return java.util.concurrent.Executors.newCachedThreadPool(runnable -> {
            Thread thread = new Thread(runnable, "traceai-export-" + count.incrementAndGet()); thread.setDaemon(true); return thread;
        });
    }

    /** Releases a client and its executor: the JDK's own shutdown where the client has one (JDK 21), and the executor always. */
    public static void release(HttpClient client, java.util.concurrent.ExecutorService executor) {
        try { HttpClient.class.getMethod("shutdownNow").invoke(client); } catch (ReflectiveOperationException | RuntimeException unavailable) { /* JDK 17 */ }
        if (executor != null) executor.shutdownNow();
    }

    /**
     * The sends of one exporter that are in flight. Flush and shutdown wait for them, up to a limit, and report failure when one is
     * still running; after {@link #close()} no send begins.
     */
    public static final class Sends {
        private final Object lock = new Object();
        private int inFlight;
        private boolean closed;
        /** Starts a send; false (send nothing) once closed. */
        public boolean begin() { synchronized (lock) { if (closed) return false; inFlight++; return true; } }
        public void end() { synchronized (lock) { inFlight--; lock.notifyAll(); } }
        /** Waits until no send is in flight; false when one still is after {@code limit}. */
        public boolean awaitIdle(Duration limit) {
            long deadline = System.nanoTime() + limit.toNanos();
            synchronized (lock) {
                while (inFlight > 0) {
                    long left = deadline - System.nanoTime();
                    if (left <= 0) return false;
                    try { TimeUnit.NANOSECONDS.timedWait(lock, left); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); return false; }
                }
                return true;
            }
        }
        public void close() { synchronized (lock) { closed = true; } }
        public boolean closed() { synchronized (lock) { return closed; } }
    }

    /** A 3xx answer to a key-carrying request is a refusal; nothing is sent to the redirect target. */
    public static void checkStatus(int status) {
        if (status >= 300 && status < 400) throw new Refused("the collector answered with a redirect");
    }

    /**
     * Refuses a configuration whose ambient OTLP headers (OTEL_EXPORTER_OTLP_HEADERS, OTEL_EXPORTER_OTLP_TRACES_HEADERS in
     * {@code env}) name a Future AGI key header (X-Api-Key, X-Secret-Key: any case, trimmed, percent-decoded, in any comma-separated
     * pair) or carry a Future AGI key value ({@code fiValues}, as written or percent-decoded). Another vendor's values and other
     * credential variables are not judged. A variable that cannot be parsed fails closed only when {@code fiValues} is not empty.
     * The message names no value.
     */
    public static void checkAmbientHeaders(Map<String, String> env, Collection<String> fiValues) {
        if (env == null) return;
        List<String> keys = new java.util.ArrayList<>();
        if (fiValues != null) for (String value : fiValues) if (value != null && value.trim().length() >= 8) { keys.add(value); keys.add(value.trim()); }
        boolean configured = fiValues != null && !fiValues.isEmpty();
        for (String variable : new String[] {"OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"}) {
            String raw = env.get(variable);
            if (raw == null || raw.isBlank()) continue;
            boolean malformed = false;
            for (String pair : raw.split(",", -1)) {
                String trimmed = pair.trim();
                int equals = trimmed.indexOf('=');
                String name = equals < 0 ? "" : trimmed.substring(0, equals).trim();
                String decoded = decode(name);
                if (equals < 0 || name.isEmpty() || decoded == null) { malformed = true; continue; }
                String lower = decoded.trim().toLowerCase(Locale.ROOT);
                if (lower.equals("x-api-key") || lower.equals("x-secret-key") || name.toLowerCase(Locale.ROOT).equals("x-api-key") || name.toLowerCase(Locale.ROOT).equals("x-secret-key"))
                    throw new Refused("ambient OTLP headers name a Future AGI key header");
                if (decode(trimmed.substring(equals + 1).trim()) == null) malformed = true;
            }
            String whole = decodeLenient(raw);
            for (String key : keys) {
                if (raw.contains(key) || whole.contains(key)) throw new Refused("ambient OTLP headers carry a Future AGI key");
            }
            if (malformed && configured) throw new Refused("ambient OTLP headers cannot be read while Future AGI keys are configured");
        }
    }

    /** Percent-decodes (UTF-8); null when an escape is malformed. */
    private static String decode(String text) {
        try { return java.net.URLDecoder.decode(text.replace("+", "%2B"), java.nio.charset.StandardCharsets.UTF_8); }
        catch (IllegalArgumentException malformed) { return null; }
    }

    /** Percent-decodes what can be decoded and keeps a malformed escape as written. */
    private static String decodeLenient(String text) {
        String decoded = decode(text);
        if (decoded != null) return decoded;
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '%' && i + 2 < text.length() + 0 && Character.digit(text.charAt(i + 1), 16) >= 0 && Character.digit(text.charAt(i + 2), 16) >= 0) {
                out.append((char) Integer.parseInt(text.substring(i + 1, i + 3), 16)); i += 2;
            } else out.append(c);
        }
        return out.toString();
    }

    /** Test hook: allows the one-per-process warning to be observed again. */
    public static void resetWarningForTest() { WARNED.set(false); }
}
