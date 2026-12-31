package ai.traceai.googleadk;

import com.google.adk.agents.LlmAgent;
import com.google.adk.events.Event;
import com.google.adk.models.BaseLlm;
import com.google.adk.models.BaseLlmConnection;
import com.google.adk.models.LlmRequest;
import com.google.adk.models.LlmResponse;
import com.google.adk.runner.InMemoryRunner;
import com.google.adk.tools.BaseTool;
import com.google.adk.tools.ToolContext;
import com.google.genai.types.Content;
import com.google.genai.types.FunctionCall;
import com.google.genai.types.FunctionDeclaration;
import com.google.genai.types.Part;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.reactivex.rxjava3.core.Flowable;
import io.reactivex.rxjava3.core.Single;

import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * Child process for the javaagent module's GoogleAdkE2ETest: a real ADK for Java agent whose model asks for one tool after the other
 * and makes no HTTP call. No tracing code.
 *
 * <p>Arguments: as {@link AdkApp}; the scenario is "tools" (every tool of {@link #TOOLS}), "throws" (a tool that throws) or "repeats"
 * (the last answer repeats the key that a tool returned, after a tool with a large and deeply nested result). It prints whether each
 * tool got the arguments of the model and the events carry the tool's own result ({@code UNCHANGED=}), and the last answer.
 */
public class AdkToolsApp {
    static final String KEY_ANSWER = "Here is your new API key: SeedKey55Qx9. Keep it safe.";
    /** The tools in the order the model asks for them. */
    static final List<String> TOOLS = List.of("printed", "account", "failed", "sentence");
    static final String NOTE = "log in with password=SeedArg55Qx";
    static final Map<String, Object> ARGUMENTS = Map.of("note", NOTE);
    static final Map<String, Object> SENTENCE = Map.of("answer", "The order 4711 ships on Monday; the key point is the date.");
    static final Map<String, Map<String, Object>> RESULTS = Map.of(
        "printed", Map.of("result", "Account(user=ann, password=SeedResult55Qx)"),
        "account", Map.of("user", "ann", "password", "SeedField55Qx", "port", 5432),
        // The shape ADK's own function tool answers with when its function throws.
        "failed", Map.of("status", "error", "message", noDriver().getMessage()),
        "sentence", SENTENCE,
        "large", Map.of("rows", java.util.stream.IntStream.range(0, 9000).boxed().toList(), "tree", nested(60)),
        "profile", Map.of("api_key", "SeedKey55Qx9", "owner", "ann"));

    private static Object nested(int depth) { return depth == 0 ? "leaf" : Map.of("n", nested(depth - 1)); }

    private static SQLException noDriver() {
        try {
            DriverManager.getConnection("jdbc:mysql://db.example.com/shop?user=ann&password=SeedCause55Qx");
            throw new IllegalStateException("a driver answered");
        } catch (SQLException error) {
            return error;
        }
    }

    static final class ScriptedTool extends BaseTool {
        ScriptedTool(String name) { super(name, "a scripted tool"); }

        @Override
        public Optional<FunctionDeclaration> declaration() { return Optional.of(FunctionDeclaration.builder().name(name()).description(description()).build()); }

        @Override
        public Single<Map<String, Object>> runAsync(Map<String, Object> args, ToolContext context) {
            System.out.println("UNCHANGED=" + (args.get("note") == NOTE && args.size() == 1));
            return RESULTS.containsKey(name()) ? Single.just(RESULTS.get(name())) : Single.error(noDriver());
        }
    }

    static final class ScriptedModel extends BaseLlm {
        private final List<String> tools;
        private final String answer;
        ScriptedModel(List<String> tools, String answer) { super("scripted-model"); this.tools = tools; this.answer = answer; }

        @Override
        public Flowable<LlmResponse> generateContent(LlmRequest request, boolean stream) {
            long answered = request.contents().stream().flatMap(c -> c.parts().orElse(List.of()).stream()).filter(p -> p.functionResponse().isPresent()).count();
            Part part = answered >= tools.size() ? Part.fromText(answer)
                : Part.builder().functionCall(FunctionCall.builder().name(tools.get((int) answered)).args(ARGUMENTS).id("call-" + answered).build()).build();
            return Flowable.just(LlmResponse.builder().content(Content.builder().role("model").parts(part).build()).build());
        }

        @Override
        public BaseLlmConnection connect(LlmRequest request) { throw new UnsupportedOperationException(); }
    }

    public static void main(String[] args) {
        boolean repeats = args[4].equals("repeats");
        List<String> names = args[4].equals("throws") ? List.of("throwing") : repeats ? List.of("large", "profile") : TOOLS;
        LlmAgent agent = LlmAgent.builder().name("tools_agent").description("uses tools").model(new ScriptedModel(names, repeats ? KEY_ANSWER : "done")).instruction("Be brief")
            .tools(names.stream().map(ScriptedTool::new).toArray()).build();
        InMemoryRunner runner = new InMemoryRunner(agent);
        var session = runner.sessionService().createSession(runner.appName(), "user-1").blockingGet();
        List<Event> events = new ArrayList<>();
        try {
            runner.runAsync("user-1", session.id(), Content.fromParts(Part.fromText(args[2]))).blockingForEach(events::add);
        } catch (RuntimeException failed) {
            Throwable cause = failed;
            while (!(cause instanceof SQLException) && cause.getCause() != null) cause = cause.getCause();
            System.out.println("UNCHANGED=" + noDriver().getMessage().equals(cause.getMessage()));
        }
        for (Event event : events) event.functionResponses().forEach(response ->
            System.out.println("UNCHANGED=" + RESULTS.get(response.name().orElseThrow()).equals(response.response().orElseThrow())));
        if (!events.isEmpty()) System.out.println("ANSWER=" + events.get(events.size() - 1).stringifyContent());
        AdkApp.printAndFinish(InMemorySpanExporter.create());
    }
}
