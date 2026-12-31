package ai.traceai.auto;

import io.opentelemetry.api.trace.Span;
import io.opentelemetry.context.Context;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** The doctor's servlet entry follows the agent's state, and the servlet advice finds its targets. */
class ServletDoctorStatusTest {
    // Loopback sink that refuses connections: no span leaves this JVM.
    static final Map<String, Object> KEYS = Map.of("api_key", "test-api-key", "secret_key", "test-secret-key", "base_url", "http://127.0.0.1:9");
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

    @Test void theAdviceFindsItsTargets() throws Exception {
        TraceAIAuto.start(KEYS, KeyTransportAgentAmbientTest.noInstrumentation(), Map.of());
        Object token = IncomingRequests.ServiceAdvice.enter(request(TRACEPARENT));
        try {
            assertNotNull(token);
            assertEquals("00f067aa0ba902b7", Span.fromContext(Context.current()).getSpanContext().getSpanId());
        } finally { IncomingRequests.ServiceAdvice.exit(token); }
        IncomingRequests.ServiceAdvice.exit(null);
        assertFalse(Span.fromContext(Context.current()).getSpanContext().isValid(), "the previous context is restored");
    }

    /** A jakarta.servlet request carrying one traceparent header. */
    static Object request(String traceparent) {
        return ServletApp.proxy(jakarta.servlet.http.HttpServletRequest.class, (method, arguments) -> switch (method) {
            case "getHeaders" -> Collections.enumeration("traceparent".equals(arguments[0]) ? List.of(traceparent) : List.<String>of());
            case "getHeader" -> "traceparent".equals(arguments[0]) ? traceparent : null;
            default -> null;
        });
    }
}
