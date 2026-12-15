package ai.traceai.koog

import ai.traceai.KeyTransport
import io.opentelemetry.exporter.internal.otlp.traces.TraceRequestMarshaler
import io.opentelemetry.sdk.common.CompletableResultCode
import io.opentelemetry.sdk.trace.data.SpanData
import io.opentelemetry.sdk.trace.export.SpanExporter
import java.io.ByteArrayOutputStream
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration

/**
 * OTLP/HTTP (protobuf, uncompressed) exporter for the Future AGI key pair.
 *
 * The target was approved by [KeyTransport.check]. The client comes from [KeyTransport.client], so it never
 * follows a redirect and uses no proxy for plaintext; a 3xx answer is a failed batch and nothing is sent to the
 * redirect target. A failed batch is dropped, never retried.
 */
internal class KeyedOtlpExporter(
    target: KeyTransport.Target,
    apiKey: String,
    secretKey: String,
    private val timeout: Duration = Duration.ofSeconds(10),
) : SpanExporter {
    private val endpoint = target.endpoint("/tracer/v1/traces")
    private val executor = KeyTransport.newExecutor()
    private val client = KeyTransport.client(target, timeout, executor)
    private val sends = KeyTransport.Sends()
    private val headers = linkedMapOf("X-Api-Key" to apiKey, "X-Secret-Key" to secretKey)

    private companion object {
        /** JDK logging: the module needs no logging dependency. Messages never name the target or a key. */
        val logger: System.Logger = System.getLogger(KeyedOtlpExporter::class.java.name)

        fun warn(message: String) = logger.log(System.Logger.Level.WARNING, message)
    }

    override fun export(spans: Collection<SpanData>): CompletableResultCode {
        val result = CompletableResultCode()
        if (!sends.begin()) return result.fail()
        try {
            val body = ByteArrayOutputStream()
            TraceRequestMarshaler.create(spans).writeBinaryTo(body)
            val request = HttpRequest.newBuilder(endpoint).timeout(timeout)
                .header("Content-Type", "application/x-protobuf")
                .POST(HttpRequest.BodyPublishers.ofByteArray(body.toByteArray()))
            headers.forEach { (name, value) -> request.header(name, value) }
            client.sendAsync(request.build(), HttpResponse.BodyHandlers.discarding()).whenComplete { response, failure ->
                // The send ends before the result completes: a callback may call shutdown() and must not wait for it.
                var ok = false
                try {
                    if (failure != null) {
                        warn("TraceAI Koog export failed")
                    } else {
                        val status = response.statusCode()
                        if (runCatching { KeyTransport.checkStatus(status) }.isFailure) {
                            warn("TraceAI Koog export refused a redirect")
                        } else {
                            ok = status in 200..299
                            if (!ok) warn("TraceAI Koog export rejected (HTTP $status)")
                        }
                    }
                } finally {
                    sends.end()
                }
                if (ok) result.succeed() else result.fail()
            }
        } catch (failure: Throwable) {
            sends.end()
            warn("TraceAI Koog export failed: ${failure.javaClass.name}")
            result.fail()
        }
        return result
    }

    /** Succeeds when no send is in flight within the timeout and the exporter is still open. */
    override fun flush(): CompletableResultCode = when {
        sends.closed() -> CompletableResultCode.ofFailure()
        sends.awaitIdle(timeout) -> CompletableResultCode.ofSuccess()
        else -> CompletableResultCode.ofFailure()
    }

    /** Refuses further exports, waits for a send in flight up to the timeout, then releases the client. */
    override fun shutdown(): CompletableResultCode {
        sends.close()
        val idle = sends.awaitIdle(timeout)
        KeyTransport.release(client, executor)
        return if (idle) CompletableResultCode.ofSuccess() else CompletableResultCode.ofFailure()
    }
}
