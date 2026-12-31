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
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.logging.Level
import java.util.logging.Logger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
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
    private val shutdownResult = CompletableDeferred<OperationResultCode>()
    private val warned = AtomicBoolean()

    /** Set by [shutdown]: no further batch is started after this time. */
    @Volatile private var lastStart: Long? = null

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

    /** Runs on the processor's own scope, so a caller that gives up does not stop a running export. */
    override suspend fun forceFlush(): OperationResultCode {
        val running = scope.async { drain() }
        return withTimeoutOrNull(BatchTelemetryDefaults.FORCE_FLUSH_TIMEOUT_MS) { running.await() }
            ?: OperationResultCode.Failure
    }

    /**
     * Sends what is queued, then closes the exporter. Later spans are ignored.
     *
     * A running export is awaited, and new batches are started for [BatchTelemetryDefaults.SHUTDOWN_TIMEOUT_MS].
     * The SDK gives up waiting earlier than that by cancelling the caller, which must not leave the exporter
     * open, so this cannot be cancelled. The exporter's own time limit bounds the wait.
     */
    override suspend fun shutdown(): OperationResultCode = withContext(NonCancellable + Dispatchers.IO) {
        if (!closed.compareAndSet(false, true)) return@withContext shutdownResult.await()
        lastStart = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(BatchTelemetryDefaults.SHUTDOWN_TIMEOUT_MS)
        var result: OperationResultCode = OperationResultCode.Failure
        try {
            val flushed = drain()
            val stopped = exporter.shutdown()
            result = if (flushed == OperationResultCode.Success) stopped else flushed
        } finally {
            scope.cancel()
            shutdownResult.complete(result)
        }
        result
    }

    private suspend fun drain(): OperationResultCode = draining.withLock {
        var result: OperationResultCode = OperationResultCode.Success
        while (queue.isNotEmpty()) {
            if (lastStart?.let { System.nanoTime() - it > 0 } == true) return@withLock OperationResultCode.Failure
            val batch = ArrayList<SpanData>()
            queue.drainTo(batch, BatchTelemetryDefaults.MAX_EXPORT_BATCH_SIZE)
            val sent = try {
                exporter.export(batch)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Throwable) {
                // A failed batch must not end the loop that sends the later ones.
                if (warned.compareAndSet(false, true)) {
                    LOGGER.log(Level.WARNING, "A batch of spans could not be exported: {0}", e.javaClass.name)
                }
                OperationResultCode.Failure
            }
            if (sent != OperationResultCode.Success) result = sent
        }
        result
    }

    private companion object {
        val LOGGER: Logger = Logger.getLogger(QueuedSpanProcessor::class.java.name)
    }
}
