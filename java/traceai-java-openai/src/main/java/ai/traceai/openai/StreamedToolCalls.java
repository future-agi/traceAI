package ai.traceai.openai;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import java.util.TreeMap;

/** Assembles the tool calls of one streamed choice from their deltas, within a size limit. */
final class StreamedToolCalls {
    private static final int LIMIT = 32000;
    private final TreeMap<Integer, Call> calls = new TreeMap<>();
    private int size;
    private boolean full;

    private static final class Call {
        private String id;
        private String name;
        private final StringBuilder arguments = new StringBuilder();
    }

    /**
     * Adds the deltas of one chunk. The recorded arguments are always a prefix of the real ones:
     * after the limit is reached nothing more is added.
     * @return false when text was left out because the limit is reached
     */
    boolean add(JsonElement deltas) {
        if (deltas == null || !deltas.isJsonArray()) return true;
        for (JsonElement item : deltas.getAsJsonArray()) {
            if (full) return false;
            JsonObject delta = item.getAsJsonObject();
            int index = delta.has("index") ? delta.get("index").getAsInt() : 0;
            JsonObject function = delta.has("function") && delta.get("function").isJsonObject()
                ? delta.getAsJsonObject("function") : new JsonObject();
            // Some providers repeat these fields as empty text in later chunks.
            String id = notEmpty(OpenAITrace.string(delta, "id"));
            String name = notEmpty(OpenAITrace.string(function, "name"));
            String arguments = OpenAITrace.string(function, "arguments");
            int header = length(id) + length(name);
            if (header > LIMIT - size) {
                full = true;
                return false;
            }
            size += header;
            Call call = calls.computeIfAbsent(index, ignored -> new Call());
            if (id != null) call.id = id;
            if (name != null) call.name = name;
            if (arguments != null) {
                int fits = Math.min(arguments.length(), LIMIT - size);
                call.arguments.append(arguments, 0, fits);
                size += fits;
                full = fits < arguments.length();
            }
        }
        return !full;
    }

    boolean isEmpty() { return calls.isEmpty(); }

    /** The calls in the shape of a complete, non-streamed message. */
    JsonArray toJson() {
        JsonArray result = new JsonArray();
        for (Call call : calls.values()) {
            JsonObject function = new JsonObject();
            function.addProperty("name", call.name);
            function.addProperty("arguments", call.arguments.toString());
            JsonObject json = new JsonObject();
            json.addProperty("id", call.id);
            json.addProperty("type", "function");
            json.add("function", function);
            result.add(json);
        }
        return result;
    }

    private static String notEmpty(String value) { return value == null || value.isEmpty() ? null : value; }

    private static int length(String value) { return value == null ? 0 : value.length(); }
}
