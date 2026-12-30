package ai.traceai.auto;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * What the name in front of a value says about it. The word lists are the shared ones (credential-rule.json); all letters are ASCII, so
 * every agent reads a name the same way.
 */
final class CredentialName {
    /** CLEAR (password, api_key), SECRET (token, secret, X_KEY), AMBIGUOUS (key, session, pass), PIN, AUTHORIZATION, COOKIE, or NONE. */
    enum Kind { NONE, CLEAR, SECRET, AMBIGUOUS, PIN, AUTHORIZATION, COOKIE }

    static final CredentialName NOTHING = new CredentialName(Kind.NONE, "", false, false, false, "");
    static final CredentialName PASSWORD = new CredentialName(Kind.CLEAR, "password", false, false, false, "");

    final Kind kind;
    /** The word that decides: "password", "key", "pass". */
    final String last;
    final boolean plural, upper;
    /** Whether a word before the last one says whose it is: db_pass, card_pin. For AMBIGUOUS: a key with a kind, such as cache_key. */
    final boolean owner;
    final String name;

    CredentialName(Kind kind, String last, boolean plural, boolean upper, boolean owner, String name) {
        this.kind = kind; this.last = last; this.plural = plural; this.upper = upper; this.owner = owner; this.name = name;
    }
    boolean is(Kind other) { return kind == other; }
    boolean clearOrSecret() { return kind == Kind.CLEAR || kind == Kind.SECRET; }
    /** A pass becomes a password, and a PIN gets an owner, when a user stands next to it. */
    boolean strongerWithUser() { return kind == Kind.PIN || kind == Kind.AMBIGUOUS && last.equals("pass"); }
    CredentialName withUser() { return new CredentialName(kind == Kind.PIN ? Kind.PIN : Kind.CLEAR, last, false, upper, true, name); }

    /** The names of one text: most of them stand in it many times. */
    static final class Cache {
        private final Map<String, CredentialName> names = new HashMap<>();
        private final Map<String, Boolean> published = new HashMap<>(), unpublished = new HashMap<>();
        CredentialName of(String name) { return names.computeIfAbsent(name, CredentialName::of); }
        boolean published(String name) { return published.computeIfAbsent(name, CredentialName::published); }
        boolean unpublished(String name) { return unpublished.computeIfAbsent(name, CredentialName::unpublished); }
    }

    private static final Map<String, Object> LISTS = lists();
    static final Set<String> NOT_KEY = words("not_key"), NOT_TOKEN = words("not_token"), PIN_OWNER = words("pin_owner"), USER_NAMES = words("user_names");
    /** Two words that count as one clear name: "API key", "client secret". */
    static final Set<String> TWO_WORDS;
    private static final Set<String> NEW_WORDS = words("new_words"), GLUED_PASS = words("glued_pass"), CLEAR = words("clear_set"), GLUED = words("glued"),
        VARIANT = words("variant"), VERBS = words("verbs"), LABELS = words("labels"), PASS_OWNER = words("pass_owner"), STORES = words("stores"),
        AUTHORIZATION = words("auth_names"), COOKIES = words("cookie_names"), SECRET_WORDS = Set.of("token", "secret", "auth"),
        SESSION_IDS = Set.of("credential", "sid", "jsessionid", "phpsessid");
    static {
        Set<String> two = new HashSet<>(CLEAR);
        two.removeAll(Set.of("pwd", "password", "passwd", "passphrase", "passcode"));
        TWO_WORDS = Set.copyOf(two);
    }

    private static Map<String, Object> lists() {
        try (var in = CredentialName.class.getResourceAsStream("credential-rule.json")) {
            return WireCore.map(WireCore.parse(new String(Objects.requireNonNull(in).readAllBytes(), StandardCharsets.UTF_8)));
        } catch (Exception error) { throw new IllegalStateException("Cannot load the credential word lists", error); }
    }
    static Set<String> words(String list) {
        Set<String> words = new HashSet<>();
        for (Object word : WireCore.list(Objects.requireNonNull(LISTS.get(list), list))) words.add((String)word);
        return Set.copyOf(words);
    }

    static boolean lower(char c) { return c >= 'a' && c <= 'z'; }
    static boolean upper(char c) { return c >= 'A' && c <= 'Z'; }
    static boolean digit(char c) { return c >= '0' && c <= '9'; }
    static boolean letter(char c) { return lower(c) || upper(c); }
    static boolean alnum(char c) { return letter(c) || digit(c); }
    static boolean word(char c) { return alnum(c) || c == '_'; }
    static String lower(String text) {
        for (int i = 0; i < text.length(); i++) if (upper(text.charAt(i))) {
            char[] chars = text.toCharArray();
            for (int k = i; k < chars.length; k++) if (upper(chars[k])) chars[k] += 32;
            return new String(chars);
        }
        return text;
    }
    static boolean digits(String text) {
        for (int i = 0; i < text.length(); i++) if (!digit(text.charAt(i))) return false;
        return !text.isEmpty();
    }
    private static boolean has(String text, java.util.function.IntPredicate test) { return text.chars().anyMatch(test); }

    /** The words of one part of a name: a new one begins after every sign and at a capital after a small letter. */
    static List<String> segments(String name) {
        List<String> out = new ArrayList<>();
        int start = -1;
        for (int i = 0; i <= name.length(); i++) {
            char c = i < name.length() ? name.charAt(i) : '-';
            boolean border = !alnum(c) || upper(c) && i > 0 && lower(name.charAt(i - 1));
            if (border && start >= 0) { out.add(lower(name.substring(start, i))); start = -1; }
            if (alnum(c) && start < 0) start = i;
        }
        return out;
    }
    /** The parts of a path between dots and brackets, without the indexes. */
    static List<String> components(String path) {
        List<String> out = new ArrayList<>();
        int start = 0;
        for (int i = 0; i <= path.length(); i++) if (i == path.length() || path.charAt(i) == '.' || path.charAt(i) == '[' || path.charAt(i) == ']') {
            if (i > start) { String part = path.substring(start, i); if (!digits(part)) out.add(part); }
            start = i + 1;
        }
        return out;
    }
    /** The name rule of the published catalog: the value under such a name is replaced in JSON, attributes and URL queries, whatever it is. */
    static boolean published(String name) { return PrivacyCatalog.INSTANCE.credentialName(components(name), name); }
    /** The short words pwd, pass, passphrase, passcode and pin, which the published rule does not know. */
    static boolean unpublished(String name) {
        for (String part : components(name)) {
            if (PrivacyCatalog.INSTANCE.excluded(PrivacyCatalog.normalize(part))) continue;
            for (String s : segments(part)) if (NEW_WORDS.contains(s) || GLUED_PASS.contains(s) || NEW_WORDS.contains(s.substring(0, s.length() - 1))) return true;
        }
        return false;
    }

    /** The last part of the name decides; an ending such as _PROD is dropped. */
    static CredentialName of(String name) {
        int dashes = 0;
        while (dashes < name.length() && name.charAt(dashes) == '-') dashes++;
        name = name.substring(dashes);
        if (name.startsWith("D") && name.indexOf('.') >= 0) name = name.substring(1);
        name = CredentialValue.strip(name, ".[]-_");
        if (name.length() < 2 || !(published(name) || unpublished(name))) return NOTHING;
        String folded = PrivacyCatalog.normalize(name);
        if (AUTHORIZATION.contains(folded)) return new CredentialName(Kind.AUTHORIZATION, "", false, false, false, name);
        if (COOKIES.contains(folded)) return new CredentialName(Kind.COOKIE, "", false, false, false, name);
        List<String> parts = components(name);
        String part = parts.isEmpty() ? name : parts.get(parts.size() - 1);
        List<String> seg = segments(part);
        if (parts.size() > 1 && !seg.isEmpty() && VARIANT.containsAll(seg)) { // pwd.old
            List<String> both = segments(parts.get(parts.size() - 2));
            both.addAll(seg);
            seg = both;
        }
        if (seg.isEmpty()) return NOTHING;
        boolean upper = !has(part, c -> lower((char)c)) && has(part, c -> upper((char)c));
        CredentialName ambiguous = new CredentialName(Kind.AMBIGUOUS, seg.get(seg.size() - 1), false, upper, false, name);
        if (VERBS.contains(seg.get(0))) return ambiguous;
        for (String p : parts) for (String s : segments(p)) if (LABELS.contains(s)) return ambiguous;
        while (seg.size() > 1 && ending(seg.get(seg.size() - 1))) seg.remove(seg.size() - 1);
        int purpose = seg.subList(1, seg.size()).indexOf("for");
        if (purpose >= 0) seg = new ArrayList<>(seg.subList(0, purpose + 1));
        String last = seg.get(seg.size() - 1);
        boolean plural = last.length() > 3 && last.endsWith("s") && !last.endsWith("ss");
        if (plural) last = last.substring(0, last.length() - 1);
        int end = last.length();
        while (end > 0 && digit(last.charAt(end - 1))) end--;
        if (end > 0) last = last.substring(0, end);
        seg.set(seg.size() - 1, last);
        String before = seg.size() > 1 ? seg.get(seg.size() - 2) : "", first = seg.get(0);
        // A public key and the pin of a certificate are no secrets.
        if (before.equals("public") && last.equals("key") || last.equals("publickey") || seg.contains("sha") && (first.equals("pin") || first.equals("ping"))) return NOTHING;
        if (clear(seg, last)) return new CredentialName(Kind.CLEAR, last, plural, upper, false, name);
        if (GLUED_PASS.contains(last)) return new CredentialName(Kind.CLEAR, "pass", false, upper, true, name);
        List<String> above = parts.isEmpty() ? parts : parts.subList(0, parts.size() - 1);
        if (last.equals("pass")) {
            boolean owner = !before.isEmpty() && (PASS_OWNER.contains(before) || upper) || above.stream().anyMatch(p -> STORES.contains(PrivacyCatalog.normalize(p)));
            return new CredentialName(owner ? Kind.CLEAR : Kind.AMBIGUOUS, "pass", plural, upper, owner, name);
        }
        if (last.equals("pin")) {
            List<String> parent = above.isEmpty() ? List.of() : segments(above.get(above.size() - 1));
            boolean owner = PIN_OWNER.contains(before) || !parent.isEmpty() && PIN_OWNER.contains(parent.get(parent.size() - 1));
            return new CredentialName(Kind.PIN, "pin", plural, upper, owner, name);
        }
        if (SECRET_WORDS.contains(last) && !plural && !NOT_TOKEN.contains(before) && !NOT_TOKEN.contains(first)) return new CredentialName(Kind.SECRET, last, false, upper, !before.isEmpty(), name);
        boolean header = part.indexOf('-') >= 0;
        if (last.equals("key") && !before.isEmpty() && !NOT_KEY.contains(before) && !plural && (upper || header)) return new CredentialName(Kind.SECRET, last, false, upper, true, name);
        if ((last.equals("session") || last.equals("signature")) && header && !before.isEmpty()) return new CredentialName(Kind.SECRET, last, plural, upper, true, name);
        if (SESSION_IDS.contains(last) && before.isEmpty()) return new CredentialName(Kind.SECRET, last, plural, upper, false, name);
        return new CredentialName(Kind.AMBIGUOUS, last, plural, upper, NOT_KEY.contains(before), name);
    }
    private static boolean ending(String segment) {
        return digits(segment) || VARIANT.contains(segment) || segment.length() > 1 && segment.length() < 4 && segment.charAt(0) == 'v' && digits(segment.substring(1));
    }
    private static boolean clear(List<String> seg, String last) {
        for (int n = 1; n <= 3; n++) if (CLEAR.contains(String.join("", seg.subList(Math.max(0, seg.size() - n), seg.size())))) return true;
        for (String glued : GLUED) if (last.endsWith(glued) && !VERBS.contains(last.substring(0, last.length() - glued.length()))) return true;
        return false;
    }
}
