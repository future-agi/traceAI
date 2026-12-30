package ai.traceai.auto;

import static ai.traceai.auto.CredentialValue.anyCase;
import static ai.traceai.auto.CredentialValue.pattern;

import ai.traceai.auto.CredentialName.Kind;
import ai.traceai.auto.EscapedSpellings.Edit;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * The credential rule that all agents share: which values are hidden in a text and in a JSON document. The examples every agent is
 * tested with are in {@code spec/auto-instrumentation/credential-rule-fixtures.jsonl}, the word lists in {@code credential-rule.json}.
 *
 * <p>A hidden value is an edit of the original text; nothing else changes. What the published agent replaces beyond this rule (a JSON
 * member under any name of the catalog inside a text, a text that begins like JSON and is none) stays a step of {@link WirePrivacy}.
 */
final class CredentialRule {
    private CredentialRule() {}

    private static final String MARK = CredentialPairs.REDACTED;

    /** Every credential of a text, as sorted edits that do not overlap. */
    static List<Edit> edits(String text) {
        int start = 0;
        while (start < text.length() && CredentialShape.space(text.charAt(start))) start++;
        if (start < text.length() && "{[\"".indexOf(text.charAt(start)) >= 0) {
            List<Edit> json = new Json(text, start, true).read();
            if (json != null) return json;
        }
        List<Edit> out = new ArrayList<>();
        CredentialText.each(text, (from, to, write) -> out.add(new Edit(from, to, write)));
        return merge(out);
    }
    /** The members of a JSON document that are hidden as a whole. The strings are not read, and a text that is no JSON has none. */
    static List<Edit> members(String text) {
        List<Edit> json = new Json(text, 0, false).read();
        return json == null ? List.of() : json;
    }
    /** The credential shapes of a text, whatever stands in front of them. */
    static List<Edit> shapes(String text) {
        List<Edit> out = new ArrayList<>();
        CredentialShape.each(text, (from, to, write) -> out.add(new Edit(from, to, write)));
        return merge(out);
    }

    /** By start; of two edits with one start the longer comes first, then the one with the longer replacement. */
    private static final Comparator<Edit> ORDER = (a, b) -> a.start() != b.start() ? Integer.compare(a.start(), b.start())
        : a.end() != b.end() ? Integer.compare(b.end(), a.end()) : Integer.compare(b.write().length(), a.write().length());
    /** Overlapping edits become one over both, with the replacement of the first. */
    static List<Edit> merge(List<Edit> edits) {
        if (edits.size() < 2) return edits;
        edits.sort(ORDER);
        List<Edit> out = new ArrayList<>(edits.size());
        for (Edit edit : edits) {
            Edit last = out.isEmpty() ? null : out.get(out.size() - 1);
            if (last == null || edit.start() >= last.end()) out.add(edit);
            else if (edit.end() > last.end()) out.set(out.size() - 1, new Edit(last.start(), edit.end(), last.write()));
        }
        return out;
    }

    /** Whether a string or number is hidden because of a name that the published catalog does not know (pass, pin, pwd). Such a name says
     *  little, so the value decides; {@code user} tells whether a user name stands next to it. */
    static boolean hides(String name, Object value, boolean user) {
        if (name.isEmpty() || !(value instanceof String || value instanceof Number) || !CredentialName.unpublished(name)) return false;
        return value instanceof String text ? hidesText(name, text, user) : hidesNumber(name, value.toString(), user);
    }
    private static CredentialName name(String name, boolean user) {
        CredentialName k = CredentialName.of(name);
        return user && k.strongerWithUser() ? k.withUser() : k;
    }
    private static boolean hidesText(String name, String text, boolean user) {
        CredentialName k = name(name, user);
        return !text.isEmpty() && !k.is(Kind.NONE) && CredentialValue.hidden(text, k);
    }
    private static boolean hidesNumber(String name, String number, boolean user) {
        if (!CredentialName.digits(number)) return false;
        CredentialName k = name(name, user);
        return k.is(Kind.PIN) ? CredentialValue.pin(number, k) : k.is(Kind.CLEAR) && !k.plural && number.length() >= (k.last.equals("pass") ? 6 : 4);
    }
    private static final Set<String> USERS = Set.of("user", "username", "login", "email", "uid", "usr", "userid");
    /** Whether an object names its user: {@code {"user": "bob", "pass": "word"}}. */
    static boolean namesUser(Map<?, ?> object) {
        for (var entry : object.entrySet())
            if (entry.getKey() instanceof String name && entry.getValue() instanceof String value && !value.isEmpty() && value.indexOf(' ') < 0 && USERS.contains(PrivacyCatalog.normalize(name))) return true;
        return false;
    }

    private static final class NoJson extends RuntimeException {
        NoJson() { super(null, null, false, false); }
    }

    /** A strict JSON reader that keeps the place of every value. */
    private static final class Json {
        private static final int DEPTH = 32, USER_REACH = 400;
        private static final Set<String> WORDS = Set.of("true", "false", "null", "NaN", "Infinity", "-Infinity");
        private static final Pattern NUMBER = pattern("-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"),
            USER = anyCase("\"(?:user|user_?name|login|e-?mail|uid|usr|user_?id)\"[ \\t\\r\\n]*:[ \\t\\r\\n]*\"[^\" ]+\"");
        private final String text;
        private final int first;
        /** Whether the strings are read too. */
        private final boolean strings;
        private final CredentialName.Cache names = new CredentialName.Cache();
        private final List<Edit> out = new ArrayList<>();
        /** The object whose first characters were last looked through for a user. */
        private int userOf = -1;
        private boolean user;
        private int escapeFrom = -1, escapeAt = -1;

        Json(String text, int first, boolean strings) { this.text = text; this.first = first; this.strings = strings; }

        /** The edits of the document, or null when the text is no JSON. */
        List<Edit> read() {
            try { if (blanks(value(first, "", 0, -1)) != text.length()) return null; }
            catch (NoJson none) { return null; }
            CredentialForms.json(text, names, this::put);
            return merge(out);
        }
        private void put(int start, int end, String write) { out.add(new Edit(start, end, write)); }
        private int blanks(int i) {
            while (i < text.length() && " \t\r\n".indexOf(text.charAt(i)) >= 0) i++;
            return i;
        }
        private char at(int i) { return i < text.length() ? text.charAt(i) : 0; }
        private int nextEscape(int i) {
            if (escapeFrom < 0 || i < escapeFrom || i > escapeAt) {
                int found = text.indexOf('\\', i);
                escapeFrom = i;
                escapeAt = found < 0 ? text.length() : found;
            }
            return escapeAt;
        }

        /** Reads the value at {@code i} and gives its end. {@code object}: where the object around it begins, for its user. */
        private int value(int i, String path, int depth, int object) {
            i = blanks(i);
            if (depth > DEPTH || i >= text.length()) throw new NoJson();
            boolean hidden = !path.isEmpty() && names.published(path);
            char c = text.charAt(i);
            if (c == '"') {
                int end = stringEnd(i);
                if (end - i == 2) { if (hidden) put(i, end, '"' + MARK + '"'); }
                else if (hidden || !path.isEmpty() && names.unpublished(path) && hidesText(path, new Decoded(i, end).text, user(object))) put(i + 1, end - 1, MARK);
                else if (strings) { Decoded value = new Decoded(i, end); value.put(edits(value.text)); }
                return end;
            }
            if (c == '{' || c == '[') {
                int before = out.size(), end = container(i, path, depth, object);
                if (hidden) { out.subList(before, out.size()).clear(); put(i, end, '"' + MARK + '"'); }
                return end;
            }
            int end = i;
            while (end < text.length() && ",]} \t\r\n".indexOf(text.charAt(end)) < 0) end++;
            String word = text.substring(i, end);
            if (!NUMBER.matcher(word).matches() && !WORDS.contains(word)) throw new NoJson();
            if (hidden || !path.isEmpty() && names.unpublished(path) && hidesNumber(path, word, user(object))) put(i, end, '"' + MARK + '"');
            return end;
        }
        private int container(int i, String path, int depth, int object) {
            boolean members = text.charAt(i) == '{';
            char close = members ? '}' : ']';
            i = blanks(i + 1);
            int from = members ? i : object;
            if (at(i) == close) return i + 1;
            while (true) {
                String name = path;
                if (members) {
                    if (at(i) != '"') throw new NoJson();
                    int end = stringEnd(i);
                    Decoded member = new Decoded(i, end);
                    if (strings) member.put(shapes(member.text));
                    i = blanks(end);
                    if (at(i) != ':') throw new NoJson();
                    i++;
                    name = path.isEmpty() ? member.text : path + "." + member.text;
                }
                i = blanks(value(i, name, depth + 1, from));
                if (at(i) == close) return i + 1;
                if (at(i) != ',') throw new NoJson();
                i = blanks(i + 1);
            }
        }
        private int stringEnd(int i) {
            for (i++; i < text.length(); i++) {
                char c = text.charAt(i);
                if (c == '"') return i + 1;
                if (c < ' ') break;
                if (c != '\\') continue;
                char next = at(++i);
                if (next == 'u') { if (CredentialPairs.hex4(text, i + 1) < 0) break; i += 4; }
                else if (next == 0 || "\"\\/bfnrt".indexOf(next) < 0) break;
            }
            throw new NoJson();
        }
        private boolean user(int object) {
            if (object < 0) return false;
            if (object != userOf) { userOf = object; user = USER.matcher(text).region(object, Math.min(text.length(), object + USER_REACH)).find(); }
            return user;
        }

        /** A string of the document without its escapes, and the place of each of its characters. */
        private final class Decoded {
            final String text;
            private final int start;
            private final int[] at; // null: the string has no escapes
            Decoded(int start, int end) {
                String source = Json.this.text;
                this.start = start + 1;
                if (nextEscape(start) >= end) { text = source.substring(start + 1, end - 1); at = null; return; }
                StringBuilder chars = new StringBuilder(end - start);
                at = new int[end - start];
                for (int i = start + 1; i < end - 1;) {
                    at[chars.length()] = i;
                    char c = source.charAt(i++);
                    if (c == '\\') {
                        c = source.charAt(i++);
                        if (c == 'u') { c = (char)CredentialPairs.hex4(source, i); i += 4; }
                        else c = switch (c) { case 'b' -> '\b'; case 'f' -> '\f'; case 'n' -> '\n'; case 'r' -> '\r'; case 't' -> '\t'; default -> c; };
                    }
                    chars.append(c);
                }
                at[chars.length()] = end - 1;
                text = chars.toString();
            }
            private int place(int i) { return at == null ? start + i : at[i]; }
            void put(List<Edit> edits) {
                for (Edit edit : edits) {
                    String write = WireCore.dump(edit.write());
                    Json.this.put(place(edit.start()), place(edit.end()), write.substring(1, write.length() - 1));
                }
            }
        }
    }
}
