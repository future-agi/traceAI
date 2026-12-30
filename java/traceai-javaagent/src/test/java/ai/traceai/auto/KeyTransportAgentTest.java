package ai.traceai.auto;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import org.junit.jupiter.api.*;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.util.*;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

/** What the agent's exporter sends, and what it never sends, for each key-transport rule. */
class KeyTransportAgentTest {
    final List<HttpServer> servers = new CopyOnWriteArrayList<>();
    final List<String> keys = new CopyOnWriteArrayList<>(), headers = new CopyOnWriteArrayList<>();
    String oldHost, oldPort, oldNonProxy;
    PrintStream originalErr; ByteArrayOutputStream err;

    @BeforeEach void setUp() {
        ai.traceai.KeyTransport.resetWarningForTest();
        oldHost = System.getProperty("http.proxyHost"); oldPort = System.getProperty("http.proxyPort"); oldNonProxy = System.getProperty("http.nonProxyHosts");
        originalErr = System.err; err = new ByteArrayOutputStream(); System.setErr(new PrintStream(err, true));
    }
    @AfterEach void tearDown() {
        System.setErr(originalErr); ai.traceai.KeyTransport.resetWarningForTest();
        servers.forEach(s -> s.stop(0));
        restore("http.proxyHost", oldHost); restore("http.proxyPort", oldPort); restore("http.nonProxyHosts", oldNonProxy);
    }
    static void restore(String key, String value) { if (value == null) System.clearProperty(key); else System.setProperty(key, value); }

    HttpServer server(String address, int status, String location, AtomicInteger hits) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getByName(address), 0), 0);
        server.createContext("/", exchange -> {
            try (exchange) {
                hits.incrementAndGet();
                String key = exchange.getRequestHeaders().getFirst("X-Api-Key");
                if (key != null) keys.add(key);
                headers.add(exchange.getProtocol() + " " + exchange.getRequestHeaders().keySet().toString().toLowerCase(Locale.ROOT));
                exchange.getRequestBody().readAllBytes();
                if (location != null) exchange.getResponseHeaders().set("Location", location);
                exchange.sendResponseHeaders(status, -1);
            }
        });
        server.start(); servers.add(server);
        return server;
    }
    static String url(HttpServer server) { return "http://" + server.getAddress().getAddress().getHostAddress() + ":" + server.getAddress().getPort(); }
    static List<SpanData> spans() {
        InMemorySpanExporter memory = InMemorySpanExporter.create();
        try (SdkTracerProvider provider = SdkTracerProvider.builder().addSpanProcessor(SimpleSpanProcessor.create(memory)).build()) {
            provider.get("test").spanBuilder("probe").startSpan().end();
            return memory.getFinishedSpanItems();
        }
    }
    static OtlpJsonExporter exporter(String base, Map<String, Object> extra, Map<String, String> env) {
        Map<String, Object> options = new LinkedHashMap<>(Map.of("api_key", "agent-api-key", "secret_key", "agent-secret-key", "base_url", base));
        options.putAll(extra);
        return new OtlpJsonExporter(AutoConfig.resolve(options, env));
    }

    @Test void theTracesUrlMayHoldTheFullAddressAndIsNamedWhenItIsRefused() throws Exception {
        List<String> paths = new CopyOnWriteArrayList<>();
        HttpServer collector = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        collector.createContext("/", exchange -> { try (exchange) { paths.add(exchange.getRequestURI().toString()); exchange.getRequestBody().readAllBytes(); exchange.sendResponseHeaders(200, -1); } });
        collector.start(); servers.add(collector);
        Map<String, Object> keys = Map.of("api_key", "agent-api-key", "secret_key", "agent-secret-key");
        for (String path : List.of("", "/tracer/v1/traces", "/v1/traces/", "/otel/v1/traces?tenant=a"))
            assertTrue(new OtlpJsonExporter(AutoConfig.resolve(keys, Map.of("FI_TRACES_URL", url(collector) + path))).export(spans()).isSuccess(), path);
        assertEquals(List.of("/tracer/v1/traces", "/tracer/v1/traces", "/tracer/v1/traces", "/otel/tracer/v1/traces?tenant=a"), paths);
        for (String address : List.of("collector:4318", "ftp://collector")) {
            var refused = assertThrows(ai.traceai.KeyTransport.Refused.class, () -> AutoConfig.resolve(keys, Map.of("FI_TRACES_URL", address)).checkKeyTransport());
            assertTrue(refused.getMessage().startsWith("FI_TRACES_URL: ") && !refused.getMessage().contains("collector"), refused.getMessage());
            var other = new LinkedHashMap<>(keys); other.put("base_url", address);
            refused = assertThrows(ai.traceai.KeyTransport.Refused.class, () -> AutoConfig.resolve(other, Map.of("FI_TRACES_URL", "http://localhost:1")).checkKeyTransport());
            assertFalse(refused.getMessage().contains("FI_TRACES_URL"), refused.getMessage());
        }
    }

    @Test void futureAgiOverPlaintextIsRefusedWithAndWithoutOptIn() {
        for (String base : List.of("http://api.futureagi.com:8080", "http://api.futureagi.com.:4318", "http://eu.api.futureagi.com:443")) {
            OtlpJsonExporter plain = exporter(base, Map.of(), Map.of());
            assertFalse(plain.export(spans()).isSuccess());
            assertTrue(plain.lastExport.startsWith("refused"), plain.lastExport);
            OtlpJsonExporter opted = exporter(base, Map.of("allow_insecure_http", "1"), Map.of("FI_ALLOW_INSECURE_HTTP", "1"));
            assertFalse(opted.export(spans()).isSuccess());
            assertTrue(opted.lastExport.startsWith("refused"), opted.lastExport);
        }
    }

    @Test void disagreeingTargetsAreRefused() {
        for (String base : List.of("http://127.0.0.1\\@evil.example", "http://localhost%5C@evil.example", "https://api.futureagi.com@evil.example", "http:///x", "http://localhost:80@evil.example")) {
            OtlpJsonExporter exporter = exporter(base, Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "1"));
            assertFalse(exporter.export(spans()).isSuccess(), base);
            assertTrue(exporter.lastExport.startsWith("refused"), exporter.lastExport);
        }
    }

    @Test void selfHostedPlaintextCanBeRefusedAndThenSendsNothing() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.2", 200, null, hits);
        for (OtlpJsonExporter exporter : List.of(exporter(url(target), Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "0")), exporter(url(target), Map.of("allow_insecure_http", false), Map.of()))) {
            assertFalse(exporter.export(spans()).isSuccess());
            assertTrue(exporter.lastExport.startsWith("refused"), exporter.lastExport);
        }
        assertEquals(0, hits.get());
    }

    @Test void selfHostedPlaintextSendsAndWarnsOnce() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.2", 200, null, hits);
        OtlpJsonExporter exporter = exporter(url(target), Map.of(), Map.of());
        assertTrue(exporter.export(spans()).isSuccess());
        assertTrue(exporter.export(spans()).isSuccess());
        assertEquals(2, hits.get());
        assertEquals(1, err.toString().lines().filter(line -> line.contains("without encryption")).count());
    }

    @Test void plaintextOffersNoProtocolUpgradeAndSendsNoUserInformation() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        for (String user : List.of("", "john.doe:pass@", "token@")) {
            assertTrue(exporter(url(server("127.0.0.2", 200, null, hits)).replace("http://", "http://" + user), Map.of(), Map.of()).export(spans()).isSuccess(), user);
            String seen = headers.get(headers.size() - 1);
            assertTrue(seen.startsWith("HTTP/1.1") && !seen.contains("upgrade") && !seen.contains("http2-settings") && !seen.contains("authorization"), seen);
        }
        assertEquals(3, hits.get());
    }

    @Test void aBatchArrivesOnceWhenTheCollectorClosesTheKeptConnection() throws Exception {
        AtomicInteger answered = new AtomicInteger();
        try (java.net.ServerSocket server = new java.net.ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))) {
            Thread accept = new Thread(() -> {
                while (!server.isClosed()) {
                    // One answer for each connection; it is closed without an answer when the next request arrives on it.
                    try (java.net.Socket socket = server.accept()) {
                        var in = socket.getInputStream();
                        StringBuilder head = new StringBuilder();
                        while (head.indexOf("\r\n\r\n") < 0) head.append((char) in.read());
                        String text = head.toString().toLowerCase(Locale.ROOT);
                        int start = text.indexOf("content-length:") + 15;
                        in.readNBytes(Integer.parseInt(text.substring(start, text.indexOf("\r\n", start)).trim()));
                        answered.incrementAndGet();
                        socket.getOutputStream().write("HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                        in.read();
                    } catch (IOException closed) { /* the next connection */ }
                }
            });
            accept.setDaemon(true); accept.start();
            OtlpJsonExporter exporter = exporter("http://127.0.0.1:" + server.getLocalPort(), Map.of(), Map.of());
            for (int i = 0; i < 5; i++) assertTrue(exporter.export(spans()).isSuccess(), exporter.lastExport);
            assertEquals(5, answered.get());
            exporter.shutdown();
        }
    }

    @Test void plaintextUsesTheProxyOfTheJvmExceptToLoopback() throws Exception {
        AtomicInteger hits = new AtomicInteger(), proxied = new AtomicInteger();
        HttpServer loopback = server("127.0.0.1", 200, null, hits);
        HttpServer proxy = server("127.0.0.1", 200, null, proxied);
        System.setProperty("http.proxyHost", "127.0.0.1"); System.setProperty("http.proxyPort", String.valueOf(proxy.getAddress().getPort()));
        System.setProperty("http.nonProxyHosts", "");
        // Neither name exists: only the proxy can answer. The JDK client cannot address the second one.
        for (String base : List.of("http://collector.invalid:4318", "http://otel_collector.invalid:4318"))
            assertTrue(exporter(base, Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "1")).export(spans()).isSuccess(), base);
        assertEquals(2, proxied.get());
        assertTrue(exporter(url(loopback), Map.of(), Map.of()).export(spans()).isSuccess());
        assertEquals(1, hits.get()); assertEquals(2, proxied.get());
        assertFalse(err.toString().contains("without encryption"));
    }

    @Test void theExplicitOptionIsTheSameOptIn() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.2", 200, null, hits);
        assertTrue(exporter(url(target), Map.of("allow_insecure_http", "1"), Map.of("FI_ALLOW_INSECURE_HTTP", "0")).export(spans()).isSuccess());
        assertEquals(1, hits.get());
        assertFalse(err.toString().contains("without encryption"));
    }

    @Test void aRedirectIsRefusedAndNothingReachesTheRedirectTarget() throws Exception {
        AtomicInteger first = new AtomicInteger(), second = new AtomicInteger();
        HttpServer elsewhere = server("127.0.0.1", 200, null, second);
        HttpServer origin = server("127.0.0.1", 307, url(elsewhere) + "/tracer/v1/traces", first);
        OtlpJsonExporter exporter = exporter(url(origin), Map.of(), Map.of());
        assertFalse(exporter.export(spans()).isSuccess());
        assertEquals("refused (redirect)", exporter.lastExport);
        assertEquals(1, first.get()); assertEquals(0, second.get());
        assertEquals(List.of("agent-api-key"), keys);
    }

    @Test void literalLoopbackPlaintextNeedsNoOptIn() throws Exception {
        AtomicInteger hits = new AtomicInteger();
        HttpServer target = server("127.0.0.1", 200, null, hits);
        assertTrue(exporter(url(target), Map.of(), Map.of()).export(spans()).isSuccess());
        assertEquals(1, hits.get());
        assertFalse(err.toString().contains("FI_ALLOW_INSECURE_HTTP"));
    }

    @Test void anHttpsExportKeepsTheJdkProxySettings() throws Exception {
        List<String> connects = new CopyOnWriteArrayList<>();
        try (java.net.ServerSocket proxy = new java.net.ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"))) {
            Thread acceptor = new Thread(() -> {
                try (java.net.Socket socket = proxy.accept()) {
                    connects.add(new java.io.BufferedReader(new java.io.InputStreamReader(socket.getInputStream())).readLine());
                } catch (IOException ignored) { }
            });
            acceptor.setDaemon(true); acceptor.start();
            System.setProperty("https.proxyHost", "127.0.0.1"); System.setProperty("https.proxyPort", String.valueOf(proxy.getLocalPort()));
            System.setProperty("http.nonProxyHosts", "");
            try {
                exporter("https://api.futureagi.com", Map.of(), Map.of()).export(spans());
                acceptor.join(10000);
            } finally { System.clearProperty("https.proxyHost"); System.clearProperty("https.proxyPort"); }
        }
        assertEquals(1, connects.size());
        assertTrue(connects.get(0).startsWith("CONNECT api.futureagi.com:443"), connects.get(0));
    }
}
