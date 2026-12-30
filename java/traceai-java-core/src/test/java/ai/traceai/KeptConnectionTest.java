package ai.traceai;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpTimeoutException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** A collector closes a connection it kept open at the moment the next request arrives on it. */
class KeptConnectionTest {
    /** The bodies of the requests that were answered, and the number of all requests that arrived. */
    private final List<String> accepted = new CopyOnWriteArrayList<>(), arrived = new CopyOnWriteArrayList<>();
    private volatile boolean closeNewConnections, holdNewConnections, answerIsCut;
    private final ExecutorService executor = KeyTransport.newExecutor();
    private ServerSocket server;
    private HttpClient client;
    private URI endpoint;

    @BeforeEach void start() throws IOException {
        server = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
        endpoint = URI.create("http://127.0.0.1:" + server.getLocalPort() + "/tracer/v1/traces");
        client = KeyTransport.client(KeyTransport.check("http://127.0.0.1:" + server.getLocalPort(), true, Map.of(), false), Duration.ofSeconds(5), executor);
        Thread accept = new Thread(() -> {
            while (!server.isClosed()) {
                try {
                    Socket socket = server.accept();
                    Thread one = new Thread(() -> serve(socket)); one.setDaemon(true); one.start();
                } catch (IOException closed) { return; }
            }
        });
        accept.setDaemon(true); accept.start();
    }

    @AfterEach void stop() throws IOException {
        server.close();
        KeyTransport.release(client, executor);
    }

    /** Answers the first request of a connection and closes it without an answer when the next one comes. */
    private void serve(Socket socket) {
        try (socket) {
            String body = read(socket.getInputStream());
            arrived.add(body);
            if (holdNewConnections) Thread.sleep(3_000);
            if (closeNewConnections || holdNewConnections) return;
            accepted.add(body);
            String answer = answerIsCut ? "HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n{}" : "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}";
            socket.getOutputStream().write(answer.getBytes(StandardCharsets.US_ASCII));
            if (answerIsCut) return;
            arrived.add(read(socket.getInputStream()));
        } catch (IOException | InterruptedException closed) { /* the client closed it */ }
    }

    private static String read(InputStream in) throws IOException {
        StringBuilder head = new StringBuilder();
        while (head.indexOf("\r\n\r\n") < 0) {
            int next = in.read();
            if (next < 0) throw new IOException("closed");
            head.append((char) next);
        }
        String text = head.toString().toLowerCase(java.util.Locale.ROOT);
        int start = text.indexOf("content-length:") + 15;
        return new String(in.readNBytes(Integer.parseInt(text.substring(start, text.indexOf("\r\n", start)).trim())), StandardCharsets.US_ASCII);
    }

    private int send(boolean now, String body, Duration timeout) throws Exception {
        byte[] bytes = body.getBytes(StandardCharsets.US_ASCII);
        if (now) return KeyTransport.postNow(client, endpoint, timeout, Map.of("X-Api-Key", "k"), bytes);
        try {
            return KeyTransport.post(client, executor, endpoint, timeout, Map.of("X-Api-Key", "k"), bytes).get();
        } catch (ExecutionException failure) {
            throw failure.getCause() instanceof Exception cause ? cause : failure;
        }
    }

    @ParameterizedTest @ValueSource(booleans = {false, true})
    void everyRequestArrivesOnce(boolean now) throws Exception {
        for (int i = 0; i < 6; i++) assertThat(send(now, "batch-" + i, Duration.ofSeconds(5))).isEqualTo(200);
        assertThat(accepted).containsExactly("batch-0", "batch-1", "batch-2", "batch-3", "batch-4", "batch-5");
    }

    @ParameterizedTest @ValueSource(booleans = {false, true})
    void aRequestOnANewConnectionIsNotRepeated(boolean now) throws Exception {
        closeNewConnections = true;
        assertThatThrownBy(() -> send(now, "first", Duration.ofSeconds(5))).isInstanceOf(IOException.class);
        assertThat(arrived).containsExactly("first");
        closeNewConnections = false;
        send(now, "second", Duration.ofSeconds(5));
        // The kept connection and one new connection, then no further one.
        closeNewConnections = true;
        assertThatThrownBy(() -> send(now, "third", Duration.ofSeconds(5))).isInstanceOf(IOException.class);
        assertThat(arrived).containsExactly("first", "second", "third", "third");
        assertThatThrownBy(() -> send(now, "fourth", Duration.ofSeconds(5))).isInstanceOf(IOException.class);
        assertThat(arrived).containsExactly("first", "second", "third", "third", "fourth");
    }

    @ParameterizedTest @ValueSource(booleans = {false, true})
    void aTimeoutAndAStartedAnswerAreNotRepeated(boolean now) throws Exception {
        assertThat(send(now, "first", Duration.ofSeconds(5))).isEqualTo(200);
        answerIsCut = true;
        // The answer breaks off after the status: the collector has the batch.
        assertThatThrownBy(() -> send(now, "cut", Duration.ofSeconds(5))).isInstanceOf(IOException.class);
        assertThat(accepted).containsExactly("first", "cut");
        answerIsCut = false; holdNewConnections = true;
        assertThatThrownBy(() -> send(now, "slow", Duration.ofMillis(300))).isInstanceOf(HttpTimeoutException.class);
        assertThat(arrived.stream().filter("slow"::equals)).hasSize(1);
    }
}
