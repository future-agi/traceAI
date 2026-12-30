package ai.traceai.privacy;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;

import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Leaves the connection settings of a call out of a recorded request or response: headers, query parameters, HTTP options,
 * and fields that can hold a credential, such as {@code api_key} or the {@code authorization} of an MCP server. They tell
 * the SDK how to reach a service and are not content of the call.
 *
 * <p>Fields are recognised by name, in any spelling ({@code api_key}, {@code apiKey}, {@code X-Api-Key}). A credential
 * name is left out when it holds text, so a tool parameter with that name keeps its schema. The content of the call is not
 * touched: messages, inputs, outputs and the arguments of tool calls are recorded as they are.</p>
 */
public final class RequestFields {
    /** Left out with everything in them. */
    private static final Set<String> CONNECTION = Set.of("headers", "extraheaders", "additionalheaders", "defaultheaders", "httpheaders",
        "extraquery", "additionalqueryparameters", "defaultquery", "httpoptions", "requestoptions");
    /** Left out when the value is text. */
    private static final Set<String> CREDENTIALS = Set.of("authorization", "authorizationtoken", "proxyauthorization", "apikey", "xapikey",
        "apikeystring", "encodedapikey", "apisecret", "accesstoken", "useraccesstoken", "refreshtoken", "bearertoken", "authtoken",
        "clientsecret", "secretkey", "secretaccesskey", "connectionstring", "password", "privatekey");
    /** Content of the call: nothing in it is a setting. */
    private static final Set<String> CONTENT = Set.of("messages", "message", "chathistory", "contents", "content", "parts", "system",
        "systeminstruction", "instructions", "prompt", "input", "output", "choices", "candidates", "arguments", "args", "toolresults",
        "documents");
    /** Cheap test: most requests hold none of these names and are recorded without being parsed. */
    private static final Pattern CANDIDATE = Pattern.compile("\"[a-z_-]{0,20}(?:headers|query(?:_?parameters)?|options|authorization(?:_?token)?|"
        + "api_?-?key(?:_?string)?|api_?secret|token|client_?secret|secret_?key|access_?key|connection_?string|password|private_?key|"
        + "authentication|server_?url|mcp_?servers)\"", Pattern.CASE_INSENSITIVE);

    private RequestFields() {
    }

    /**
     * The JSON without the fields above.
     * @param json JSON text; any other text is returned as it is
     * @return the text to record, the same instance when nothing is left out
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

    /** @return true when something was left out */
    private static boolean clean(JsonElement value, boolean mcpServer) {
        boolean changed = false;
        if (value.isJsonArray()) {
            for (JsonElement item : value.getAsJsonArray()) changed |= clean(item, mcpServer);
        } else if (value.isJsonObject()) {
            JsonObject object = value.getAsJsonObject();
            boolean mcp = mcpServer || "mcp".equals(text(object, "type"));
            for (Map.Entry<String, JsonElement> field : List.copyOf(object.entrySet())) {
                String name = field.getKey().replace("_", "").replace("-", "").toLowerCase(Locale.ROOT);
                JsonElement child = field.getValue();
                if (isLeftOut(name, child)) {
                    object.remove(field.getKey());
                    changed = true;
                } else if ("properties".equals(name) && child.isJsonObject()) {
                    // A JSON schema: its keys are names of tool parameters.
                    for (Map.Entry<String, JsonElement> parameter : child.getAsJsonObject().entrySet()) changed |= clean(parameter.getValue(), false);
                } else if (mcp && (name.equals("url") || name.equals("serverurl")) && isText(child)) {
                    String address = withoutUserAndQuery(child.getAsString());
                    if (!address.equals(child.getAsString())) {
                        object.addProperty(field.getKey(), address);
                        changed = true;
                    }
                } else if (!CONTENT.contains(name)) {
                    changed |= clean(child, name.equals("mcpservers"));
                }
            }
        }
        return changed;
    }

    private static boolean isLeftOut(String name, JsonElement value) {
        if (CONNECTION.contains(name)) return !value.isJsonNull() && !isSchema(value);
        if (CREDENTIALS.contains(name)) return isText(value);
        // The way a data source signs in: {"type": "api_key", "key": "..."}.
        return name.equals("authentication") && value.isJsonObject() && value.getAsJsonObject().has("type") && !isSchema(value);
    }

    /** {"type": "object", ...} describes a parameter and holds no value of its own. */
    private static boolean isSchema(JsonElement value) {
        return value.isJsonObject() && Set.of("object", "string", "array").contains(String.valueOf(text(value.getAsJsonObject(), "type")));
    }

    private static String withoutUserAndQuery(String address) {
        int end = address.indexOf('?');
        String result = end < 0 ? address : address.substring(0, end);
        int start = result.indexOf("://");
        if (start < 0) return result;
        int path = result.indexOf('/', start + 3);
        int at = result.lastIndexOf('@', path < 0 ? result.length() : path);
        return at < start ? result : result.substring(0, start + 3) + result.substring(at + 1);
    }

    private static boolean isText(JsonElement value) {
        return value.isJsonPrimitive() && value.getAsJsonPrimitive().isString();
    }

    private static String text(JsonObject object, String key) {
        JsonElement value = object.get(key);
        return value != null && isText(value) ? value.getAsString() : null;
    }
}
