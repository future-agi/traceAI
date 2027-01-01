package ai.traceai;

import java.lang.ref.Cleaner;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Ends the span of a streamed answer that the application stops reading early, for example with a {@code break}.
 * Such a span ends when the reader is garbage collected, and in {@link TraceAI#shutdown()} at the latest, before the
 * remaining spans are exported. For the instrumentation modules of TraceAI.
 */
public final class OpenStreams {

    private static final Set<Runnable> OPEN = ConcurrentHashMap.newKeySet();

    /** Apart, so that an application without streams gets no cleaner thread. */
    private static final class Readers {
        private static final Cleaner CLEANER = Cleaner.create();
    }

    private OpenStreams() { }

    /**
     * Watches a stream.
     *
     * @param reader the object that the application keeps as long as it reads
     * @param end ends the span when it is still open; it must not refer to {@code reader}
     */
    public static void opened(Object reader, Runnable end) {
        OPEN.add(end);
        Readers.CLEANER.register(reader, () -> end(end));
    }

    /** The span has ended in the usual way. */
    public static void closed(Runnable end) {
        OPEN.remove(end);
    }

    static void endAll() {
        OPEN.forEach(OpenStreams::end);
    }

    private static void end(Runnable end) {
        if (!OPEN.remove(end)) return;
        try {
            end.run();
        } catch (RuntimeException ignored) {
            // One span must not stop the others or the shutdown.
        }
    }
}
