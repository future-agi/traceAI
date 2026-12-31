package ai.traceai.googleadk;

import ai.traceai.FITracer;
import ai.traceai.TraceConfig;
import com.google.adk.agents.Callbacks;
import com.google.adk.agents.LlmAgent;
import com.google.adk.models.BaseLlm;
import com.google.adk.models.BaseLlmConnection;
import com.google.adk.models.LlmRequest;
import com.google.adk.models.LlmResponse;
import com.google.adk.runner.InMemoryRunner;
import com.google.genai.errors.ClientException;
import com.google.genai.types.Content;
import com.google.genai.types.Part;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.reactivex.rxjava3.core.Flowable;
import io.reactivex.rxjava3.core.Maybe;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Child process for the javaagent module's GoogleAdkE2ETest: users who ask at the same time, and then one after the other, a model whose
 * login has failed once. Every call fails with that one exception object, on a thread that serves other calls too.
 *
 * <p>Arguments (the same positions as AdkApp, the second unused): mode ("plain" or "wrapped"), the start of each question, what the
 * application's error callback does ("none", "passes", "answers" every second call, "throws" or "wraps"), and the number of users.
 */
public class AdkSharedErrorApp {
    static final ClientException LOGIN_FAILED = new ClientException(401, "UNAUTHENTICATED", "SEED-LOGIN-FAILED");
    /** Mode "wrapped": the model goes through TracedLlm. */
    static FITracer wrapper;

    static final class Model extends BaseLlm {
        Model() { super("gemini-2.0-flash"); }

        @Override
        public Flowable<LlmResponse> generateContent(LlmRequest request, boolean stream) {
            return Flowable.<LlmResponse>error(LOGIN_FAILED).delaySubscription(20, TimeUnit.MILLISECONDS);
        }

        @Override
        public BaseLlmConnection connect(LlmRequest request) { throw new UnsupportedOperationException(); }
    }

    /** The callback logs for a while and then does what {@code kind} says. */
    static Maybe<LlmResponse> onError(String kind, int user, Exception error) {
        Maybe<LlmResponse> outcome = switch (kind) {
            case "answers" -> user % 2 == 0 ? Maybe.empty()
                : Maybe.just(LlmResponse.builder().content(Content.builder().role("model").parts(Part.fromText("SORRY-" + user)).build()).build());
            case "throws" -> Maybe.error(new IllegalStateException("SEED-CALLBACK-FAILED"));
            case "wraps" -> Maybe.error(new IllegalStateException("SEED-CALLBACK-FAILED", error));
            default -> Maybe.empty();
        };
        return outcome.delaySubscription(Flowable.timer(50, TimeUnit.MILLISECONDS));
    }

    static void ask(String kind, String prompt, int user) {
        BaseLlm model = wrapper == null ? new Model() : new TracedLlm(new Model(), wrapper);
        LlmAgent.Builder builder = LlmAgent.builder().name("agent").description("answers questions").model(model).instruction("Be brief");
        if (!kind.equals("none")) builder.onModelErrorCallback((Callbacks.OnModelErrorCallback) (context, request, error) -> onError(kind, user, error));
        InMemoryRunner runner = new InMemoryRunner(builder.build());
        String userId = "user-" + user;
        var session = runner.sessionService().createSession(runner.appName(), userId).blockingGet();
        try {
            runner.runAsync(userId, session.id(), Content.fromParts(Part.fromText(prompt + "-" + userId))).toList().blockingGet();
            System.out.println("ANSWERED=" + userId);
        } catch (RuntimeException error) {
            System.out.println("REFUSED=" + userId + " " + error);
        }
    }

    public static void main(String[] args) throws Exception {
        String prompt = args[2], kind = args[3];
        int users = Integer.parseInt(args[4]);
        if (args[0].equals("wrapped")) wrapper = new FITracer(SdkTracerProvider.builder().build().get("wrapper"), TraceConfig.builder().build());
        CountDownLatch start = new CountDownLatch(1);
        List<Thread> threads = new ArrayList<>();
        for (int i = 0; i < users; i++) {
            int user = i;
            Thread thread = new Thread(() -> { try { start.await(); } catch (InterruptedException e) { return; } ask(kind, prompt, user); }, "user-" + i);
            thread.start(); threads.add(thread);
        }
        start.countDown();
        for (Thread thread : threads) thread.join();
        for (int user = users; user < users + 4; user++) ask(kind, prompt, user);
        AdkApp.printAndFinish(InMemorySpanExporter.create());
    }
}
