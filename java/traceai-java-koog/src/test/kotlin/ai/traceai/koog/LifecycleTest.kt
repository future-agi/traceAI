package ai.traceai.koog

import ai.koog.agents.features.opentelemetry.feature.OpenTelemetryConfig
import io.opentelemetry.kotlin.ExperimentalApi
import io.opentelemetry.kotlin.export.TelemetryCloseable
import io.opentelemetry.sdk.common.CompletableResultCode
import io.opentelemetry.sdk.trace.data.SpanData
import io.opentelemetry.sdk.trace.export.SpanExporter
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class LifecycleTest {
    private class PendingExporter : SpanExporter {
        val entered = CountDownLatch(1)
        val pending = CompletableResultCode()
        @Volatile var shutdownCalls = 0
        override fun export(spans: Collection<SpanData>): CompletableResultCode {
            entered.countDown()
            return pending
        }
        override fun flush() = pending
        override fun shutdown(): CompletableResultCode {
            shutdownCalls++
            return pending
        }
    }

    @Test
    fun `shutdown cannot overtake an export and closes the delegate exactly once`() {
        val delegate = PendingExporter()
        val wrapper = FutureAgiSpanExporter(delegate, false)
        val pool = Executors.newFixedThreadPool(2)
        try {
            val exported = pool.submit<CompletableResultCode> { wrapper.export(emptyList()) }
            assertTrue(delegate.entered.await(5, TimeUnit.SECONDS))
            val closing = CountDownLatch(1)
            val shutdown = pool.submit<CompletableResultCode> { closing.countDown(); wrapper.shutdown() }
            assertTrue(closing.await(5, TimeUnit.SECONDS))
            assertEquals(0, delegate.shutdownCalls)
            assertFalse(exported.isDone)
            delegate.pending.succeed()
            assertTrue(exported.get(5, TimeUnit.SECONDS).isSuccess)
            assertTrue(shutdown.get(5, TimeUnit.SECONDS).isSuccess)
            assertTrue(wrapper.shutdown().isSuccess)
            assertEquals(1, delegate.shutdownCalls)
            assertFalse(wrapper.export(emptyList()).isSuccess)
        } finally {
            delegate.pending.succeed()
            pool.shutdownNow()
        }
    }

    @Test
    fun `flush and shutdown await asynchronous completion`() {
        for (closing in listOf(false, true)) {
            val delegate = PendingExporter()
            val wrapper = FutureAgiSpanExporter(delegate, false)
            val pool = Executors.newSingleThreadExecutor()
            try {
                val started = CountDownLatch(1)
                val future = pool.submit<CompletableResultCode> {
                    started.countDown()
                    if (closing) wrapper.shutdown() else wrapper.flush()
                }
                assertTrue(started.await(5, TimeUnit.SECONDS))
                assertFalse(future.isDone)
                delegate.pending.succeed()
                assertTrue(future.get(5, TimeUnit.SECONDS).isSuccess)
            } finally {
                delegate.pending.succeed()
                pool.shutdownNow()
            }
        }
    }

    @Test
    fun `export failures timeouts and exceptions never become success`() {
        val pending = PendingExporter()
        val wrapper = FutureAgiSpanExporter(pending, false, exportTimeoutMillis = 10)
        assertFalse(wrapper.export(emptyList()).isSuccess)
        pending.pending.fail()
        assertFalse(wrapper.export(emptyList()).isSuccess)
        assertFalse(wrapper.shutdown().isSuccess)
        assertFalse(wrapper.shutdown().isSuccess)
        assertEquals(1, pending.shutdownCalls)
        val throwing = object : SpanExporter {
            override fun export(spans: Collection<SpanData>): CompletableResultCode = throw IllegalStateException("synthetic")
            override fun flush() = CompletableResultCode.ofFailure()
            override fun shutdown() = CompletableResultCode.ofFailure()
        }
        assertFalse(FutureAgiSpanExporter(throwing, false).export(emptyList()).isSuccess)
        assertFailsWith<IllegalArgumentException> { FutureAgiSpanExporter(pending, false, 0) }
    }

    @OptIn(ExperimentalApi::class)
    @Test
    fun `a flush waits for the spans that the periodic export has already taken`() {
        // The periodic export takes the spans out of the queue. A flush that only looks at the queue would return
        // now, and shutdown() would close the exporter before these spans are sent.
        val delegate = PendingExporter()
        val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config("http://localhost", "k", "s", "p"), delegate)
        telemetry.sdk.tracerProvider.getTracer("test").startSpan("taken").end()
        assertTrue(delegate.entered.await(30, TimeUnit.SECONDS), "the periodic export has the span")
        val flushed = CountDownLatch(1)
        val flush = thread { runBlocking { (telemetry.sdk as TelemetryCloseable).forceFlush() }; flushed.countDown() }
        try {
            // The export is held until the latch below, so with a flush that waits this can never become true.
            assertFalse(flushed.await(2, TimeUnit.SECONDS), "the flush returned while the spans were not sent")
        } finally {
            delegate.pending.succeed()
        }
        flush.join(30_000)
        assertEquals(0, flushed.count)
        runBlocking { telemetry.shutdown() }
        assertEquals(1, delegate.shutdownCalls)
    }

    @OptIn(ExperimentalApi::class)
    @Test
    fun `spans ended on many threads are all exported once`() {
        val threads = 16
        val spansPerThread = 100 // 1600 in all, below the queue limit of 2048
        repeat(5) { round ->
            val exported = CollectingExporter()
            val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config("http://localhost", "k", "s", "p"), exported)
            val tracer = telemetry.sdk.tracerProvider.getTracer("test")
            val start = CountDownLatch(1)
            val pool = Executors.newFixedThreadPool(threads)
            try {
                val work = (0 until threads).map { t ->
                    pool.submit {
                        start.await()
                        repeat(spansPerThread) { tracer.startSpan("span-$t-$it").end() }
                    }
                }
                start.countDown()
                work.forEach { it.get(30, TimeUnit.SECONDS) }
                runBlocking { telemetry.shutdown() }
            } finally {
                pool.shutdownNow()
            }
            val names = exported.spans.map { it.name }
            assertEquals(threads * spansPerThread, names.toSet().size, "round $round: every span arrives")
            assertEquals(names.toSet().size, names.size, "round $round: no span arrives twice")
        }
    }

    /** Answers every batch after [millis], as a slow collector does. */
    private class SlowExporter(private val millis: Long) : SpanExporter {
        val delivered = AtomicInteger()
        val closes = AtomicInteger()
        override fun export(spans: Collection<SpanData>): CompletableResultCode {
            val result = CompletableResultCode()
            thread(isDaemon = true) { Thread.sleep(millis); delivered.addAndGet(spans.size); result.succeed() }
            return result
        }
        override fun flush(): CompletableResultCode = CompletableResultCode.ofSuccess()
        override fun shutdown(): CompletableResultCode {
            closes.incrementAndGet()
            return CompletableResultCode.ofSuccess()
        }
    }

    @OptIn(ExperimentalApi::class)
    @Test
    fun `shutdown waits for a slow export and closes the exporter once`() {
        // Longer than the time limits of the SDK's own flush and shutdown together.
        val exporter = SlowExporter(7_000)
        val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config("http://localhost", "k", "s", "p"), exporter)
        val tracer = telemetry.sdk.tracerProvider.getTracer("test")
        repeat(20) { tracer.startSpan("span-$it").end() }
        runBlocking {
            telemetry.shutdown()
            telemetry.shutdown()
        }
        assertEquals(20, exporter.delivered.get())
        assertEquals(1, exporter.closes.get())
    }

    @OptIn(ExperimentalApi::class)
    @Test
    fun `shutdown starts no new batch after its time limit and still closes the exporter`() {
        val exporter = SlowExporter(3_000)
        val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config("http://localhost", "k", "s", "p"), exporter)
        val tracer = telemetry.sdk.tracerProvider.getTracer("test")
        repeat(2_000) { tracer.startSpan("span-$it").end() } // four batches, 12 seconds in all
        val started = System.nanoTime()
        runBlocking { telemetry.shutdown() }
        assertTrue(TimeUnit.NANOSECONDS.toSeconds(System.nanoTime() - started) < 12)
        assertTrue(exporter.delivered.get() >= 1_024, "delivered ${exporter.delivered.get()}")
        assertEquals(1, exporter.closes.get())
    }

    @OptIn(ExperimentalApi::class)
    @Test
    fun `an error in one export does not stop the later ones`() {
        val exported = CollectingExporter()
        val calls = AtomicInteger()
        val failingOnce = object : SpanExporter by exported {
            override fun export(spans: Collection<SpanData>): CompletableResultCode {
                if (calls.getAndIncrement() == 0) throw StackOverflowError("synthetic")
                return exported.export(spans)
            }
        }
        val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config("http://localhost", "k", "s", "p"), failingOnce)
        val tracer = telemetry.sdk.tracerProvider.getTracer("test")
        tracer.startSpan("first").end()
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
        while (calls.get() == 0 && System.nanoTime() < deadline) Thread.sleep(50)
        tracer.startSpan("second").end()
        while (exported.spans.isEmpty() && System.nanoTime() < deadline) Thread.sleep(50)
        // Sent by the periodic loop, before any flush or shutdown.
        assertEquals(listOf("second"), exported.spans.map { it.name })
        runBlocking { telemetry.shutdown() }
    }

    @Test
    fun `shutdown survives cancellation is idempotent and prevents reuse`() = runBlocking {
        val delegate = PendingExporter().apply { pending.succeed() }
        val telemetry = FutureAgiTelemetry(FutureAgiTelemetry.Config("http://localhost", "k", "s", "p"), delegate)
        val worker = launch {
            try {
                cancel()
                yield()
            } finally {
                telemetry.shutdown()
            }
        }
        worker.join()
        telemetry.shutdown()
        assertEquals(1, delegate.shutdownCalls)
        assertFailsWith<IllegalStateException> { telemetry.configure(OpenTelemetryConfig()) }
        Unit // JUnit requires a void-returning test, not the exception returned by assertFailsWith.
    }

    @Test
    fun `configuration rejects an endpoint it cannot use without printing it`() {
        for (endpoint in listOf("ftp://localhost", "https://localhost:secret@example.com", "https://example.com#secret", "https://", "not a url")) {
            val error = assertFailsWith<IllegalArgumentException> {
                FutureAgiTelemetry.Config(endpoint, "k", "s", "p")
            }
            assertFalse(error.message.orEmpty().contains("secret"))
        }
        val query = FutureAgiTelemetry.Config("https://example.com?token=secret", "k", "s", "p")
        assertEquals("https://example.com/tracer/v1/traces?token=secret", query.tracesEndpoint)
        assertFalse(query.toString().contains("secret"))
    }
}
