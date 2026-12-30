package ai.traceai.auto;

import static ai.traceai.auto.CredentialName.alnum;
import static ai.traceai.auto.CredentialName.digit;
import static ai.traceai.auto.CredentialName.letter;
import static ai.traceai.auto.CredentialName.lower;
import static ai.traceai.auto.CredentialShape.space;
import static ai.traceai.auto.CredentialValue.pattern;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/** The credentials of an address: its query values and its user information. */
final class CredentialUrl {
    private CredentialUrl() {}

    static final String MARK = CredentialPairs.REDACTED;

    private static boolean http(String text, int i) { return text.regionMatches(true, i, "http://", 0, 7) || text.regionMatches(true, i, "https://", 0, 8); }
    private static int end(String text, int i, String stops) {
        while (i < text.length()) {
            int marker = text.charAt(i) == '<' ? PrivacyCatalog.markerEnd(text, i) : i;
            if (marker > i) i = marker;
            else if (space(text.charAt(i)) || stops.indexOf(text.charAt(i)) >= 0) break;
            else i++;
        }
        return i;
    }
    /** The end of the web address, path or query that starts at {@code i}, or -1. */
    private static int webEnd(String text, int i) {
        char c = text.charAt(i);
        int prefix = (c == 'h' || c == 'H') && http(text, i) ? text.indexOf("://", i) + 3 : (c == '/' || c == '?') && (i == 0 || space(text.charAt(i - 1))) ? i + 1 : -1;
        if (prefix < 0) return -1;
        int end = end(text, prefix, "\"<>\\");
        return end > prefix ? end : -1;
    }
    /** Every web address, and every path or query after a blank: {start, end}, sorted. */
    static List<int[]> web(String text) {
        List<int[]> out = new ArrayList<>();
        for (int i = 0; i < text.length(); i++) {
            int end = webEnd(text, i);
            if (end > 0) { out.add(new int[] {i, end}); i = end - 1; }
        }
        return out;
    }
    /** Every address of any scheme, and every host.tld/path: {start, end}, sorted. */
    static List<int[]> any(String text) {
        List<int[]> out = new ArrayList<>();
        int last = 0;
        for (int slash = text.indexOf('/'); slash >= 0; slash = text.indexOf('/', Math.max(slash + 1, last))) {
            boolean scheme = slash > last && text.charAt(slash - 1) == ':' && text.startsWith("//", slash);
            int start = scheme ? schemeStart(text, slash - 1, last) : hostStart(text, slash, last), body = scheme ? slash + 2 : slash + 1;
            if (start < 0) continue;
            int end = scheme ? end(text, body, "\"<>\\'`") : body;
            if (!scheme) while (end < text.length() && !space(text.charAt(end)) && "\"<>\\'`".indexOf(text.charAt(end)) < 0) end++;
            if (end > body) { out.add(new int[] {start, end}); last = end; }
        }
        return out;
    }
    private static boolean schemeCharacter(char c) { return alnum(c) || c == '+' || c == '.' || c == '-'; }
    private static int schemeStart(String text, int colon, int floor) {
        int start = colon;
        while (start > floor && schemeCharacter(text.charAt(start - 1))) start--;
        while (start < colon && !letter(text.charAt(start))) start++;
        return start < colon ? start : -1;
    }
    /** The start of {@code host.tld} or {@code host.tld:port} that ends at {@code end}, or -1. */
    private static int hostStart(String text, int end, int floor) {
        int port = end;
        while (port > floor && digit(text.charAt(port - 1)) && end - port < 5) port--;
        if (port < end && port > floor && text.charAt(port - 1) == ':') end = port - 1;
        int start = end;
        while (start > floor && (alnum(text.charAt(start - 1)) || text.charAt(start - 1) == '.' || text.charAt(start - 1) == '-')) start--;
        if (start == end || start > 0 && (schemeCharacter(text.charAt(start - 1)) || "/_@".indexOf(text.charAt(start - 1)) >= 0)) return -1;
        int dot = lastIndexOf(text, '.', start, end);
        if (dot <= start || end - dot < 3 || end - dot > 13 || text.charAt(start) == '.') return -1;
        for (int i = dot + 1; i < end; i++) if (!letter(text.charAt(i))) return -1;
        for (int i = start + 1; i <= dot; i++) if (text.charAt(i) == '.' && text.charAt(i - 1) == '.') return -1;
        return start;
    }

    /** The query values of one address. Under a name of the published rule every value goes; under a new name the value decides. */
    static void query(String text, int start, int end, CredentialName.Cache names, EscapedSpellings.Writer out) {
        int hash = indexOf(text, '#', start, end), stop = hash >= 0 ? hash : end, question = indexOf(text, '?', start, stop);
        if (question < 0) return;
        boolean user = false;
        List<Object[]> fresh = new ArrayList<>();
        for (int at = question + 1; at <= stop;) {
            int next = indexOf(text, '&', at, stop);
            if (next < 0) next = stop;
            int equal = indexOf(text, '=', at, next), value = equal + 1;
            if (equal >= 0 && !(next - value == MARK.length() && text.startsWith(MARK, value))) {
                String name = PrivacyCatalog.decode(text.substring(at, equal), true);
                user |= value < next && CredentialName.USER_NAMES.contains(PrivacyCatalog.normalize(name));
                if (PrivacyCatalog.INSTANCE.signed(name) || names.published(name)) out.put(value, next, MARK);
                else if (value < next && names.unpublished(name)) fresh.add(new Object[] {value, next, names.of(name)});
            }
            at = next + 1;
        }
        for (Object[] pair : fresh) {
            int value = (int)pair[0], next = (int)pair[1];
            CredentialName name = (CredentialName)pair[2];
            if (user && name.last.equals("pass")) name = name.withUser();
            if (CredentialValue.hidden(PrivacyCatalog.decode(text.substring(value, next), true), name)) out.put(value, next, MARK);
        }
    }

    private static final Pattern PORT = pattern("[0-9]{1,5}|\\$\\{?[A-Za-z_][A-Za-z0-9_]*\\}?|\\{[A-Za-z_][A-Za-z0-9_]*\\}|PORT|<[a-z_]+>"), VERSION = pattern("sha256:|v[0-9]|[0-9]+[.][0-9]+[.][0-9]+(?![.0-9])"),
        PLACEHOLDER = pattern("\\$\\{?[A-Za-z_]+\\}?|\\{[A-Za-z_]+\\}|<[a-z_]+>");
    private static final Set<String> PASSWORD_LIKE = CredentialValue.union(CredentialValue.NOUNS, CredentialValue.PASSWORD_WORDS),
        USER_LIKE = CredentialValue.union(CredentialValue.NOUNS, Set.of("username", "name", "benutzer", "usuario"));

    /** {@code user:password} in front of the host, for every scheme. */
    static void users(String text, EscapedSpellings.Writer out) {
        int last = 0, word = -1, wordAt = -1; // the end of the word after the authority, and the last @ in it
        for (int colons = text.indexOf("://"); colons >= 0; colons = text.indexOf("://", last)) {
            int scheme = schemeStart(text, colons, last), start = colons + 3, stop = start;
            last = start;
            if (scheme < 0) continue;
            boolean http = text.regionMatches(true, colons - 4, "http", 0, 4) && colons - 4 >= scheme || text.regionMatches(true, colons - 5, "https", 0, 5) && colons - 5 >= scheme;
            while (stop < text.length()) {
                if (text.startsWith(MARK, stop)) stop += MARK.length();
                else if (space(text.charAt(stop)) || "/?#\"<>\\".indexOf(text.charAt(stop)) >= 0) break;
                else stop++;
            }
            int at = lastIndexOf(text, '@', start, stop);
            if (at < 0) {
                int colon = indexOf(text, ':', start, stop);
                if (colon < 0 || text.charAt(start) == '[' || stop >= text.length() || "/?#".indexOf(text.charAt(stop)) < 0 || PORT.matcher(text).region(colon + 1, stop).matches()) continue;
                if (word < stop) {
                    word = stop;
                    while (word < text.length() && !space(text.charAt(word)) && "\"'<>\\`".indexOf(text.charAt(word)) < 0) word++;
                    wordAt = lastIndexOf(text, '@', stop, word);
                }
                if (wordAt < stop) continue;
                at = wordAt;
            }
            if (userHidden(text, scheme, start, at, http)) out.put(start, at, MARK);
        }
    }
    private static boolean userHidden(String text, int scheme, int start, int at, boolean http) {
        int colon = indexOf(text, ':', start, at);
        String info = text.substring(start, at);
        if (info.isEmpty() || info.equals(MARK) || info.endsWith(":" + MARK)) return false;
        if (colon < 0) return CredentialValue.token(info) || CredentialValue.UUID.matcher(info).matches();
        String user = text.substring(start, colon), password = text.substring(colon + 1, at);
        if (http) return !PLACEHOLDER.matcher(password.isEmpty() ? "-" : password).matches() || webEnd(text, scheme) > 0;
        if (password.isEmpty()) return (CredentialValue.token(user) || CredentialValue.UUID.matcher(user).matches()) && !version(text, at);
        String low = lower(password);
        return !version(text, at) && !CredentialValue.placeholder(password, CredentialValue.FIXED)
            && !(CredentialValue.NOUNS.contains(low) && CredentialValue.placeholder(user, Set.of())) && !(PASSWORD_LIKE.contains(low) && USER_LIKE.contains(lower(user)));
    }
    /** {@code docker://alpine:3.20@sha256:...} */
    private static boolean version(String text, int at) { return VERSION.matcher(text).region(at + 1, Math.min(text.length(), at + 24)).lookingAt(); }
    private static int indexOf(String text, char c, int from, int to) {
        for (int i = from; i < to; i++) if (text.charAt(i) == c) return i;
        return -1;
    }
    private static int lastIndexOf(String text, char c, int from, int to) {
        for (int i = to - 1; i >= from; i--) if (text.charAt(i) == c) return i;
        return -1;
    }
}
