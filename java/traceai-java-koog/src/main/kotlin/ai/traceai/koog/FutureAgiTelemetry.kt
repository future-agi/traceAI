package ai.traceai.koog

import ai.koog.agents.features.opentelemetry.feature.OpenTelemetryConfig
import ai.traceai.KeyTransport
import ai.traceai.TracesUrl
import io.opentelemetry.kotlin.ExperimentalApi
import io.opentelemetry.kotlin.OpenTelemetry
import io.opentelemetry.kotlin.createOpenTelemetry
import io.opentelemetry.kotlin.export.TelemetryCloseable
import io.opentelemetry.kotlin.tracing.export.batchSpanProcessor
import io.opentelemetry.kotlin.tracing.export.toOtelKotlinSpanExporter
import io.opentelemetry.sdk.trace.export.SpanExporter
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/**
 * Sends Koog's OpenTelemetry spans to Future AGI.
 *
 * Usage:
 * ```
 * val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config.fromEnv())
 * val agent = AIAgent(...) { install(OpenTelemetry) { telemetry.configure(this) } }
 * try { agent.use { it.run("...") } } finally { telemetry.shutdown() }
 * ```
 *
 * Why the SDK is built here instead of with `addSpanExporter` + `setShutdownOnAgentClose(true)`:
 * in Koog 1.3.0 that shutdown path stops the exporter before the batch queue is drained, so the
 * spans that end last in a run (invoke_agent, create_agent, the final model call) are dropped.
 * Building the SDK and passing it with `setSdk` lets [shutdown] flush first.
 */
@OptIn(ExperimentalApi::class)
class FutureAgiTelemetry(
    val config: Config,
    delegate: SpanExporter = otlpExporter(config),
) {
    /** Connection and privacy settings. Secrets never appear in [toString]. */
    data class Config(
        val baseUrl: String,
        val apiKey: String,
        val secretKey: String,
        val projectName: String,
        val serviceName: String = "koog-agent",
        val serviceVersion: String = "1.0.0",
        /** Off by default. When true, prompts, responses, tool arguments/results and raw error text are exported. */
        val captureContent: Boolean = false,
        /**
         * Says that plaintext http to a host other than localhost/127.0.0.1/::1 is intended, as FI_ALLOW_INSECURE_HTTP=1
         * does: it leaves out the warning. Future AGI hosts are always sent to over https.
         */
        val allowInsecureHttp: Boolean = false,
    ) {
        init {
            require(apiKey.isNotBlank() && secretKey.isNotBlank()) { "Both FI_API_KEY and FI_SECRET_KEY are required." }
            require(projectName.isNotBlank()) { "FI_PROJECT_NAME is required." }
            // The host and a user name in front of it are judged by KeyTransport, below.
            require(Regex("(?i)https?://[^?#]+(\\?[^#]*)?").matches(baseUrl)) {
                "FI_BASE_URL must be an HTTP(S) origin or base path, without fragment."
            }
        }

        /** The approved key target: the same rule as the rest of traceAI Java. The refusal never names the URL or a key. */
        internal val exportTarget: KeyTransport.Target =
            TracesUrl.check(baseUrl, true, System.getenv(), allowInsecureHttp)

        /** Future AGI's OTLP/HTTP traces endpoint, without a user name and password. */
        val tracesEndpoint: String get() = exportTarget.endpoint("/tracer/v1/traces").toString()

        override fun toString(): String =
            "Config(endpoint=${tracesEndpoint.substringBefore('?')},projectName=$projectName, serviceName=$serviceName, captureContent=$captureContent)"

        companion object {
            const val DEFAULT_BASE_URL = "https://api.futureagi.com"

            fun fromEnv(env: (String) -> String? = System::getenv): Config {
                val allowInsecureHttp = env(KeyTransport.ALLOW_INSECURE_SETTING) == "1"
                val traces = env(TracesUrl.VARIABLE)
                // Checked here first, so that a refusal names the variable.
                TracesUrl.base(traces)?.let { TracesUrl.check(it, traces, true, System.getenv(), allowInsecureHttp) }
                return Config(
                    baseUrl = TracesUrl.fromEnvironment(env)?.takeIf { it.isNotBlank() } ?: DEFAULT_BASE_URL,
                    apiKey = env("FI_API_KEY").orEmpty(),
                    secretKey = env("FI_SECRET_KEY").orEmpty(),
                    projectName = env("FI_PROJECT_NAME").orEmpty(),
                    serviceName = env("OTEL_SERVICE_NAME")?.takeIf { it.isNotBlank() } ?: "koog-agent",
                    captureContent = env("FI_KOOG_CAPTURE_CONTENT").equals("true", ignoreCase = true),
                    allowInsecureHttp = allowInsecureHttp,
                )
            }
        }
    }

    /** The exporter wrapper. Exposed for tests. */
    val spanExporter: FutureAgiSpanExporter = FutureAgiSpanExporter(delegate, config.captureContent)

    /** The Kotlin OpenTelemetry SDK Koog will use. `project_name` must be a resource attribute. */
    val sdk: OpenTelemetry = createOpenTelemetry {
        tracerProvider {
            resource(
                mapOf(
                    "service.name" to config.serviceName,
                    "service.version" to config.serviceVersion,
                    "project_name" to config.projectName,
                    "project_type" to "observe",
                )
            )
            export { batchSpanProcessor(spanExporter.toOtelKotlinSpanExporter()) }
        }
    }

    private val shutdownMutex = Mutex()
    @Volatile private var closed = false

    /** Call inside `install(OpenTelemetry) { ... }`; share this handle across agents. */
    fun configure(otel: OpenTelemetryConfig) {
        check(!closed) { "Telemetry has been shut down." }
        otel.setServiceInfo(config.serviceName, config.serviceVersion)
        // Koog masks message content unless verbose is on. Verbose follows the content opt-in.
        otel.setVerbose(config.captureContent)
        otel.setShutdownOnAgentClose(false)
        otel.setSdk(sdk)
    }

    /** Flushes before closing the SDK, including from a cancelled coroutine's finally block. */
    suspend fun shutdown() = withContext(NonCancellable) {
        shutdownMutex.withLock {
            if (!closed) {
                closed = true
                val closeable = sdk as TelemetryCloseable
                try {
                    closeable.forceFlush()
                } finally {
                    closeable.shutdown()
                }
            }
        }
    }

    companion object {
        /**
         * OTLP/HTTP (protobuf) exporter with both Future AGI headers and no compression. It sends only to the target
         * [KeyTransport] approved and never follows a redirect, so the keys cannot be forwarded to another host.
         */
        fun otlpExporter(config: Config): SpanExporter =
            KeyedOtlpExporter(config.exportTarget, config.apiKey, config.secretKey)
    }
}
