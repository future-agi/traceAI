package ai.traceai.auto;

import java.util.ArrayList;
import java.util.List;

/** What captured text, the catalog and the registry share when they replace credentials: the marker, the blanks and the escapes. */
final class CredentialPairs {
    private CredentialPairs() { }

    static final String REDACTED = "<redacted>";

    /** A captured string without its credentials: known secrets, the catalog's credential shapes and the credential rule, each read on
     *  the original text and written once. */
    static String scrub(KnownSecrets.Snapshot secrets, String text) {
        if (!secrets.withinScanBudget(text.length())) return REDACTED;
        List<EscapedSpellings.Edit> edits = new ArrayList<>(CredentialRule.edits(text));
        edits.addAll(EscapedSpellings.placeholders(secrets.rawRuns(text)));
        edits.addAll(EscapedSpellings.placeholders(PrivacyCatalog.INSTANCE.valueShapeRuns(text)));
        return EscapedSpellings.apply(text, CredentialRule.merge(edits));
    }

    /**
     * Whether a name, as a parameter, a record component or a Map key, is a credential name of the catalog, here with the command-line
     * and bracket spellings undone first: {@code --password}, {@code -Ddb.password} and {@code user[password]}. A name of more than
     * {@code limits.max_depth} components throws, and the exported value becomes the placeholder.
     */
    static boolean credentialName(String name) {
        if (name == null || name.isEmpty()) return false;
        int dashes = 0;
        while (dashes < name.length() && name.charAt(dashes) == '-') dashes++;
        String stripped = name.substring(dashes);
        if (stripped.startsWith("D") && stripped.length() > 1 && name.startsWith("-D")) stripped = stripped.substring(1);
        stripped = stripped.replace('[', '.').replace(']', '.');
        return !stripped.isEmpty() && (WirePrivacy.credentialKey(stripped) || WirePrivacy.credentialKey(name));
    }

    /** Python's {@code str.isspace}: U+0009-U+000D, U+001C-U+0020, U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F,
     *  U+205F and U+3000. */
    static boolean pySpace(char c) {
        if (c <= ' ') return c == ' ' || c >= '\t' && c <= '\r' || c >= 0x1c && c <= 0x1f;
        if (c < 0x85) return false;
        return c == 0x85 || c == 0xa0 || c == 0x1680 || c >= 0x2000 && c <= 0x200a || c == 0x2028 || c == 0x2029 || c == 0x202f || c == 0x205f || c == 0x3000;
    }
    /** Python's {@code str.strip()}: both ends, every {@link #pySpace} character. */
    static String pyStrip(String text) {
        int start = 0, end = text.length();
        while (start < end && pySpace(text.charAt(start))) start++;
        while (end > start && pySpace(text.charAt(end - 1))) end--;
        return text.substring(start, end);
    }
    /** Python's {@code value.split(None, 1)[1]}: the text after the first word, its leading spaces dropped; null when there is no second part. */
    static String afterFirstWord(String text) {
        int i = 0, length = text.length();
        while (i < length && pySpace(text.charAt(i))) i++;
        while (i < length && !pySpace(text.charAt(i))) i++;
        while (i < length && pySpace(text.charAt(i))) i++;
        return i < length ? text.substring(i) : null;
    }
    /** A blank inside a line: any {@link #pySpace} character but LF, CR, NEL, LS, PS, FF and VT. */
    static boolean lineSpace(char c) { return pySpace(c) && c != '\n' && c != '\r' && c != 0x85 && c != 0x2028 && c != 0x2029 && c != 0x0c && c != 0x0b; }
    private static boolean hexDigit(char c) { return c >= '0' && c <= '9' || c >= 'a' && c <= 'f' || c >= 'A' && c <= 'F'; }

    /** Whether {@code %3D} or {@code %3d} starts at {@code k}. */
    static boolean encodedEquals(String text, int k) {
        return k + 3 <= text.length() && text.charAt(k) == '%' && text.charAt(k + 1) == '3' && (text.charAt(k + 2) == 'D' || text.charAt(k + 2) == 'd');
    }
    private static boolean encodedSpaceDigits(char a, char b) {
        if (a == '2') return b == '0';
        if (a != '0') return false;
        return b == '9' || b == 'A' || b == 'a' || b == 'B' || b == 'b' || b == 'C' || b == 'c' || b == 'D' || b == 'd';
    }
    private static boolean jsonSpaceEscape(char c) { return c == 't' || c == 'n' || c == 'r' || c == 'f' || c == 'b'; }
    static int hex4(String text, int k) {
        if (k + 4 > text.length()) return -1;
        int value = 0;
        for (int j = k; j < k + 4; j++) {
            char c = text.charAt(j);
            if (!hexDigit(c)) return -1;
            value = value * 16 + Character.digit(c, 16);
        }
        return value;
    }
    /** The width of the encoded whitespace that starts at {@code start}, or 0. */
    static int encodedSpaceAhead(String text, int start) {
        int length = text.length();
        if (start >= length) return 0;
        char c = text.charAt(start);
        if (c == '%') {
            if (start + 3 <= length && encodedSpaceDigits(text.charAt(start + 1), text.charAt(start + 2))) return 3;
            return start + 6 <= length && text.regionMatches(true, start, "%C2%A0", 0, 6) ? 6 : 0;
        }
        if (c == '\\' && start + 1 < length) {
            char next = text.charAt(start + 1);
            if (jsonSpaceEscape(next)) return 2;
            if (next == 'u') {
                int code = hex4(text, start + 2);
                if (code >= 0 && pySpace((char)code)) return 6;
            }
        }
        return 0;
    }
}
