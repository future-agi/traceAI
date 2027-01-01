package ai.traceai.privacy;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;
import com.google.gson.JsonPrimitive;

import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Replaces the values of request fields that can hold a credential with {@code <redacted>}, in a recorded request or a
 * response that repeats it: each value of headers and query parameters, fields such as {@code api_key} or
 * {@code authorization}, and what can be a credential in the address of an MCP server (see {@link ServerAddress}). The names
 * and empty values stay.
 *
 * <p>Fields are recognised by name, in any spelling ({@code api_key}, {@code apiKey}, {@code X-Api-Key}). Only settings are
 * read. The content of the call is recorded as it is: messages, inputs, outputs, the arguments of tool calls, tools and their
 * examples, and schemas.</p>
 */
public final class RequestFields {
    /** Headers and query parameters: each value is replaced. */
    private static final Set<String> NAMED_VALUES = Set.of("headers", "extraheaders", "additionalheaders", "defaultheaders", "httpheaders",
        "extraquery", "additionalqueryparameters", "defaultquery");
    private static final Set<String> CREDENTIALS = Set.of("authorization", "authorizationtoken", "proxyauthorization", "apikey", "xapikey",
        "apikeystring", "encodedapikey", "apisecret", "accesstoken", "useraccesstoken", "refreshtoken", "bearertoken", "authtoken",
        "clientsecret", "secretkey", "secretaccesskey", "connectionstring", "password", "privatekey");
    /** Content of the call and schemas: nothing in it is a setting. */
    private static final Set<String> CONTENT = Set.of("messages", "message", "chathistory", "contents", "content", "parts", "system",
        "systeminstruction", "instructions", "prompt", "input", "output", "choices", "candidates", "arguments", "args", "toolcalls", "toolresults",
        "documents", "inputschema", "inputexamples", "schema", "properties");
    /** Cheap test: most requests hold none of these names and are recorded without being parsed. */
    private static final Pattern CANDIDATE = Pattern.compile("\"[a-z_-]{0,20}(?:headers|query(?:_?parameters)?|authorization(?:_?token)?|"
        + "api_?-?key(?:_?string)?|api_?secret|token|client_?secret|secret_?key|access_?key|connection_?string|password|private_?key|"
        + "authentication|server_?url|mcp_?servers)\"", Pattern.CASE_INSENSITIVE);
    private static final JsonPrimitive REDACTED = new JsonPrimitive(KnownSecrets.PLACEHOLDER);

    private RequestFields() {
    }

    /**
     * The JSON without the values above.
     * @param json JSON text; any other text is returned as it is
     * @return the text to record, the same instance when nothing is replaced
     */
    public static String withoutCredentials(String json) {
        if (json == null || !CANDIDATE.matcher(json).find()) return json;
        try {
            JsonElement tree = JsonParser.parseString(json);
            return clean(tree, false) ? tree.toString() : json;
        } catch (JsonParseException | StackOverflowError notReadable) {
            return json;
        }
    }

    /** @return true when something was replaced */
    private static boolean clean(JsonElement value, boolean mcpServer) {
        boolean changed = false;
        if (value.isJsonArray()) {
            for (JsonElement item : value.getAsJsonArray()) changed |= clean(item, mcpServer);
        } else if (value.isJsonObject()) {
            JsonObject object = value.getAsJsonObject();
            for (Map.Entry<String, JsonElement> field : List.copyOf(object.entrySet())) {
                String name = field.getKey().replace("_", "").replace("-", "").toLowerCase(Locale.ROOT);
                JsonElement child = field.getValue();
                if (CONTENT.contains(name) || isEmpty(child)) continue;
                if (CREDENTIALS.contains(name)) {
                    object.add(field.getKey(), REDACTED);
                    changed = true;
                } else if (NAMED_VALUES.contains(name)) {
                    if (child.isJsonObject()) redactValues(child.getAsJsonObject(), "");
                    else object.add(field.getKey(), REDACTED);
                    changed = true;
                } else if (name.equals("authentication") && child.isJsonObject()) {
                    // The way a data source signs in: {"type": "api_key", "key": "..."}.
                    redactValues(child.getAsJsonObject(), "type");
                    changed = true;
                } else if (mcpServer && (name.equals("url") || name.equals("serverurl"))) {
                    String address = isText(child) ? ServerAddress.withoutCredentials(child.getAsString()) : null;
                    if (address != null && !address.equals(child.getAsString())) {
                        object.addProperty(field.getKey(), address);
                        changed = true;
                    }
                } else if (name.equals("tools") && child.isJsonArray()) {
                    changed |= cleanTools(child.getAsJsonArray());
                } else {
                    changed |= clean(child, name.equals("mcpservers"));
                }
            }
        }
        return changed;
    }

    /** Reads the MCP servers among the tools. Any other tool describes itself to the model and holds no settings of a call. */
    private static boolean cleanTools(JsonArray tools) {
        boolean changed = false;
        for (JsonElement tool : tools) {
            if (tool.isJsonObject() && new JsonPrimitive("mcp").equals(tool.getAsJsonObject().get("type"))) changed |= clean(tool, true);
        }
        return changed;
    }

    private static void redactValues(JsonObject fields, String kept) {
        for (Map.Entry<String, JsonElement> field : List.copyOf(fields.entrySet())) {
            JsonElement value = field.getValue();
            boolean empty = value.isJsonNull() || isText(value) && value.getAsString().isEmpty();
            if (!empty && !field.getKey().equals(kept)) fields.add(field.getKey(), REDACTED);
        }
    }

    private static boolean isEmpty(JsonElement value) {
        return value.isJsonNull() || isText(value) && value.getAsString().isEmpty()
            || value.isJsonObject() && value.getAsJsonObject().size() == 0 || value.isJsonArray() && value.getAsJsonArray().size() == 0;
    }

    private static boolean isText(JsonElement value) {
        return value.isJsonPrimitive() && value.getAsJsonPrimitive().isString();
    }
}
