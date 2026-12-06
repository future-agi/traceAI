package ai.traceai.auto;

import java.util.*;

/** S1 bounded, data-only snapshots; all credential/media recognition belongs to the S6 catalog. */
final class WirePrivacy {
    private static final PrivacyCatalog CATALOG = PrivacyCatalog.INSTANCE;
    // Image hiding is an S1 capture control, separate from unconditional S6 raw-media recognition.
    private static final Set<String> IMAGE_FILES = Set.of("file", "filedata", "fileuri", "fileurl", "file.uri", "file.url");
    private static final Set<String> CONTAINERS = Set.of("java.util.ArrayList", "java.util.LinkedList", "java.util.HashMap", "java.util.LinkedHashMap", "java.util.TreeMap",
        "java.util.HashSet", "java.util.LinkedHashSet", "java.util.TreeSet", "java.util.Arrays$ArrayList", "java.util.Collections$CopiesList",
        "java.util.Collections$EmptyList", "java.util.Collections$EmptyMap", "java.util.Collections$EmptySet", "java.util.Collections$SingletonList", "java.util.Collections$SingletonMap", "java.util.Collections$SingletonSet");
    private final KnownSecrets.Snapshot secrets;
    private final boolean hideImages, emit;
    private int nodes, characters;
    /** how deep the walk is inside a parsed JSON string (its leaves and keys) or a JSON fragment in prose. Those texts are
     *  written into the string that holds them, and only that final string is swept ({@link CredentialPairs#sweep}). */
    private int inner;
    boolean failed;
    record Scope(Map<String, PrivacyCatalog.Hint> hints, Set<String> imageParents) {
        static final Scope EMPTY = new Scope(Map.of(), Set.of());
    }

    WirePrivacy(Map<String, String> headers, AutoConfig config) {
        KnownSecrets.observe(headers, null);
        if (config != null) config.credentialValues.forEach(KnownSecrets.PROCESS::register);
        secrets = KnownSecrets.PROCESS.snapshot();
        hideImages = config != null && config.hides("FI_HIDE_INPUT_IMAGES");
        emit = false;
    }
    WirePrivacy(KnownSecrets.Snapshot secrets, boolean hideImages) { this(secrets, hideImages, true); }
    private WirePrivacy(KnownSecrets.Snapshot secrets, boolean hideImages, boolean emit) {
        this.secrets = secrets; this.hideImages = hideImages; this.emit = emit;
    }
    static WirePrivacy capture(AutoConfig config) {
        return new WirePrivacy(KnownSecrets.PROCESS.snapshot(), config.hides("FI_HIDE_INPUT_IMAGES"), false);
    }
    /** The session id set through ContextAttributes.usingSession, as written on the agent's own spans. */
    static final String SESSION_ID = "session.id";
    /**
     * The context API's session id is an identifier, like gen_ai.conversation.id, which carries the
     * same value: its name is not a credential marker. Known secrets, credential shapes, URL
     * credentials and media inside the value are still removed.
     */
    synchronized String sessionValue(String value) {
        nodes = 0; characters = 0; inner = 0;
        try { return string(value, "", 0, Scope.EMPTY, false, false, true); }
        catch (Throwable ignored) { failed = true; return "<redacted>"; }
    }
    String text(String value) { return value == null ? null : (String)clean(value); }
    Object clean(Object value) { return clean("", value); }
    Object clean(String key, Object value) { return clean(key, value, Scope.EMPTY, true); }
    synchronized Object clean(String key, Object value, Scope scope, boolean framed) {
        nodes = 0; characters = 0; inner = 0;
        try { return clean(value, key, 0, scope, false, false, framed); }
        catch (Throwable ignored) { failed = true; return "<redacted>"; }
    }
    static boolean credentialKey(String key) { return CATALOG.credentialName(key); }
    Scope scope(Map<String, Object> values, String parent, Scope inherited) {
        if (values.size() > CATALOG.maxNodes) throw new IllegalStateException("Privacy structure budget");
        // Hint inspection must not execute an arbitrary List implementation's getters.
        Map<String, Object> safe = new LinkedHashMap<>(); Set<String> images = new HashSet<>(inherited.imageParents);
        for (var entry : values.entrySet()) {
            Object value = entry.getValue(); String name = entry.getKey();
            String full = parent.isEmpty() ? name : parent + "." + name;
            if (value instanceof String || value instanceof List<?> && trustedContainer(value)) safe.put(name, value);
            if (hideImages && imageDiscriminator(PrivacyCatalog.leaf(name), value)) images.add(PrivacyCatalog.hintParent(full));
        }
        return new Scope(CATALOG.indexHints(safe, parent, inherited.hints), images);
    }
    private boolean hiddenImage(String key, Scope scope) {
        if (!hideImages) return false;
        if (imageKey(key)) return true;
        String canonical = String.join(".", PrivacyCatalog.path(key, true));
        for (String parent : scope.imageParents) if (parent.isEmpty() || canonical.equals(parent) || canonical.startsWith(parent + ".")) return true;
        return false;
    }
    /** The longest path whose names are read one by one; a longer one is exported as the placeholder. */
    static final int MAX_PATH = 2048;
    private static boolean longPath(String key, String name) { return key.length() + 1 + name.length() > MAX_PATH; }
    private Object tooLong() {
        if (++nodes > CATALOG.maxNodes) throw new IllegalStateException("Privacy structure budget");
        return "<redacted>";
    }
    private Object clean(Object value, String key, int depth, Scope scope, boolean media, boolean audio, boolean framed) {
        if (++nodes > CATALOG.maxNodes || depth > CATALOG.maxDepth) throw new IllegalStateException("Privacy structure budget");
        if (credentialKey(key) || hiddenImage(key, scope)) return "<redacted>";
        boolean jdk = value != null && trustedContainer(value);
        if (jdk && value instanceof Map<?, ?> map) {
            if (map.size() > CATALOG.maxNodes - nodes) throw new IllegalStateException("Privacy structure budget");
            Map<String, Object> values = new LinkedHashMap<>();
            for (var entry : map.entrySet()) {
                String name = entry.getKey() instanceof String s ? s : entry.getKey() == null ? "null" : entry.getKey().getClass().getName();
                characters += name.length(); if (characters > CATALOG.maxText) throw new IllegalStateException("Privacy text budget");
                values.put(name, entry.getValue());
            }
            if (hideImages && imageObject(values)) return "<redacted>";
            Scope local = scope(values, key, scope); Map<String, Object> result = new LinkedHashMap<>();
            for (var entry : values.entrySet()) {
                String name = entry.getKey();
                // A path longer than MAX_PATH is read as a credential name (fail closed): every name check reads the whole path, so one
                // very long key above many children would cost its length once per child.
                Object cleaned = longPath(key, name) ? tooLong() : clean(entry.getValue(), key.isEmpty() ? name : key + "." + name, depth + 1, local, media, audio, true);
                // Two keys that are one after scrubbing: one key is kept, in the first one's place, and its value is the placeholder.
                String scrubbed = mapKey(name);
                result.put(scrubbed, result.containsKey(scrubbed) ? "<redacted>" : cleaned);
            }
            return result;
        }
        var context = CATALOG.context(key, media, audio, scope.hints);
        if (jdk && value instanceof Collection<?> list) {
            if (list.size() > CATALOG.maxNodes - nodes) throw new IllegalStateException("Privacy structure budget");
            if (context.payload() && !list.isEmpty() && list.stream().allMatch(item -> item instanceof Number || item instanceof Boolean)) return CATALOG.otherMedia();
            List<Object> result = new ArrayList<>(); int i = 0;
            for (Object item : list) { result.add(longPath(key, "0") ? tooLong() : clean(item, key + "." + i, depth + 1, scope, media, audio, true)); i++; }
            return result;
        }
        if (value != null && value.getClass().isArray()) {
            int length = java.lang.reflect.Array.getLength(value);
            if (length > CATALOG.maxNodes - nodes) throw new IllegalStateException("Privacy structure budget");
            List<Object> array = new ArrayList<>(length);
            for (int i = 0; i < length; i++) array.add(java.lang.reflect.Array.get(value, i));
            return clean(array, key, depth + 1, scope, media, audio, framed);
        }
        if (value == null) return null;
        if (value instanceof Boolean || value instanceof Long || value instanceof Integer || value instanceof Short || value instanceof Byte || value instanceof Double || value instanceof Float)
            return context.payload() && !CATALOG.scalarMetric(key, value, media, audio, scope.hints) ? CATALOG.otherMedia() : value;
        if (value instanceof String text) return string(text, key, depth, scope, media, audio, framed);
        return string(value.getClass().getName(), "", depth + 1, Scope.EMPTY, false, false, true);
    }
    private static boolean trustedContainer(Object value) {
        Class<?> type = value.getClass();
        if (type == com.google.gson.internal.LinkedTreeMap.class) return true;
        if (type.getClassLoader() != null) return false;
        String name = type.getName();
        return name.startsWith("java.util.ImmutableCollections$") || CONTAINERS.contains(name);
    }
    private String string(String text, String key, int depth, Scope scope, boolean media, boolean audio, boolean framed) {
        characters += text.length();
        if (characters > CATALOG.maxText) throw new IllegalStateException("Privacy text budget");
        String replacement = CATALOG.mediaString(text, key, media, audio, scope.hints, framed);
        if (replacement != null) return replacement;
        if (key.equals("gen_ai.request.parameters") || key.equals("llm.invocation_parameters")) {
            if (!boundedJson(text)) return "<redacted>";
            Object parsed = WireCore.parse(text);
            if (!(parsed instanceof Map)) return "<redacted>";
            text = WireCore.dump(WireCore.invocationParameters(WireCore.map(parsed)));
        }
        String original = text;
        String trimmed = text.stripLeading();
        boolean structured = trimmed.startsWith("{") || trimmed.startsWith("[");
        if (structured) {
            if (!boundedJson(text)) return "<redacted>";
            Object json = WireCore.parse(text);
            if (json instanceof Map || json instanceof List) {
                var context = CATALOG.context(key, media, audio, scope.hints);
                Object scrubbed;
                inner++;
                try { scrubbed = clean(json, "", depth + 1, Scope.EMPTY, context.media(), context.audio(), true); }
                finally { inner--; }
                String sanitized = WireCore.dump(scrubbed);
                if (!WireCore.dump(json).equals(sanitized)) text = rawLineSeparators(sanitized);
            } else return "<redacted>";
        } else text = fields(embedded(text, depth));
        // The pair rule is not run over the re-dumped JSON of a structured string: each leaf string of that JSON has been through it
        // already, and a second pass can run on across later fields.
        // A raw registry scan can return the marker on exhaustion. Do not mistake that fallback
        // for a successfully inspected escaped leaf and continue exporting its enclosing object.
        if (emit && text.indexOf('\\') >= 0) secrets.requireScanBudget(text.length());
        if (!structured && framed && CATALOG.wholeUrl(text)) return exportText(original, wholeUrl(text), false, false);
        return exportText(original, credentialText(CATALOG.text(text, framed), !structured), false, structured);
    }
    /** Do not change an inner string before the base walk has matched the original serialized
     * document (a raw registered secret may cross member punctuation and whitespace). */
    private String exportText(String original, String text, boolean key, boolean document) {
        if (!emit) return text;
        boolean carry = !document && secrets.longest() > 0 && original.indexOf('\\') >= 0 && !original.equals(text);
        if (!carry && (inner > 0 || text.indexOf('\\') < 0)) return text;
        if (document) {
            if (!boundedJson(text)) throw new IllegalStateException("Privacy document depth budget");
            Object parsed = WireCore.parse(text);
            if (parsed instanceof Map || parsed instanceof List)
                return checkedOutput(text, CredentialPairs.sweep(documentEdits(text, parsed, 0).apply(), true));
        }
        EscapedSpellings.Edits edits = inner == 0 ? spellingEdits(text, key, 0) : new EscapedSpellings.Edits(text);
        if (carry) {
            chargeEscaped(original.length(), 0);
            List<int[]> documents = new ArrayList<>();
            if (!key && !fragments(original, (a, b, fragment, parsed) -> documents.add(new int[]{a, b})))
                throw new IllegalStateException("Privacy document depth budget");
            EscapedSpellings.carry(secrets, original, text, edits, documents);
        }
        if (inner > 0) {
            // A crossing raw owner would require a second projection through a later container
            // rewrite. Never change that rewrite's input or lose a raw match across members.
            if (!edits.empty()) throw new IllegalStateException("Privacy nested source projection budget");
            return text;
        }
        CredentialPairs.sweepEdits(text, edits);
        return checkedOutput(text, edits.apply());
    }

    private String checkedOutput(String base, String output) {
        // A short sensitive query value can expand into a marker. Reserve room for the same
        // raw and escaped reads on re-export rather than emitting a value that then overflows.
        int growth = output.length() - base.length();
        if (growth > 0) {
            chargeEscaped(growth, 0);
            if (output.indexOf('\\') >= 0) chargeEscaped(growth, 0);
            secrets.requireScanBudget(output.length());
        }
        return output;
    }

    private void chargeEscaped(int length, int depth) {
        if (depth > CATALOG.maxDepth || length > CATALOG.maxText - characters)
            throw new IllegalStateException("Privacy escaped text budget");
        characters += length;
    }
    private EscapedSpellings.Edits spellingEdits(String text, boolean key, int depth) {
        var edits = new EscapedSpellings.Edits(text);
        if (text.indexOf('\\') < 0) return edits;
        chargeEscaped(text.length(), depth);
        List<int[]> documents = new ArrayList<>();
        if (!key && !fragments(text, (start, end, fragment, parsed) -> {
            // E.g. the index [0] in a URL query name has no container escape to protect.
            if (fragment.indexOf('\\') < 0) return;
            documents.add(new int[]{start, end});
            documentEdits(fragment, parsed, depth).each((first, last, write) -> edits.add(start + first, start + last, write));
        })) throw new IllegalStateException("Privacy document depth budget");
        if (documents.size() != 1 || documents.get(0)[1] - documents.get(0)[0] != text.length())
            new EscapedSpellings(text, edits, documents).collect(secrets);
        return edits;
    }

    /** Work on logical strings, never on a container-wide decoded view. Lift each edit through
     * its token, retaining whitespace, numeric lexemes and unrelated escapes. If keys collide,
     * render the cleaned object instead of writing duplicate members into serialized text. */
    private EscapedSpellings.Edits documentEdits(String document, Object parsed, int depth) {
        var edits = new EscapedSpellings.Edits(document);
        Map<String, String> names = new HashMap<>(), values = new HashMap<>();
        for (int i = 0; i < document.length();) {
            if (document.charAt(i) != '"') { i++; continue; }
            int start = i + 1, end = quotedEnd(document, i) - 1;
            i = end + 1;
            String raw = document.substring(start, end);
            if (raw.indexOf('\\') < 0) continue;
            var token = EscapedSpellings.jsonString(raw);
            if (token.text.indexOf('\\') < 0) continue;
            int next = i;
            while (next < document.length() && Character.isWhitespace(document.charAt(next))) next++;
            boolean key = next < document.length() && document.charAt(next) == ':';
            var logical = spellingEdits(token.text, key, depth + 1);
            if (logical.empty()) continue;
            token.project(logical, edits, start);
            (key ? names : values).put(token.text, checkedOutput(token.text, logical.apply()));
        }
        if (!names.isEmpty()) {
            boolean[] collision = {false};
            Object clean = renamed(parsed, names, values, collision);
            if (collision[0]) {
                edits = new EscapedSpellings.Edits(document);
                edits.add(0, document.length(), rawLineSeparators(WireCore.dump(clean)));
            }
        }
        return edits;
    }
    private static Object renamed(Object node, Map<String, String> names, Map<String, String> values, boolean[] collision) {
        if (node instanceof Map<?, ?> map) {
            Map<String, Object> result = new LinkedHashMap<>();
            for (var entry : map.entrySet()) {
                String name = (String)entry.getKey(), clean = names.getOrDefault(name, name);
                if (result.containsKey(clean)) { collision[0] = true; result.put(clean, CredentialPairs.REDACTED); }
                else result.put(clean, renamed(entry.getValue(), names, values, collision));
            }
            return result;
        }
        if (node instanceof List<?> list) {
            List<Object> result = new ArrayList<>(list.size());
            for (Object item : list) result.add(renamed(item, names, values, collision));
            return result;
        }
        return node instanceof String s ? values.getOrDefault(s, s) : node;
    }
    /** A map key goes through the export rules of a string value at a framed site that need no context: a whole data URI or media
     *  value, then the URL catalog and data URIs, known secrets, value shapes and the pair rule. A final key is then swept,
     *  before the collision check. */
    private String mapKey(String name) {
        String media = CATALOG.mediaString(name, "", false, false, Map.of(), true);
        if (media != null) return media;
        if (emit && name.indexOf('\\') >= 0) secrets.requireScanBudget(name.length());
        if (CATALOG.wholeUrl(name)) return exportText(name, wholeUrl(name), true, false);
        return exportText(name, credentialText(CATALOG.text(name, true), true), true, false);
    }
    /**
     * A whole URL value at a framed site: the catalog pass records by position each span it replaced; known secrets and value shapes
     * move those spans (a span one of them overlaps is gone), and the pair rule then runs over the URL text, skipping only the
     * placeholder spans still recorded. The skip never looks at placeholder text, and an omission span shields nothing.
     */
    private String wholeUrl(String text) {
        PrivacyCatalog.Framed framed = CATALOG.framedUrl(text);
        if (!secrets.scrub(framed)) return "<redacted>";
        CATALOG.replaceValueShapes(framed);
        String value = framed.text.toString();
        if (!CredentialPairs.active()) return value;
        int count = 0;
        for (int[] span : framed.spans) if (span[2] == 0) count++;
        int[] starts = new int[count], ends = new int[count];
        int k = 0;
        for (int[] span : framed.spans) if (span[2] == 0) { starts[k] = span[0]; ends[k++] = span[1]; }
        return CredentialPairs.redactCredentialPairs(value, starts, ends);
    }
    /** The re-written JSON of a structured string spells U+2028 and U+2029 as the characters themselves, as the shared reference writes
     *  them (the JSON writer escapes them); an escape that a backslash itself escapes is text and is kept. */
    static String rawLineSeparators(String json) {
        if (json.indexOf("\\u202") < 0) return json;
        StringBuilder out = new StringBuilder(json.length());
        for (int i = 0; i < json.length(); i++) {
            char c = json.charAt(i);
            if (c == '\\' && i + 1 < json.length()) {
                if (json.startsWith("u2028", i + 1) || json.startsWith("u2029", i + 1)) { out.append(json.charAt(i + 5) == '8' ? '\u2028' : '\u2029'); i += 5; continue; }
                out.append(c).append(json.charAt(++i));
                continue;
            }
            out.append(c);
        }
        return out.toString();
    }
    /** Registered secrets first (longest first), then the catalog's credential value shapes, then the credential pair rule. */
    private String credentialText(String text, boolean pairs) { return pairs ? CredentialPairs.scrub(secrets, text) : CATALOG.scrubValueShapes(secrets.scrub(text)); }
    private static boolean imageKey(String key) {
        String name = PrivacyCatalog.normalize(key);
        return name.contains("image") || IMAGE_FILES.contains(name)
            || name.endsWith("filedata") || name.endsWith("fileuri") || name.endsWith("fileurl");
    }
    private static boolean imageDiscriminator(String key, Object value) {
        if (value instanceof List<?> list && trustedContainer(value)) {
            if (list.size() > CATALOG.maxNodes) throw new IllegalStateException("Privacy structure budget");
            for (Object item : list) if (item instanceof String && imageDiscriminator(key, item)) return true;
            return false;
        }
        if (!(value instanceof String text)) return false;
        String name = PrivacyCatalog.normalize(key);
        if (name.equals("type")) {
            String type = PrivacyCatalog.normalize(text);
            return type.contains("image") || IMAGE_FILES.contains(type) || type.equals("inputfile");
        }
        return (name.equals("mimetype") || name.equals("mediatype") || name.equals("contenttype")) && text.regionMatches(true, 0, "image/", 0, 6);
    }
    private boolean imageObject(Map<String, Object> map) {
        for (var entry : map.entrySet()) if (imageDiscriminator(entry.getKey(), entry.getValue())) return true;
        return false;
    }
    /** S1 fallback for malformed/truncated diagnostic JSON. Every quoted token is visited once. */
    private String fields(String text) {
        StringBuilder result = null; int copied = 0;
        for (int i = 0; i < text.length();) {
            if (text.charAt(i) != '"') { i++; continue; }
            int start = i, end = quotedEnd(text, i); i = end;
            if (end == text.length() && text.charAt(end - 1) != '"') break;
            int colon = i; while (colon < text.length() && Character.isWhitespace(text.charAt(colon))) colon++;
            if (colon == text.length() || text.charAt(colon) != ':') { i = colon; continue; }
            Object decoded = WireCore.parse(text.substring(start, end)); String name = decoded instanceof String s ? s : "";
            // A credential name spelled as it is read is left to the pair rule, which replaces its value to the end the shared spec
            // gives it (a string to its closing quote, a JSON scalar, else the true end of the value); a name written with JSON
            // escapes is not read by the pair rule, and its value is replaced here.
            boolean credential = credentialKey(name) && !(end - start >= 2 && text.substring(start + 1, end - 1).equals(name));
            int value = colon + 1; while (value < text.length() && Character.isWhitespace(text.charAt(value))) value++;
            if (value == text.length()) break;
            i = value; char first = text.charAt(value); int last = value;
            if (first == '{' || first == '[') {
                if (credential || hideImages && imageKey(name) || CATALOG.context(name, false, false, Map.of()).payload()) return "<redacted>";
                continue;
            }
            if (first == '"') last = quotedEnd(text, value);
            else while (last < text.length() && ",}]\r\n".indexOf(text.charAt(last)) < 0) last++;
            String replacement = null; Object content = WireCore.parse(text.substring(value, last));
            if (credential || hideImages && imageKey(name)) replacement = "<redacted>";
            else if (credentialKey(name)) { i = last; continue; }
            else if (hideImages && imageDiscriminator(name, content)) return "<redacted>";
            else if (content instanceof String s) replacement = CATALOG.mediaString(s, name, false, false, Map.of(), true);
            else if (CATALOG.context(name, false, false, Map.of()).payload()) replacement = "<redacted>";
            if (replacement != null) {
                if (result == null) result = new StringBuilder();
                result.append(text, copied, value).append(WireCore.dump(replacement)); copied = last;
            }
            i = last;
        }
        return result == null ? text : result.append(text, copied, text.length()).toString();
    }
    private static int quotedEnd(String text, int start) {
        for (int i = start + 1; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '\\') { if (i + 1 < text.length()) i++; }
            else if (c == '"') return i + 1;
        }
        return text.length();
    }
    private String embedded(String text, int depth) {
        StringBuilder result = new StringBuilder(); int[] copied = {0};
        if (!fragments(text, (start, end, fragment, json) -> {
            Object scrubbed;
            inner++;
            try { scrubbed = clean(json, "", depth + 1, Scope.EMPTY, false, false, true); }
            finally { inner--; }
            String sanitized = WireCore.dump(scrubbed);
            if (!WireCore.dump(json).equals(sanitized)) { result.append(text, copied[0], start).append(sanitized); copied[0] = end; }
        })) return "<redacted>";
        return result.append(text, copied[0], text.length()).toString();
    }
    private interface Fragment { void accept(int start, int end, String source, Object parsed); }
    private static boolean fragments(String text, Fragment visitor) {
        int start = -1, nesting = 0;
        boolean quoted = false, escape = false;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (start < 0) { if (c != '{' && c != '[') continue; start = i; nesting = 1; quoted = false; escape = false; continue; }
            if (quoted) { if (escape) escape = false; else if (c == '\\') escape = true; else if (c == '"') quoted = false; }
            else if (c == '"') quoted = true;
            else if ((c == '{' || c == '[') && ++nesting > CATALOG.maxDepth) return false;
            else if ((c == '}' || c == ']') && --nesting == 0) {
                String fragment = text.substring(start, i + 1); Object json = WireCore.parse(fragment);
                if (json instanceof Map || json instanceof List) visitor.accept(start, i + 1, fragment, json);
                start = -1;
            }
        }
        return true;
    }
    private static boolean boundedJson(String text) {
        int depth = 0; boolean quoted = false, escape = false;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (quoted) { if (escape) escape = false; else if (c == '\\') escape = true; else if (c == '"') quoted = false; }
            else if (c == '"') quoted = true;
            else if ((c == '{' || c == '[') && ++depth > CATALOG.maxDepth) return false;
            else if (c == '}' || c == ']') depth--;
        }
        return true;
    }
}
