package ai.traceai.koog

import io.opentelemetry.sdk.testing.trace.TestSpanData
import io.opentelemetry.sdk.trace.data.StatusData
import io.opentelemetry.api.trace.SpanKind
import org.junit.jupiter.api.Assumptions.assumeFalse
import org.junit.jupiter.api.BeforeEach
import java.util.concurrent.TimeUnit
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** The Koog exporter follows traceAI Java's key transport rule (KeyTransport in traceai-java-core). */
class KeyTransportTest {
    private fun env(vararg kv: Pair<String, String>): (String) -> String? = mapOf(*kv)::get
    private val keys = arrayOf("FI_API_KEY" to "k", "FI_SECRET_KEY" to "s", "FI_PROJECT_NAME" to "p")

    @BeforeEach
    fun noAmbientOptIn() {
        assumeFalse(System.getenv("FI_ALLOW_INSECURE_HTTP") == "0", "the process environment refuses plaintext http")
    }

    @Test
    fun `plaintext http to a remote host works`() {
        val plain = FutureAgiTelemetry.Config.fromEnv(env("FI_BASE_URL" to "http://collector.example.com", *keys))
        assertEquals("http://collector.example.com/tracer/v1/traces", plain.tracesEndpoint)

        val optedIn = FutureAgiTelemetry.Config.fromEnv(env("FI_BASE_URL" to "http://collector.example.com", "FI_ALLOW_INSECURE_HTTP" to "1", *keys))
        assertEquals("http://collector.example.com/tracer/v1/traces", optedIn.tracesEndpoint)
        FutureAgiTelemetry.Config("http://collector.example.com", "k", "s", "p", allowInsecureHttp = true)
    }

    @Test
    fun `a host name with an underscore works and a user name is left out`() {
        for ((address, endpoint) in listOf(
            "http://otel_collector:4318" to "http://otel_collector:4318/tracer/v1/traces",
            "http://name:password@collector:4318/base/" to "http://collector:4318/base/tracer/v1/traces",
            "https://token@collector.example.com" to "https://collector.example.com/tracer/v1/traces",
        )) {
            val config = FutureAgiTelemetry.Config.fromEnv(env("FI_BASE_URL" to address, *keys))
            assertEquals(endpoint, config.tracesEndpoint)
            assertFalse(config.toString().contains("password") || config.toString().contains("token"))
        }
    }

    @Test
    fun `loopback may use plaintext and Future AGI hosts always need https`() {
        for (url in listOf("http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000", "https://collector.example.com")) {
            FutureAgiTelemetry.Config(url, "k", "s", "p")
        }
        assertFailsWith<IllegalArgumentException> {
            FutureAgiTelemetry.Config("http://api.futureagi.com:8080", "k", "s", "p", allowInsecureHttp = true)
        }
    }

    @Test
    fun `a redirect to another host does not resend the keys`() {
        RecordingOtlpReceiver().use { other ->
            // Same machine, different host as written: the redirect target is another origin.
            val elsewhere = other.baseUrl.replace("127.0.0.1", "localhost") + "/tracer/v1/traces"
            for (status in listOf(301, 302, 307, 308)) {
                RedirectingServer(elsewhere, status).use { collector ->
                    val config = FutureAgiTelemetry.Config(collector.baseUrl, "fi-api-key-123", "fi-secret-456", "p")
                    val exporter = FutureAgiTelemetry.otlpExporter(config)
                    try {
                        val result = exporter.export(listOf(span())).join(10, TimeUnit.SECONDS)
                        assertTrue(result.isDone, "export did not finish ($status)")
                        assertFalse(result.isSuccess, "a redirect is a failed batch ($status)")
                    } finally {
                        exporter.shutdown().join(10, TimeUnit.SECONDS)
                    }
                    assertEquals(1, collector.requests.size)
                    assertEquals("fi-api-key-123", collector.requests.single()["x-api-key"])
                }
            }
            assertTrue(other.requests.isEmpty(), "the redirect target received a request")
        }
    }

    @Test
    fun `a successful export reaches only the approved collector`() {
        RecordingOtlpReceiver().use { receiver ->
            val address = receiver.baseUrl.replace("http://", "http://john.doe:pass@")
            val exporter = FutureAgiTelemetry.otlpExporter(FutureAgiTelemetry.Config(address, "k1234567", "s1234567", "p"))
            try {
                assertTrue(exporter.export(listOf(span())).join(10, TimeUnit.SECONDS).isSuccess)
                assertTrue(exporter.flush().join(10, TimeUnit.SECONDS).isSuccess)
            } finally {
                assertTrue(exporter.shutdown().join(10, TimeUnit.SECONDS).isSuccess)
            }
            assertFalse(exporter.export(listOf(span())).join(10, TimeUnit.SECONDS).isSuccess, "export after shutdown")
            val request = receiver.requests.single()
            assertEquals("/tracer/v1/traces", request.path)
            assertEquals("k1234567", request.headers["x-api-key"])
            assertEquals("s1234567", request.headers["x-secret-key"])
            assertEquals("application/x-protobuf", request.headers["content-type"])
            for (absent in listOf("upgrade", "http2-settings", "authorization")) assertFalse(absent in request.headers, absent)
        }
    }

    private fun span() = TestSpanData.builder()
        .setName("chat fake-model")
        .setKind(SpanKind.CLIENT)
        .setStartEpochNanos(1)
        .setEndEpochNanos(2)
        .setHasEnded(true)
        .setStatus(StatusData.unset())
        .build()
}
