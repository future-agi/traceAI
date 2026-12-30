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

    private static final class Call {
        private String id;
        private String name;
        private final StringBuilder arguments = new StringBuilder();
    }

    /** @return false when text was left out because the limit is reached */
    boolean add(JsonElement deltas) {
        if (deltas == null || !deltas.isJsonArray()) return true;
        boolean complete = true;
        for (JsonElement item : deltas.getAsJsonArray()) {
            JsonObject delta = item.getAsJsonObject();
            int index = delta.has("index") ? delta.get("index").getAsInt() : 0;
            String id = OpenAITrace.string(delta, "id");
            JsonObject function = delta.has("function") && delta.get("function").isJsonObject()
                ? delta.getAsJsonObject("function") : new JsonObject();
            String name = OpenAITrace.string(function, "name");
            String arguments = OpenAITrace.string(function, "arguments");
            int length = length(id) + length(name) + length(arguments);
            if (length > LIMIT - size) {
                complete = false;
                continue;
            }
            size += length;
            Call call = calls.computeIfAbsent(index, ignored -> new Call());
            if (id != null) call.id = id;
            if (name != null) call.name = name;
            if (arguments != null) call.arguments.append(arguments);
        }
        return complete;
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

    private static int length(String value) { return value == null ? 0 : value.length(); }
}
