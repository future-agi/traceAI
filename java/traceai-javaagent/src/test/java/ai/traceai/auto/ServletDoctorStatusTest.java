package ai.traceai.auto;

import io.opentelemetry.api.trace.Span;
import io.opentelemetry.context.Context;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.lang.reflect.Method;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** The doctor's servlet entry follows the agent's state, and the servlet advice resolves its targets once per JVM. */
class ServletDoctorStatusTest {
    // Loopback sink that refuses connections: no span leaves this JVM.
    static final Map<String, Object> KEYS = Map.of("api_key", "test-api-key", "secret_key", "test-secret-key", "base_url", "http://127.0.0.1:9");
    /** The servlet advice's per-JVM entry, spelled out as an application would see it. */
    static final String ADVICE = "traceai.auto.servlet.advice";
    static final String TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01";
    PrintStream originalErr;

    @BeforeEach void setUp() {
        // The agent state is static: start from none, whatever ran before. The startup warning is kept off the test output.
        TraceAIAuto.resetForTest();
        originalErr = System.err; System.setErr(new PrintStream(new ByteArrayOutputStream(), true));
    }
    @AfterEach void tearDown() { System.setErr(originalErr); TraceAIAuto.resetForTest(); }

    @Test void disabledSdkListsServletDisabled() {
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of("OTEL_SDK_DISABLED", "true"));
        assertFalse(TraceAIAuto.runtimeInstalled());
        assertEquals("disabled", TraceAIAuto.statusOf("wire"));
        assertEquals("disabled", TraceAIAuto.statusOf(IncomingRequests.INTEGRATION));
        assertEquals("disabled", TraceAIAuto.statusOf(GoogleAdk.INTEGRATION));
    }

    @Test void controlTheSameKeysWithoutTheSdkSwitchListServletPending() {
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        assertTrue(TraceAIAuto.runtimeInstalled(), "the keys and target start the agent, so the disabled case is not vacuous");
        assertTrue(TraceAIAuto.statusOf(IncomingRequests.INTEGRATION).startsWith("pending"), TraceAIAuto.statusOf(IncomingRequests.INTEGRATION));
    }

    @Test void failedStartDoesNotLeaveServletInstrumented() {
        List<String> beforeFailure = new ArrayList<>();
        TraceAIAuto.beforeActivateForTest = () -> {
            // A servlet class rewritten while the transformers install, then a failure before the agent turns active.
            TraceAIAuto.integrationInstrumented(IncomingRequests.INTEGRATION);
            beforeFailure.add(TraceAIAuto.statusOf(IncomingRequests.INTEGRATION));
            throw new IllegalStateException("start fails after the transformers are installed");
        };
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        assertEquals(List.of("instrumented"), beforeFailure, "the hook ran and the servlet entry read instrumented before the failure");
        assertFalse(TraceAIAuto.runtimeInstalled());
        assertEquals("failed", TraceAIAuto.statusOf("wire"));
        String servlet = TraceAIAuto.statusOf(IncomingRequests.INTEGRATION);
        assertFalse(servlet.startsWith("instrumented"), servlet);
        assertEquals("disabled (agent inactive)", servlet);
    }

    @Test void failedStartListsWaitingIntegrationsInactive() {
        TraceAIAuto.beforeActivateForTest = () -> { throw new IllegalStateException("start fails after the transformers are installed"); };
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        // No servlet class loaded before the failure: the entry that waited for one does not promise it any more.
        assertEquals("disabled (agent inactive)", TraceAIAuto.statusOf(IncomingRequests.INTEGRATION));
        assertEquals("disabled (agent inactive)", TraceAIAuto.statusOf("java.net.http"));
    }

    @Test void classesLoadedAfterAFailedStartStayInactive() {
        TraceAIAuto.beforeActivateForTest = () -> { throw new IllegalStateException("start fails after the transformers are installed"); };
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        // The installed transformers still match classes that load later; their listener calls these.
        TraceAIAuto.integrationInstrumented(IncomingRequests.INTEGRATION);
        TraceAIAuto.integrationInstrumented(GoogleAdk.INTEGRATION);
        TraceAIAuto.toolIntegrationInstrumented("langchain4j");
        for (String name : List.of(IncomingRequests.INTEGRATION, GoogleAdk.INTEGRATION, "langchain4j"))
            assertEquals("disabled (agent inactive)", TraceAIAuto.statusOf(name), name);
    }

    @Test void failedStartLeavesIncomingRequestsUntouched() {
        TraceAIAuto.beforeActivateForTest = () -> { throw new IllegalStateException("start fails after the transformers are installed"); };
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        Context before = Context.current();
        Object token = IncomingRequests.enter(request(TRACEPARENT));
        try {
            assertNull(token, "an inactive agent does not join the caller's trace");
            assertSame(before, Context.current());
        } finally { IncomingRequests.exit(token); }
    }

    @Test void controlAnActiveAgentJoinsTheCallersTrace() {
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        Object token = IncomingRequests.enter(request(TRACEPARENT));
        try {
            assertNotNull(token);
            assertEquals("00f067aa0ba902b7", Span.fromContext(Context.current()).getSpanContext().getSpanId());
        } finally { IncomingRequests.exit(token); }
        assertFalse(Span.fromContext(Context.current()).getSpanContext().isValid(), "the previous context is restored");
    }

    @Test void adviceHandleCached() {
        Object previous = System.getProperties().remove(ADVICE);
        try {
            // The start installs every integration, the servlet one included.
            TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
            Object handles = System.getProperties().get(ADVICE);
            assertInstanceOf(Method[].class, handles);
            Method[] methods = (Method[])handles;
            assertEquals(2, methods.length);
            assertEquals(List.of("enter", "exit"), List.of(methods[0].getName(), methods[1].getName()));
            for (Method method : methods) assertEquals("ai.traceai.auto.IncomingRequests", method.getDeclaringClass().getName());
            // A second install keeps the first entry.
            IncomingRequests.install(KeyTransportAgentAmbientTest.noInstrumentation());
            assertSame(handles, System.getProperties().get(ADVICE));
        } finally { restore(previous); }
    }

    @Test void disabledServletIntegrationPublishesNothing() {
        Object previous = System.getProperties().remove(ADVICE);
        try {
            TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of("FI_DISABLED_INSTRUMENTATIONS", "servlet"));
            assertTrue(TraceAIAuto.runtimeInstalled());
            assertNull(System.getProperties().get(ADVICE));
        } finally { restore(previous); }
    }

    @Test void adviceUsesThePublishedHandles() throws Exception {
        Object previous = System.getProperties().put(ADVICE,
            new Method[] {Recorder.class.getMethod("enter", Object.class), Recorder.class.getMethod("exit", Object.class)});
        Recorder.CALLS.clear();
        try {
            Object token = IncomingRequests.ServiceAdvice.enter("request");
            assertEquals("token for request", token);
            IncomingRequests.ServiceAdvice.exit(token);
            IncomingRequests.ServiceAdvice.exit(null);
            assertEquals(List.of("enter request", "exit token for request"), Recorder.CALLS);
        } finally { restore(previous); }
    }

    @Test void controlTheAdviceLooksTheTargetsUpWhileNoneArePublished() throws Exception {
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        Object previous = System.getProperties().remove(ADVICE);
        try {
            // Without the entry the advice resolves IncomingRequests itself; the active agent joins the caller's trace.
            Object token = IncomingRequests.ServiceAdvice.enter(request(TRACEPARENT));
            try {
                assertNotNull(token);
                assertEquals("00f067aa0ba902b7", Span.fromContext(Context.current()).getSpanContext().getSpanId());
                assertNull(System.getProperties().get(ADVICE), "the advice reads the entry and does not write it");
            } finally { IncomingRequests.ServiceAdvice.exit(token); }
            assertFalse(Span.fromContext(Context.current()).getSpanContext().isValid(), "the previous context is restored");
        } finally { restore(previous); }
    }

    static void restore(Object previous) {
        if (previous == null) System.getProperties().remove(ADVICE);
        else System.getProperties().put(ADVICE, previous);
    }

    /** A jakarta.servlet request carrying one traceparent header. */
    static Object request(String traceparent) {
        return ServletApp.proxy(jakarta.servlet.http.HttpServletRequest.class, (method, arguments) -> switch (method) {
            case "getHeaders" -> Collections.enumeration("traceparent".equals(arguments[0]) ? List.of(traceparent) : List.<String>of());
            case "getHeader" -> "traceparent".equals(arguments[0]) ? traceparent : null;
            default -> null;
        });
    }

    /** Stands in for IncomingRequests in the published entry. */
    public static final class Recorder {
        static final List<String> CALLS = Collections.synchronizedList(new ArrayList<>());
        public static Object enter(Object request) { CALLS.add("enter " + request); return "token for " + request; }
        public static void exit(Object token) { CALLS.add("exit " + token); }
    }
}
