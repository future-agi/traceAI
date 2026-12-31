package ai.traceai.googleadk;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import ai.traceai.TraceAI;
import ai.traceai.privacy.CredentialText;
import com.google.adk.models.BaseLlm;
import com.google.adk.models.BaseLlmConnection;
import com.google.adk.models.LlmRequest;
import com.google.adk.models.LlmResponse;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Scope;
import io.reactivex.rxjava3.core.Flowable;
import io.reactivex.rxjava3.core.FlowableSubscriber;
import org.reactivestreams.Subscriber;
import org.reactivestreams.Subscription;

import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Traces every model call an ADK agent makes through the wrapped {@link BaseLlm}: one LLM span with the model, the
 * input and output messages (tool calls and tool results included), the tool definitions and the token counts.
 *
 * <pre>
 * LlmAgent agent = LlmAgent.builder().name("helper").model(new TracedLlm(new Gemini(...))).build();
 * </pre>
 *
 * The span is the current span while the model call is subscribed, so the agent's wire capture does not trace the
 * same HTTP call a second time. For a streamed call the span describes the last response ADK receives.
 */
public final class TracedLlm extends BaseLlm {
    private final BaseLlm delegate;
    private final FITracer tracer;

    public TracedLlm(BaseLlm delegate, FITracer tracer) {
        super(delegate.model());
        this.delegate = delegate;
        this.tracer = tracer;
    }

    public TracedLlm(BaseLlm delegate) {
        this(delegate, TraceAI.getTracer());
    }

    @Override
    public Flowable<LlmResponse> generateContent(LlmRequest llmRequest, boolean stream) {
        return Flowable.defer(() -> {
            Span span = tracer.startSpan("call_llm", FISpanKind.LLM);
            Map<String, Object> request = serialized(() -> AdkJson.request(llmRequest));
            AtomicReference<Map<String, Object>> last = new AtomicReference<>(Map.of());
            Flowable<LlmResponse> upstream;
            try (Scope ignored = span.makeCurrent()) {
                upstream = delegate.generateContent(llmRequest, stream);
            } catch (RuntimeException e) {
                finish(span, request, last.get(), e);
                throw e;
            }
            Flowable<LlmResponse> scoped = new Flowable<>() {
                @Override
                protected void subscribeActual(Subscriber<? super LlmResponse> subscriber) {
                    try (Scope ignored = span.makeCurrent()) {
                        upstream.subscribe(subscriber);
                    }
                }
            };
            return scoped
                .doOnNext(response -> last.set(serialized(() -> AdkJson.response(response))))
                .doOnError(error -> finish(span, request, last.get(), error))
                .doOnComplete(() -> finish(span, request, last.get(), null))
                .doOnCancel(() -> finish(span, request, last.get(), null))
                .lift(subscriber -> new Downstream(subscriber, span));
        });
    }

    /**
     * Downstream of the model its span is only the parent of new spans; the wrapper alone writes on it. ADK works on a response, and
     * runs the tools it asks for, while the model call is subscribed.
     */
    private record Downstream(Subscriber<? super LlmResponse> subscriber, Span span) implements FlowableSubscriber<LlmResponse> {
        @Override
        public void onSubscribe(Subscription subscription) {
            subscriber.onSubscribe(subscription);
        }

        @Override
        public void onNext(LlmResponse response) {
            asParentOnly(() -> subscriber.onNext(response));
        }

        @Override
        public void onError(Throwable error) {
            asParentOnly(() -> subscriber.onError(error));
        }

        @Override
        public void onComplete() {
            asParentOnly(subscriber::onComplete);
        }

        private void asParentOnly(Runnable signal) {
            if (Span.current() != span) {
                signal.run();
                return;
            }
            try (Scope ignored = Span.wrap(span.getSpanContext()).makeCurrent()) {
                signal.run();
            }
        }
    }

    /** Serializing for the span never fails the call, whatever it throws. */
    private static Map<String, Object> serialized(java.util.function.Supplier<Map<String, Object>> shape) {
        try {
            return shape.get();
        } catch (Throwable ignored) {
            return Map.of();
        }
    }

    private void finish(Span span, Map<String, Object> request, Map<String, Object> response, Throwable error) {
        if (!span.isRecording()) return;
        try {
            try {
                String failure = error != null ? null : AdkAttributes.llmError(response);
                Map<String, Object> attributes = AdkAttributes.llm(request, response);
                // A failed call's output can carry the error's own text: it follows the same switch as every other error detail.
                if ((error != null || failure != null) && tracer.hidesErrorText()) attributes = AdkAttributes.withoutFailedOutput(attributes);
                SpanAttributes.write(tracer, span, attributes);
                if (error != null) tracer.setContentError(span, error);
                else if (failure != null) {
                    // The model's own error text follows the same switch as every other error detail.
                    span.setStatus(StatusCode.ERROR, tracer.hidesErrorText() ? "" : CredentialText.replace(failure));
                } else span.setStatus(StatusCode.OK);
            } catch (Throwable tracingFailure) {
                // Tracing never fails the model call.
            }
        } finally {
            try {
                span.end();
            } catch (Throwable ignored) {
                // Nothing to do.
            }
        }
    }

    @Override
    public BaseLlmConnection connect(LlmRequest llmRequest) {
        return delegate.connect(llmRequest);
    }
}
