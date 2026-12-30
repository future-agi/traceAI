package ai.traceai.auto;

import static ai.traceai.auto.CredentialName.alnum;
import static ai.traceai.auto.CredentialName.digit;
import static ai.traceai.auto.CredentialName.letter;
import static ai.traceai.auto.CredentialName.lower;
import static ai.traceai.auto.CredentialName.upper;
import static ai.traceai.auto.CredentialName.word;

import java.util.function.IntPredicate;

/** Values that are credentials wherever they stand: provider keys, JSON web tokens, Bearer and Basic values, private keys. */
final class CredentialShape {
    private CredentialShape() {}

    static final IntPredicate KEY = c -> alnum((char)c) || c == '_' || c == '-', ALNUM = c -> alnum((char)c),
        BASIC = c -> alnum((char)c) || "+/_=-".indexOf(c) >= 0, BEARER = c -> alnum((char)c) || "._~+/=-".indexOf(c) >= 0;
    private static final String BEGIN = "-----BEGIN ", END = "-----END ", PRIVATE = "PRIVATE KEY", DASHES = "-----";

    /** Every blank of Unicode, and the byte order mark. */
    static boolean space(char c) { return CredentialPairs.pySpace(c) || c == '\ufeff'; }

    static void each(String text, EscapedSpellings.Writer out) {
        int key = 0; // the end of the last private key: a header inside it starts nothing new
        int[] read = new int[OPEN_ENDED.length];
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '-') {
                if (i < key || !text.startsWith(BEGIN, i)) continue;
                int end = privateKeyEnd(text, i);
                if (end > i) { out.put(i, end, CredentialPairs.REDACTED); key = end; }
            } else if (c < STARTS.length && STARTS[c] && (i == 0 || !word(text.charAt(i - 1)))) {
                if (alreadyRead(text, i, read)) continue;
                int end = end(text, i);
                if (end > i) out.put(i, end, CredentialPairs.REDACTED);
            }
        }
    }
    /** Whether the text is one credential shape and nothing else. */
    static boolean is(String text) {
        if (text.startsWith(BEGIN)) return privateKeyEnd(text, 0) == text.length();
        return !text.isEmpty() && text.charAt(0) < STARTS.length && STARTS[text.charAt(0)] && end(text, 0) == text.length();
    }
    private static final boolean[] STARTS = new boolean[128];
    static { for (char c : "sAeBbprgxthfc".toCharArray()) STARTS[c] = true; }
    /** Shapes without an upper length whose own prefix can stand inside them. A second start in one run ends where the first did, so each
     *  run is read once and the scan stays linear. */
    private static final String[] OPEN_ENDED = {"sk-", "eyJ", "glpat-", "xox"};
    private static boolean alreadyRead(String text, int i, int[] read) {
        for (int kind = 0; kind < OPEN_ENDED.length; kind++) if (text.startsWith(OPEN_ENDED[kind], i)) {
            if (i < read[kind]) return true;
            read[kind] = run(text, i, KEY);
        }
        return false;
    }

    static int run(String text, int from, IntPredicate test) {
        int i = from;
        while (i < text.length() && test.test(text.charAt(i))) i++;
        return i;
    }
    private static int atLeast(String text, int from, IntPredicate test, int count) {
        int end = run(text, from, test);
        return end - from >= count ? end : -1;
    }

    /** The end of the longest shape that starts at {@code i}, or -1. */
    private static int end(String text, int i) {
        switch (text.charAt(i)) {
            case 's': return text.startsWith("sk-", i) ? Math.max(atLeast(text, i + 3, KEY, 20), paymentKey(text, i)) : paymentKey(text, i);
            case 'A':
                if (text.startsWith("AKIA", i) || text.startsWith("ASIA", i)) {
                    int end = run(text, i + 4, c -> upper((char)c) || digit((char)c));
                    return end == i + 20 && (end == text.length() || !word(text.charAt(end))) ? end : -1;
                }
                return text.startsWith("AIza", i) && run(text, i + 4, KEY) >= i + 39 ? i + 39 : -1;
            case 'e': return text.startsWith("eyJ", i) ? jwt(text, i + 3) : -1;
            case 'B': case 'b': return scheme(text, i);
            case 'p':
                if (text.startsWith("pplx-", i)) return mixedKey(text, i + 5);
                return text.startsWith("pa-", i) && (i == 0 || "/.-".indexOf(text.charAt(i - 1)) < 0) ? modelKey(text, i + 3, 43, KEY) : paymentKey(text, i);
            case 'r': return text.startsWith("r8_", i) ? modelKey(text, i + 3, 37, KEY) : paymentKey(text, i);
            case 'g':
                if (text.startsWith("github_pat_", i)) return atLeast(text, i + 11, c -> word((char)c), 20);
                if (text.startsWith("glpat-", i)) return atLeast(text, i + 6, KEY, 20);
                if (text.startsWith("gsk_", i)) return modelKey(text, i + 4, 52, ALNUM);
                return text.startsWith("gh", i) && i + 3 < text.length() && "pousr".indexOf(text.charAt(i + 2)) >= 0 && text.charAt(i + 3) == '_' ? atLeast(text, i + 4, ALNUM, 36) : -1;
            case 'x':
                if (text.startsWith("xai-", i)) return modelKey(text, i + 4, 80, KEY);
                return text.startsWith("xox", i) && i + 4 < text.length() && "abprs".indexOf(text.charAt(i + 3)) >= 0 && text.charAt(i + 4) == '-' ? atLeast(text, i + 5, c -> alnum((char)c) || c == '-', 10) : -1;
            case 't': return text.startsWith("tgp_v1_", i) ? modelKey(text, i + 7, 43, KEY) : -1;
            case 'h': return text.startsWith("hf_", i) ? huggingFace(text, i + 3) : -1;
            case 'f': return text.startsWith("fw_", i) ? fireworks(text, i + 3) : -1;
            case 'c': return text.startsWith("csk-", i) ? mixedKey(text, i + 4) : -1;
            default: return -1;
        }
    }
    /** {@code sk_live_...}, {@code pk-test-...}, {@code rk_prod_...}. */
    private static int paymentKey(String text, int i) {
        if (i + 8 > text.length() || text.charAt(i + 1) != 'k' || !joint(text.charAt(i + 2)) || !joint(text.charAt(i + 7))) return -1;
        String stage = text.substring(i + 3, i + 7);
        return stage.equals("live") || stage.equals("test") || stage.equals("prod") ? atLeast(text, i + 8, ALNUM, 20) : -1;
    }
    private static boolean joint(char c) { return c == '-' || c == '_'; }
    private static int jwt(String text, int i) {
        for (int part = 0; part < 3; part++) {
            i = atLeast(text, i, KEY, 8);
            if (i < 0 || part == 2) return i;
            if (i == text.length() || text.charAt(i) != '.') return -1;
            i++;
        }
        return -1;
    }
    private static int scheme(String text, int i) {
        int length = text.regionMatches(true, i, "bearer", 0, 6) ? 6 : text.regionMatches(true, i, "basic", 0, 5) ? 5 : 0;
        if (length == 0) return -1;
        int value = run(text, i + length, c -> space((char)c));
        if (value == i + length) return -1;
        int end = atLeast(text, value, BASIC, 8);
        if (length == 6 && run(text, i + length, c -> c == ' ' || c == '\t') == value) {
            int bearer = atLeast(text, value, BEARER, 16);
            if (bearer > end && text.substring(value, bearer).chars().anyMatch(c -> digit((char)c))) return bearer;
        }
        return end;
    }

    /** The key characters that start at {@code from}, when they are {@code length} (or {@code other}) letters and digits with nothing after them. */
    private static String exactly(String text, int from, int length, int other, IntPredicate allowed) {
        int end = from;
        while (end < text.length() && end - from <= length && KEY.test(text.charAt(end))) end++;
        if (end - from != length && end - from != other) return null;
        String key = text.substring(from, end);
        return key.chars().allMatch(allowed) ? key : null;
    }
    private static boolean pair(String key, java.util.function.BiPredicate<Character, Character> test) {
        for (int i = 1; i < key.length(); i++) if (test.test(key.charAt(i - 1), key.charAt(i))) return true;
        return false;
    }
    private static boolean any(String key, IntPredicate test) { return key.chars().anyMatch(test); }
    private static final IntPredicate UPPER = c -> upper((char)c), LOWER = c -> lower((char)c), DIGIT = c -> digit((char)c);
    /** Keys of a fixed length: with a capital, a small letter, and a digit between two letters. */
    private static int modelKey(String text, int from, int length, IntPredicate allowed) {
        String key = exactly(text, from, length, length, allowed);
        if (key == null || !any(key, UPPER) || !any(key, LOWER)) return -1;
        for (int i = 2; i < key.length(); i++) if (letter(key.charAt(i - 2)) && digit(key.charAt(i - 1)) && letter(key.charAt(i))) return from + length;
        return -1;
    }
    private static int huggingFace(String text, int from) {
        String key = exactly(text, from, 34, 34, ALNUM);
        return key != null && any(key, LOWER) && pair(key, (a, b) -> upper(a) && upper(b)) ? from + 34 : -1;
    }
    private static int fireworks(String text, int from) {
        String key = exactly(text, from, 24, 22, ALNUM);
        return key != null && any(key, DIGIT) && any(key, LOWER) && any(key, UPPER) && pair(key, (a, b) -> upper(a) && upper(b) || digit(a) && lower(b)) ? from + key.length() : -1;
    }
    /** {@code csk-} and {@code pplx-}: 48 to 60 letters and digits, with a small letter and a digit. */
    private static int mixedKey(String text, int from) {
        int end = from;
        while (end < text.length() && end - from <= 60 && KEY.test(text.charAt(end))) end++;
        String key = text.substring(from, end);
        return key.length() >= 48 && key.length() <= 60 && key.chars().allMatch(ALNUM) && any(key, LOWER) && any(key, DIGIT) ? end : -1;
    }

    /** The end of the private key whose header starts at {@code i}, or -1. RSA, EC, OPENSSH and unnamed keys run to their END line or the end
     *  of the text; every other kind only when key text follows the header. */
    private static int privateKeyEnd(String text, int i) {
        int header = pemLine(text, i + BEGIN.length(), true);
        if (header > 0) {
            for (int end = text.indexOf(END, header); end >= 0; end = text.indexOf(END, end + 1)) {
                int close = pemLine(text, end + END.length(), true);
                if (close > 0) return close;
            }
            return text.length();
        }
        header = pemLine(text, i + BEGIN.length(), false);
        if (header < 0 || !keyFollows(text, header)) return -1;
        int end = text.indexOf(END, header);
        if (end < 0) return text.length();
        int close = pemLine(text, end + END.length(), false);
        return close > 0 ? close : end;
    }
    /** The end of {@code <kind>PRIVATE KEY-----} at {@code from}, or -1. {@code published}: only the kinds the published shape knows. */
    private static int pemLine(String text, int from, boolean published) {
        int at = from;
        if (published) {
            for (String kind : new String[] {"RSA ", "EC ", "OPENSSH "}) if (text.startsWith(kind, from)) at = from + kind.length();
            if (!text.startsWith(PRIVATE, at)) return -1;
        } else {
            for (; !text.startsWith(PRIVATE, at); at++)
                if (at - from == 32 || at == text.length() || !upper(text.charAt(at)) && text.charAt(at) != ' ') return -1;
        }
        at += PRIVATE.length();
        if (!published && text.startsWith(" BLOCK", at)) at += 6;
        return text.startsWith(DASHES, at) ? at + DASHES.length() : -1;
    }
    private static final int KEY_HEADER_LINES = 16, KEY_HEADER_LENGTH = 1024;
    /** Whether 16 base64 characters follow, after blanks, escaped line breaks and header lines such as {@code Version: x}. */
    private static boolean keyFollows(String text, int at) {
        for (int line = 0; line < KEY_HEADER_LINES; line++) {
            int start = at, after = run(text, at, c -> gap((char)c));
            // An n or r may be the end of an escaped line break or the first letter of the key.
            while (after > start && letter(text.charAt(after - 1))) after--;
            if (keyText(text, after)) return true;
            int name = run(text, after, c -> letter((char)c) || c == '-');
            if (name == after || !text.startsWith(": ", name)) return false;
            at = name + 2;
            for (int limit = Math.min(text.length(), at + KEY_HEADER_LENGTH); at < limit && text.charAt(at) != '\r' && text.charAt(at) != '\n'; at++)
                if (gap(text.charAt(at - 1)) && keyText(text, at)) return true;
        }
        return false;
    }
    private static boolean keyText(String text, int at) {
        if (at + 16 > text.length()) return false;
        for (int i = at; i < at + 16; i++) if (!alnum(text.charAt(i)) && text.charAt(i) != '+' && text.charAt(i) != '/') return false;
        return true;
    }
    private static boolean gap(char c) { return space(c) || c == '\\' || c == 'n' || c == 'r'; }
}
