package ai.traceai;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.api.GlobalOpenTelemetry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.NullAndEmptySource;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** What leaves the process, and what does not, when TraceAI owns the exporter. */
class KeyTransportWireTest {
    private final List<HttpServer> servers = new CopyOnWriteArrayList<>();
    private final List<String> keysSeen = new CopyOnWriteArrayList<>();
    private final List<String> headersSeen = new CopyOnWriteArrayList<>();
    private String oldProxyHost, oldProxyPort, oldNonProxy;
    private PrintStream originalErr;
    private ByteArrayOutputStream err;

    @BeforeEach void setUp() {
        TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); KeyTransport.resetWarningForTest();
        oldProxyHost = System.getProperty("http.proxyHost"); oldProxyPort = System.getProperty("http.proxyPort"); oldNonProxy = System.getProperty("http.nonProxyHosts");
        originalErr = System.err; err = new ByteArrayOutputStream(); System.setErr(new PrintStream(err, true));
    }
    @AfterEach void tearDown() {
        System.setErr(originalErr);
        TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); KeyTransport.resetWarningForTest();
        servers.forEach(s -> s.stop(0));
        restore("http.proxyHost", oldProxyHost); restore("http.proxyPort", oldProxyPort); restore("http.nonProxyHosts", oldNonProxy);
    }
    private static void restore(String key, String value) { if (value == null) System.clearProperty(key); else System.setProperty(key, value); }

    private HttpServer server(String address, int status, String location, AtomicInteger hits) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getByName(address), 0), 0);
        server.createContext("/", exchange -> {
            try (exchange) {
                hits.incrementAndGet();
                String key = exchange.getRequestHeaders().getFirst("X-Api-Key");
                if (key != null) keysSeen.add(key);
                headersSeen.add(exchange.getProtocol() + " " + exchange.getRequestHeaders().keySet());
                exchange.getRequestBody().readAllBytes();
                if (location != null) exchange.getResponseHeaders().set("Location", location);
                exchange.sendResponseHeaders(status, -1);
            }
        });
        server.start(); servers.add(server);
        return server;
    }
    private static String url(HttpServer server) { return "http://" + server.getAddress().getAddress().getHostAddress() + ":" + server.getAddress().getPort(); }
    private static void exportOneSpan() {
        TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
        TraceAI.shutdown();
    }
    private static TraceConfig.Builder config(String baseUrl) {
        return TraceConfig.builder().baseUrl(baseUrl).apiKey("synthetic-api-key").secretKey("synthetic-secret-key").projectName("p").exportIntervalMs(60000);
    }

    @Test void futureAgiOverPlaintextIsRefusedBeforeAnyExporterExists() {
        assertThatThrownBy(() -> TraceAI.init(config("http://api.futureagi.com:8080").build())).isInstanceOf(KeyTransport.Refused.class);
        assertThatThrownBy(() -> TraceAI.init(config("http://api.futureagi.com.:8080").allowInsecureHttp(true).build())).isInstanceOf(KeyTransport.Refused.class);
        assertThat(TraceAI.isInitialized()).isFalse();
    }

    @Test void disagreeingTargetsAreRefusedByInit() {
        for (String target : new String[] {"http://127.0.0.1\\@evil.example", "http://localhost%5C@evil.example", "https://api.futureagi.com@evil.example", "http:///x"})
            assertThatThrownBy(() -> TraceAI.init(config(target).allowInsecureHttp(true).build())).isInstanceOf(KeyTransport.Refused.class);
        assertThat(TraceAI.isInitialized()).isFalse();
    }

    @Test void selfHostedPlaintextSendsWithOneWarningAndCanBeRefused() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.2", 200, null, hits);
        assertThatThrownBy(() -> TraceAI.initWithEnvironment(config(url(target)).build(), Map.of("FI_ALLOW_INSECURE_HTTP", "0"))).isInstanceOf(KeyTransport.Refused.class);
        assertThat(hits).hasValue(0);
        TraceAI.initWithEnvironment(config(url(target)).build(), Map.of());
        exportOneSpan();
        assertThat(hits).hasValue(1);
        assertThat(err.toString().lines().filter(line -> line.contains("without encryption"))).hasSize(1);
    }

    @Test void plaintextOffersNoProtocolUpgradeAndSendsNoUserInformation() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        for (String user : new String[] {"", "john.doe:pass@"}) {
            for (String address : new String[] {"127.0.0.1", "127.0.0.2"}) {
                HttpServer target = server(address, 200, null, hits);
                TraceAI.init(config(url(target).replace("http://", "http://" + user)).allowInsecureHttp(true).build());
                exportOneSpan();
                assertThat(headersSeen.get(headersSeen.size() - 1)).startsWith("HTTP/1.1").doesNotContainIgnoringCase("upgrade")
                    .doesNotContainIgnoringCase("http2-settings").doesNotContainIgnoringCase("authorization");
            }
        }
        assertThat(hits).hasValue(4);
    }

    @Test void plaintextUsesTheProxyOfTheJvmExceptToLoopback() throws Exception {
        AtomicInteger hits = new AtomicInteger(), proxied = new AtomicInteger();
        HttpServer loopback = server("127.0.0.1", 200, null, hits);
        HttpServer proxy = server("127.0.0.1", 200, null, proxied);
        System.setProperty("http.proxyHost", "127.0.0.1"); System.setProperty("http.proxyPort", String.valueOf(proxy.getAddress().getPort()));
        System.setProperty("http.nonProxyHosts", "");
        // Neither name exists: only the proxy can answer.
        for (String url : new String[] {"http://collector.invalid:4318", "http://otel_collector.invalid:4318"}) {
            TraceAI.init(config(url).allowInsecureHttp(true).build());
            exportOneSpan();
        }
        assertThat(proxied).hasValue(2);
        TraceAI.init(config(url(loopback)).build());
        exportOneSpan();
        assertThat(hits).hasValue(1);
        assertThat(proxied).hasValue(2);
        assertThat(keysSeen).containsExactly("synthetic-api-key", "synthetic-api-key", "synthetic-api-key");
        assertThat(err.toString()).doesNotContain("without encryption");
    }

    @Test void aNameWithAnUnderscoreFollowsNoRedirectAndReportsTheStatus() throws Exception {
        AtomicInteger first = new AtomicInteger(), second = new AtomicInteger();
        HttpServer elsewhere = server("127.0.0.1", 200, null, second);
        HttpServer proxy = server("127.0.0.1", 307, url(elsewhere) + "/x", first);
        System.setProperty("http.proxyHost", "127.0.0.1"); System.setProperty("http.proxyPort", String.valueOf(proxy.getAddress().getPort()));
        System.setProperty("http.nonProxyHosts", "");
        int status = KeyTransport.postByName(java.net.URI.create("http://otel_collector.invalid:4318/t"), java.time.Duration.ofSeconds(5), Map.of("X-Api-Key", "k"), new byte[] {1});
        assertThat(status).isEqualTo(307);
        assertThat(first).hasValue(1);
        assertThat(second).hasValue(0);
    }

    @Test void aRedirectToAnotherHostIsNotFollowedAndTheKeysGoNowhereElse() throws Exception {
        AtomicInteger first = new AtomicInteger(), second = new AtomicInteger();
        HttpServer elsewhere = server("127.0.0.1", 200, null, second);
        HttpServer origin = server("127.0.0.1", 307, "http://localhost:" + elsewhere.getAddress().getPort() + "/tracer/v1/traces", first);
        TraceAI.init(config(url(origin)).build());
        exportOneSpan();
        assertThat(first).hasValue(1);
        assertThat(second).hasValue(0);
        assertThat(keysSeen).containsExactly("synthetic-api-key");
    }

    @ParameterizedTest @NullAndEmptySource
    void anotherCollectorGetsTheSpansWithTheApiKeyAlone(String secretKey) throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.1", 200, null, hits);
        TraceAI.init(config(url(target)).secretKey(secretKey).build());
        exportOneSpan();
        assertThat(hits).hasValue(1);
        assertThat(keysSeen).containsExactly("synthetic-api-key");
    }

    @Test void aFutureAgiHostGetsNothingWithTheApiKeyAloneAndNoCollectorWithoutOne() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.1", 200, null, hits);
        try (java.net.ServerSocket proxy = new java.net.ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"))) {
            System.setProperty("https.proxyHost", "127.0.0.1"); System.setProperty("https.proxyPort", String.valueOf(proxy.getLocalPort()));
            try {
                TraceAI.init(config("https://api.futureagi.com").secretKey(null).build());
                exportOneSpan();
            } finally { System.clearProperty("https.proxyHost"); System.clearProperty("https.proxyPort"); }
            proxy.setSoTimeout(200);
            assertThatThrownBy(proxy::accept).isInstanceOf(java.net.SocketTimeoutException.class);
        }
        TraceAI.init(config(url(target)).apiKey(" ").build());
        exportOneSpan();
        assertThat(hits).hasValue(0);
    }

    @Test void literalLoopbackPlaintextStillExports() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.1", 200, null, hits);
        TraceAI.init(config(url(target)).build());
        exportOneSpan();
        assertThat(hits).hasValue(1);
        assertThat(err.toString()).doesNotContain("FI_ALLOW_INSECURE_HTTP");
    }

    @Test void anHttpsExportKeepsTheJdkProxySettings() throws Exception {
        List<String> connects = new CopyOnWriteArrayList<>();
        try (java.net.ServerSocket proxy = new java.net.ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"))) {
            Thread acceptor = new Thread(() -> {
                try (java.net.Socket socket = proxy.accept()) {
                    String line = new java.io.BufferedReader(new java.io.InputStreamReader(socket.getInputStream())).readLine();
                    connects.add(line);
                    // An answer that is not followed by another try.
                    socket.getOutputStream().write("HTTP/1.1 407 No\r\nProxy-Authenticate: Basic realm=\"x\"\r\nContent-Length: 0\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                } catch (IOException ignored) { }
            });
            acceptor.setDaemon(true); acceptor.start();
            System.setProperty("https.proxyHost", "127.0.0.1"); System.setProperty("https.proxyPort", String.valueOf(proxy.getLocalPort()));
            System.setProperty("http.nonProxyHosts", "");
            try {
                TraceAI.init(config("https://api.futureagi.com").build());
                exportOneSpan();
                acceptor.join(10000);
            } finally { System.clearProperty("https.proxyHost"); System.clearProperty("https.proxyPort"); }
        }
        assertThat(connects).hasSize(1);
        assertThat(connects.get(0)).startsWith("CONNECT api.futureagi.com:443");
    }
}
