package ai.traceai.auto;

import java.util.Arrays;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * A text with its escapes undone, one level at a time: JSON and URL escapes, HTML entities, typographic quotes, unusual blanks; colour
 * codes, zero-width characters and formatting tags are left out. Every character keeps the place it came from, so an edit made here is
 * an edit of the original text.
 */
final class CredentialView {
    private static final int LEVELS = 4;
    private static final String DOUBLE_QUOTES = "\u201c\u201d\u201e\u00ab\u00bb", SINGLE_QUOTES = "\u2018\u2019\u201a", ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff", ESCAPED = "\"'/\\nrt`";
    private static final Pattern COLOUR = Pattern.compile("\u001b\\[[0-9;]{0,16}m"), TAG = Pattern.compile("</?(?:b|strong|i|em|u|code|span|font|kbd)(?:[ \\t][^<>]{0,200})?>"),
        ENTITY = Pattern.compile("&(?:(quot|amp|lt|gt|apos|nbsp)|#([0-9]{1,5})|#x([0-9A-Fa-f]{1,5}));");

    final String text;
    private final int[] starts, ends; // null: the text itself
    private final int level;

    CredentialView(String text) { this(text, null, null, 0); }
    private CredentialView(String text, int[] starts, int[] ends, int level) { this.text = text; this.starts = starts; this.ends = ends; this.level = level; }
    private int start(int i) { return starts == null ? i : starts[i]; }
    private int end(int i) { return ends == null ? i + 1 : ends[i]; }
    /** Takes edits of this view and hands them on as edits of the original text. */
    EscapedSpellings.Writer to(EscapedSpellings.Writer out) {
        return starts == null ? out : (from, to, write) -> { if (from < to) out.put(starts[from], ends[to - 1], write); };
    }

    /** The view with one more level undone, or null when nothing is left to undo. */
    CredentialView next() {
        if (level == LEVELS) return null;
        int first = 0;
        while (first < text.length() && !opens(text.charAt(first))) first++;
        if (first == text.length()) return null;
        var reader = new Reader();
        boolean changed = false;
        for (int i = 0; i < text.length();) {
            if (opens(text.charAt(i)) && reader.read(i)) { changed = true; i = reader.next; }
            else reader.keep(i++);
        }
        return changed ? new CredentialView(new String(reader.chars, 0, reader.size), Arrays.copyOf(reader.from, reader.size), Arrays.copyOf(reader.to, reader.size), level + 1) : null;
    }
    private static boolean opens(char c) {
        if (c < 0x80) return c == '\\' || c == '%' || c == '&' || c == '<' || c == 0x1b;
        return c != 0x85 && c != '\u2028' && c != '\u2029' && CredentialShape.space(c) || c == '\uff1d' || c == '\uff1a' || DOUBLE_QUOTES.indexOf(c) >= 0 || SINGLE_QUOTES.indexOf(c) >= 0 || ZERO_WIDTH.indexOf(c) >= 0;
    }

    private final class Reader {
        final char[] chars = new char[text.length()];
        final int[] from = new int[text.length()], to = new int[text.length()];
        int size, next;
        void keep(int i) { chars[size] = text.charAt(i); from[size] = start(i); to[size++] = end(i); }
        private boolean write(int c, int i, int stop) {
            chars[size] = (char)c; from[size] = start(i); to[size++] = end(stop - 1); next = stop;
            return true;
        }
        private boolean leaveOut(Matcher m) {
            if (!m.lookingAt()) return false;
            next = m.end();
            return true;
        }
        /** The character a number stands for: printable ASCII or a hard blank; every other escape stays as it is. */
        private boolean code(int code, int i, int stop) { return (code >= 32 && code < 127 || code == 160) && write(code, i, stop); }

        /** Undoes the escape at {@code i}; false when there is none. */
        boolean read(int i) {
            char c = text.charAt(i);
            switch (c) {
                case '\\': return backslash(i);
                case '%': {
                    int code = i + 1 < text.length() && text.charAt(i + 1) >= '2' && text.charAt(i + 1) <= '7' ? hex(i + 1, 2) : -1;
                    return code(code, i, i + 3);
                }
                case '&': return entity(i);
                case '<': return leaveOut(TAG.matcher(text).region(i, Math.min(text.length(), i + 220)));
                case 0x1b: return leaveOut(COLOUR.matcher(text).region(i, Math.min(text.length(), i + 20)));
                default:
            }
            if (ZERO_WIDTH.indexOf(c) >= 0) { next = i + 1; return true; }
            return write(c == '\uff1d' ? '=' : c == '\uff1a' ? ':' : DOUBLE_QUOTES.indexOf(c) >= 0 ? '"' : SINGLE_QUOTES.indexOf(c) >= 0 ? '\'' : ' ', i, i + 1);
        }
        private boolean backslash(int i) {
            if (i + 1 == text.length()) return false;
            char c = text.charAt(i + 1);
            if (c == 'u' || c == 'x') {
                int digits = c == 'u' ? 4 : 2;
                return code(hex(i + 2, digits), i, i + 2 + digits);
            }
            return ESCAPED.indexOf(c) >= 0 && write(c == 'n' ? '\n' : c == 'r' ? '\r' : c == 't' ? '\t' : c, i, i + 2);
        }
        private boolean entity(int i) {
            Matcher m = ENTITY.matcher(text).region(i, Math.min(text.length(), i + 10));
            if (!m.lookingAt()) return false;
            if (m.group(1) == null) return code(m.group(2) != null ? Integer.parseInt(m.group(2)) : Integer.parseInt(m.group(3), 16), i, m.end());
            return write(switch (m.group(1)) { case "quot" -> '"'; case "amp" -> '&'; case "lt" -> '<'; case "gt" -> '>'; case "apos" -> '\''; default -> ' '; }, i, m.end());
        }
        private int hex(int at, int digits) {
            if (at + digits > text.length()) return -1;
            int code = 0;
            for (int i = at; i < at + digits; i++) {
                char c = text.charAt(i);
                int digit = c < 0x80 ? Character.digit(c, 16) : -1;
                if (digit < 0) return -1;
                code = code * 16 + digit;
            }
            return code;
        }
    }
}
