package ai.traceai.langchain4j;

import ai.traceai.*;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Scope;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.concurrent.CompletionException;
import java.util.concurrent.CompletionStage;

/**
 * Factory for creating traced proxies of LangChain4j AiServices.
 * Traces every service method. The span of a CompletionStage method ends when the stage completes.
 * The span of a lazy TokenStream or Flow.Publisher method covers only the call that creates the
 * stream, so it has the input but not the answer. Attach LangChain4jListener to the streaming model
 * for spans with the answer; this proxy does not observe tool execution.
 *
 * <p>Usage:</p>
 * <pre>
 * interface Assistant {
 *     String chat(String message);
 * }
 *
 * ChatLanguageModel model = OpenAiChatModel.builder()
 *     .apiKey("...")
 *     .build();
 *
 * Assistant assistant = TracedAiServices.create(Assistant.class,
 *     AiServices.builder(Assistant.class)
 *         .chatLanguageModel(model)
 *         .build()
 * );
 *
 * String response = assistant.chat("Hello!");
 * </pre>
 */
public final class TracedAiServices {

    private TracedAiServices() {
        throw new UnsupportedOperationException("Utility class cannot be instantiated");
    }

    /**
     * Creates a traced proxy for an AiService interface.
     *
     * @param serviceInterface the AiService interface class
     * @param service          the built AiService instance
     * @param <T>              the service interface type
     * @return a traced proxy of the service
     */
    public static <T> T create(Class<T> serviceInterface, T service) {
        return create(serviceInterface, service, TraceAI.getTracer());
    }

    /**
     * Creates a traced proxy for an AiService interface with a custom tracer.
     *
     * @param serviceInterface the AiService interface class
     * @param service          the built AiService instance
     * @param tracer           the FITracer for instrumentation
     * @param <T>              the service interface type
     * @return a traced proxy of the service
     */
    @SuppressWarnings("unchecked")
    public static <T> T create(Class<T> serviceInterface, T service, FITracer tracer) {
        return (T) Proxy.newProxyInstance(
            serviceInterface.getClassLoader(),
            new Class<?>[]{serviceInterface},
            (proxy, method, args) -> invokeWithTracing(service, serviceInterface, method, args, tracer)
        );
    }

    private static Object invokeWithTracing(
            Object target,
            Class<?> serviceInterface,
            Method method,
            Object[] args,
            FITracer tracer) throws Throwable {

        // AiServices permits package-private interfaces in application code.
        if (!method.canAccess(target)) method.trySetAccessible();

        if (method.getDeclaringClass() == Object.class) {
            try {
                return method.invoke(target, args);
            } catch (InvocationTargetException e) {
                throw e.getCause();
            }
        }

        String spanName = "AiService." + serviceInterface.getSimpleName() + "." + method.getName();
        Span span = tracer.startSpan(spanName, FISpanKind.AGENT);
        boolean deferred = false;

        try (Scope scope = span.makeCurrent()) {
            // Set service attributes
            span.setAttribute("langchain4j.service", serviceInterface.getSimpleName());
            span.setAttribute("langchain4j.method", method.getName());

            // Capture input parameters
            boolean hideInput = tracer.getConfig().isHideInputs() || tracer.getConfig().isHideInputMessages();
            if (args != null && args.length > 0) {
                StringBuilder inputBuilder = new StringBuilder();
                String[] paramNames = getParameterNames(method);

                for (int i = 0; i < args.length && !hideInput; i++) {
                    String value = args[i] != null ? args[i].toString() : null;
                    if (i > 0) inputBuilder.append(", ");
                    inputBuilder.append(paramNames[i]).append("=").append(value);
                    tracer.setAttribute(span, "langchain4j.param." + paramNames[i], value);
                }

                tracer.setInputValue(span, inputBuilder.toString()); // writes only a mark when messages are hidden
            }

            // Invoke the method
            Object result = method.invoke(target, args);

            boolean hideOutput = tracer.getConfig().isHideOutputs() || tracer.getConfig().isHideOutputMessages();
            if (result instanceof CompletionStage<?> stage) {
                stage.whenComplete((value, error) -> {
                    try {
                        if (error != null) {
                            Throwable cause = error instanceof CompletionException && error.getCause() != null
                                    ? error.getCause() : error;
                            tracer.setError(span, cause);
                        } else {
                            if (value != null)
                                tracer.setOutputValue(span, hideOutput ? "" : value.toString());
                            span.setStatus(StatusCode.OK);
                        }
                    } finally {
                        span.end();
                    }
                });
                deferred = true;
                return result; // Preserve identity and cancellation semantics of the original future.
            }

            // Capture output
            if (result != null) {
                tracer.setOutputValue(span, hideOutput ? "" : result.toString());
            }

            span.setStatus(StatusCode.OK);
            return result;

        } catch (InvocationTargetException e) {
            Throwable cause = e.getCause();
            tracer.setError(span, cause);
            throw cause;
        } catch (Exception e) {
            tracer.setError(span, e);
            throw e;
        } finally {
            if (!deferred) span.end();
        }
    }

    private static String[] getParameterNames(Method method) {
        // Try to get actual parameter names (requires -parameters compiler flag)
        String[] names = new String[method.getParameterCount()];
        var parameters = method.getParameters();

        for (int i = 0; i < parameters.length; i++) {
            if (parameters[i].isNamePresent()) {
                names[i] = parameters[i].getName();
            } else {
                names[i] = "arg" + i;
            }
        }

        return names;
    }
}
