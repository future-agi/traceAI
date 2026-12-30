package ai.traceai.koog

import io.opentelemetry.kotlin.ExperimentalApi
import io.opentelemetry.kotlin.context.Context
import io.opentelemetry.kotlin.export.BatchTelemetryDefaults
import io.opentelemetry.kotlin.export.OperationResultCode
import io.opentelemetry.kotlin.tracing.data.SpanData
import io.opentelemetry.kotlin.tracing.export.SpanExporter
import io.opentelemetry.kotlin.tracing.export.SpanProcessor
import io.opentelemetry.kotlin.tracing.model.ReadWriteSpan
import io.opentelemetry.kotlin.tracing.model.ReadableSpan
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Sends ended spans to [exporter] in batches, from a queue that any number of threads may fill.
 *
 * It is used instead of opentelemetry-kotlin's `batchSpanProcessor`, whose queue (0.3.0) is a plain list
 * without a lock, while Koog agents that run in parallel end their spans on several threads. The queue
 * size, batch size, delay and time limits are the library's own defaults. When the queue is full a new
 * span is dropped; the application is never blocked.
 */
@OptIn(ExperimentalApi::class)
internal class QueuedSpanProcessor(private val exporter: SpanExporter) : SpanProcessor {
    private val queue = ArrayBlockingQueue<SpanData>(BatchTelemetryDefaults.MAX_QUEUE_SIZE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val draining = Mutex()
    private val closed = AtomicBoolean()

    init {
        scope.launch {
            while (isActive) {
                delay(BatchTelemetryDefaults.SCHEDULE_DELAY_MS)
                drain()
            }
        }
    }

    override fun onStart(span: ReadWriteSpan, parentContext: Context) = Unit

    override fun onEnding(span: ReadWriteSpan) = Unit

    override fun onEnd(span: ReadableSpan) {
        if (!closed.get()) queue.offer(span)
    }

    override fun isStartRequired(): Boolean = false

    override fun isEndRequired(): Boolean = true

    override suspend fun forceFlush(): OperationResultCode =
        within(BatchTelemetryDefaults.FORCE_FLUSH_TIMEOUT_MS) { drain() }

    /** Sends what is queued, then closes the exporter. Later spans are ignored. */
    override suspend fun shutdown(): OperationResultCode {
        if (!closed.compareAndSet(false, true)) return OperationResultCode.Success
        val flushed = forceFlush()
        val stopped = within(BatchTelemetryDefaults.SHUTDOWN_TIMEOUT_MS) { exporter.shutdown() }
        scope.cancel()
        return if (flushed == OperationResultCode.Success) stopped else flushed
    }

    private suspend fun drain(): OperationResultCode = draining.withLock {
        var result: OperationResultCode = OperationResultCode.Success
        while (true) {
            val batch = ArrayList<SpanData>()
            if (queue.drainTo(batch, BatchTelemetryDefaults.MAX_EXPORT_BATCH_SIZE) == 0) break
            val sent = try {
                exporter.export(batch)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                OperationResultCode.Failure
            }
            if (sent != OperationResultCode.Success) result = sent
        }
        result
    }

    /** Runs [operation] on the processor's own scope, so a caller that gives up does not cancel an export. */
    private suspend fun within(millis: Long, operation: suspend () -> OperationResultCode): OperationResultCode {
        val running = scope.async { operation() }
        return withTimeoutOrNull(millis) { running.await() } ?: OperationResultCode.Failure
    }
}
