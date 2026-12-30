package ai.traceai.auto;

import static ai.traceai.auto.CredentialName.alnum;
import static ai.traceai.auto.CredentialName.digit;
import static ai.traceai.auto.CredentialName.digits;
import static ai.traceai.auto.CredentialName.letter;
import static ai.traceai.auto.CredentialName.lower;
import static ai.traceai.auto.CredentialName.upper;
import static ai.traceai.auto.CredentialName.words;
import static ai.traceai.auto.CredentialValue.FIXED;
import static ai.traceai.auto.CredentialValue.IDENTIFIER;
import static ai.traceai.auto.CredentialValue.LONGEST_NAME;
import static ai.traceai.auto.CredentialValue.PLAIN;
import static ai.traceai.auto.CredentialValue.SENTENCE;
import static ai.traceai.auto.CredentialValue.anyCase;
import static ai.traceai.auto.CredentialValue.matches;
import static ai.traceai.auto.CredentialValue.mixed;
import static ai.traceai.auto.CredentialValue.namesASecret;
import static ai.traceai.auto.CredentialValue.pattern;
import static ai.traceai.auto.CredentialValue.placeholder;
import static ai.traceai.auto.CredentialValue.token;
import static ai.traceai.auto.CredentialValue.trimEnd;
import static ai.traceai.auto.CredentialValue.weak;

import ai.traceai.auto.CredentialName.Kind;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reads one text for values that stand after a credential's name: {@code name=value}, {@code name: value}, {@code --name value}, header
 * lines, settings blocks. A value is hidden when it looks like a credential for that name; a sentence, a state, a type or a piece of code
 * stays. Every question about the line around a pair is answered from a cursor that only moves forward, so a pass is linear in the text.
 */
final class CredentialText {
    static final String MARK = CredentialPairs.REDACTED;
    private static final int LOOK_BACK = 160, NAME_LENGTH = 128, LOOK_AHEAD = 4096;
    private static final String BLANK = " \t";

    private final String text;
    private final int length;
    private final CredentialName.Cache names;
    private final EscapedSpellings.Writer out;
    private List<int[]> web = List.of(), addresses = List.of();
    /** The end of the last edit of the pair that is read now, or -1. */
    private int hidden = -1;

    CredentialText(String text, CredentialName.Cache names, EscapedSpellings.Writer out) {
        this.text = text; this.length = text.length(); this.names = names; this.out = out;
    }

    /** Every credential of a text that is no JSON document, as edits of that text (unsorted, they may overlap). */
    static void each(String text, EscapedSpellings.Writer out) {
        var names = new CredentialName.Cache();
        for (CredentialView view = new CredentialView(text); view != null; view = view.next()) new CredentialText(view.text, names, view.to(out)).read();
    }
    private void read() {
        List<int[]> shapes = new ArrayList<>();
        CredentialShape.each(text, (start, end, write) -> { shapes.add(new int[] {start, end}); out.put(start, end, write); });
        web = CredentialUrl.web(text);
        addresses = CredentialUrl.any(text);
        CredentialUrl.users(text, out);
        for (int[] url : web) CredentialUrl.query(text, url[0], url[1], names, out);
        if (!shapes.isEmpty()) {
            // A known shape is one word of an address, also when a blank stands in it.
            char[] whole = text.toCharArray();
            for (int[] shape : shapes) java.util.Arrays.fill(whole, shape[0], shape[1], 'x');
            String joined = new String(whole);
            CredentialUrl.users(joined, out);
            for (int[] url : CredentialUrl.web(joined)) CredentialUrl.query(joined, url[0], url[1], names, out);
        }
        pairs();
        flags();
        CredentialForms.each(text, names, out);
    }

    private void hide(int start, int end, String write) { out.put(start, end, write); hidden = Math.max(hidden, end); }
    private char at(int i) { return i >= 0 && i < length ? text.charAt(i) : 0; }
    private static boolean blank(char c) { return c == ' ' || c == '\t'; }
    private static boolean newline(char c) { return c == '\r' || c == '\n'; }
    private static boolean space(char c) { return CredentialShape.space(c); }
    private static boolean has(String chars, char c) { return c != 0 && chars.indexOf(c) >= 0; }
    private static boolean nameCharacter(char c) { return CredentialName.word(c) || c == '.' || c == '-' || c == '[' || c == ']'; }
    private int blanks(int i, int most) {
        int end = Math.min(length, most > length - i ? length : i + most);
        while (i < end && blank(text.charAt(i))) i++;
        return i;
    }
    private int blanks(int i) { return blanks(i, 128); }
    private int allBlanks(int i) { return blanks(i, length); }

    // The line around a place

    private int lineFrom = 0, lineTo = -1, indent;
    private void line(int i) {
        if (i >= lineFrom && i <= lineTo) return;
        lineFrom = lineTo = i;
        while (lineFrom > 0 && !newline(text.charAt(lineFrom - 1))) lineFrom--;
        while (lineTo < length && !newline(text.charAt(lineTo))) lineTo++;
        indent = lineFrom;
        while (indent < lineTo && blank(text.charAt(indent))) indent++;
    }
    private int lineStart(int i) { line(i); return lineFrom; }
    private int lineEnd(int i) { line(i); return lineTo; }
    private int endOfLine(int i) {
        while (i < length && !newline(text.charAt(i))) i++;
        return i;
    }
    private int afterBreak(int i) { return i + (text.startsWith("\r\n", i) ? 2 : 1); }
    /** The text between the start of the line and {@code i} without blanks around it, when it is one short mark; else "...". */
    private String before(int i) {
        line(i);
        int start = Math.min(indent, i), end = beforeBlanks(i);
        return end - start > 16 ? "..." : text.substring(start, Math.max(start, end));
    }
    private int beforeBlanks(int i) {
        int from = lineStart(i);
        while (i > from && blank(text.charAt(i - 1))) i--;
        return i;
    }
    private int breaksAfter = -1, fourthBreak;
    /** The fourth line break at or after {@code i}, or the end of the text. */
    private int fourthBreak(int i) {
        int end = lineEnd(i);
        if (end != breaksAfter) {
            breaksAfter = end;
            fourthBreak = end - 1;
            for (int n = 0; n < 4 && fourthBreak < length; n++) { int found = text.indexOf('\n', fourthBreak + 1); fourthBreak = found < 0 ? length : found; }
        }
        return fourthBreak;
    }

    private static final String SEARCHED = "\"'`>}";
    private final int[] searchFrom = {-1, -1, -1, -1, -1}, searchAt = {-1, -1, -1, -1, -1};
    /** The next {@code c} (one of {@link #SEARCHED}) at or after {@code i}, or the end of the text. */
    private int next(char c, int i) {
        int slot = SEARCHED.indexOf(c);
        if (searchFrom[slot] < 0 || i < searchFrom[slot] || i > searchAt[slot]) {
            int found = text.indexOf(c, i);
            searchFrom[slot] = i;
            searchAt[slot] = found < 0 ? length : found;
        }
        return searchAt[slot];
    }
    private final int[] closeFrom = {-1, -1, -1}, closeAt = {-1, -1, -1}, noTriple = {Integer.MAX_VALUE, Integer.MAX_VALUE};
    /** The quote that closes a value which starts at {@code i}, before {@code limit}, or -1. A plain quote is not looked for beyond three lines. */
    private int close(String quote, int i, int limit) {
        int slot = SEARCHED.indexOf(quote.charAt(0));
        if (quote.length() > 1) {
            if (i >= noTriple[slot]) return -1;
            int found = text.indexOf(quote, i);
            if (found < 0) noTriple[slot] = i;
            return found < limit ? found : -1;
        }
        if (closeFrom[slot] < 0 || i < closeFrom[slot] || i > closeAt[slot]) {
            int k = i;
            while (k < length && text.charAt(k) != quote.charAt(0)) k += text.charAt(k) == '\\' ? 2 : 1;
            closeFrom[slot] = i;
            closeAt[slot] = Math.min(k, length);
        }
        return closeAt[slot] < limit && closeAt[slot] < fourthBreak(i) ? closeAt[slot] : -1;
    }

    private int quoteLine = -1, quoteTo;
    private char quote;
    /** The double or single quote that is open at {@code i} on its line, or 0. An apostrophe or an inch mark after a letter opens nothing. */
    private char openQuote(int i) {
        int from = lineStart(i);
        if (quoteLine != from || quoteTo > i + 1) { quoteLine = quoteTo = from; quote = 0; }
        while (quoteTo < i) {
            char c = text.charAt(quoteTo);
            if (c == '\\') { quoteTo += 2; continue; }
            if (c == '"' || c == '\'') {
                if (quote == c) quote = 0;
                else if (quote == 0 && !alnum(at(quoteTo - 1))) quote = c;
            }
            quoteTo++;
        }
        return quote;
    }
    private int bracketLine = -1, bracketTo;
    private final StringBuilder brackets = new StringBuilder();
    /** The bracket that is open at {@code i} on its line, or 0. */
    private char openBracket(int i) {
        int from = lineStart(i);
        if (bracketLine != from || bracketTo > i) { bracketLine = bracketTo = from; brackets.setLength(0); }
        for (; bracketTo < i; bracketTo++) {
            char c = text.charAt(bracketTo);
            if (c == '(' || c == '[' || c == '{') brackets.append(c);
            else if ((c == ')' || c == ']' || c == '}') && !brackets.isEmpty()) brackets.setLength(brackets.length() - 1);
        }
        return brackets.isEmpty() ? 0 : brackets.charAt(brackets.length() - 1);
    }
    private int questionLine = -1, questionTo;
    private boolean question;
    private boolean questionBefore(int i) {
        int from = lineStart(i);
        if (questionLine != from || questionTo > i) { questionLine = questionTo = from; question = false; }
        for (; questionTo < i; questionTo++) question |= text.charAt(questionTo) == '?';
        return question;
    }

    private static final Pattern SETTING_WORD = pattern("(?:-e|--env|export|set|ENV|ARG|environment:)$");
    private int settingLine = -1, settingTo;
    /** Whether the name at {@code i} begins a setting: it is first on its line, or follows {@code export}, {@code -e}, a {@code ;} or other {@code X=y} words. */
    private boolean setting(int i) {
        int from = lineStart(i), last = i - 1;
        if (last < from || text.charAt(last) == ';') return true;
        int end = text.charAt(last) == '"' || text.charAt(last) == '\'' ? last : i, start = Math.min(indent, end);
        if (start == end || text.startsWith("- ", start) && start + 2 == end) return true;
        int gap = end;
        while (gap > from && blank(text.charAt(gap - 1))) gap--;
        if (gap < end) {
            Matcher m = SETTING_WORD.matcher(text).region(Math.max(from, gap - 12), gap);
            if (m.find() && (m.start() == from || has(" \t\"'", text.charAt(m.start() - 1)))) return true;
        }
        return end == i && assignments(from, i);
    }
    /** Whether the line holds only {@code X=y} words up to {@code i}, after a prompt or {@code env}. */
    private boolean assignments(int from, int i) {
        if (settingLine != from || settingTo > i) {
            settingLine = from;
            settingTo = indent;
            if (text.startsWith("$ ", settingTo) || text.startsWith("> ", settingTo)) settingTo += 2;
            if (text.startsWith("env", settingTo) && blank(at(settingTo + 3))) settingTo = allBlanks(settingTo + 3);
        }
        while (settingTo < i) {
            int k = settingTo;
            if (!upper(text.charAt(k)) && text.charAt(k) != '_') return false;
            while (k < i && (upper(text.charAt(k)) || digit(text.charAt(k)) || text.charAt(k) == '_')) k++;
            if (k == i || text.charAt(k) != '=') return false;
            while (k < i && !blank(text.charAt(k))) k++;
            int end = allBlanks(k);
            if (k == i || end > i) return false;
            settingTo = end;
        }
        return true;
    }

    /** The address that holds {@code i}, or null. */
    private int[] address(int i) {
        int[] found = holding(web, i);
        return found != null ? found : holding(addresses, i);
    }
    private static int[] holding(List<int[]> spans, int i) {
        int low = 0, high = spans.size();
        while (low < high) { int mid = (low + high) >>> 1; if (spans.get(mid)[1] <= i) low = mid + 1; else high = mid; }
        return low < spans.size() && spans.get(low)[0] <= i ? spans.get(low) : null;
    }
    private int[] queryOf;
    private int queryAt;
    /** Whether {@code i} stands after the first ? or # of its address. */
    private boolean inQuery(int[] url, int i) {
        if (queryOf != url) {
            queryOf = url;
            queryAt = url[0];
            while (queryAt < url[1] && text.charAt(queryAt) != '?' && text.charAt(queryAt) != '#') queryAt++;
        }
        return queryAt < i;
    }

    // Values

    private String quoteAt(int i) {
        char c = at(i);
        if (c != '"' && c != '\'' && c != '`') return "";
        return c == '"' && text.startsWith("\"\"\"", i) ? "\"\"\"" : c == '\'' && text.startsWith("'''", i) ? "'''" : c == '"' ? "\"" : c == '\'' ? "'" : "`";
    }
    private static char quoteBefore(String text, int i) {
        char c = i > 0 ? text.charAt(i - 1) : 0;
        return c == '"' || c == '\'' || c == '`' ? c : 0;
    }
    /** The width of the separator at {@code i}: = : := => == === != !==, or 0. */
    private int separator(int i) {
        char c = text.charAt(i), next = at(i + 1);
        if (c == ':') return next == '=' ? 2 : 1;
        if (c == '=') return next == '=' ? at(i + 2) == '=' ? 3 : 2 : next == '>' ? 2 : 1;
        return c == '!' && next == '=' ? at(i + 2) == '=' ? 3 : 2 : 0;
    }
    /** Whether a name and a separator start at {@code i}; blanks and one quote may stand before the name. */
    private boolean pairAhead(int i) {
        i = blanks(i);
        String q = quoteAt(i);
        i += q.length();
        int end = i;
        while (end < length && end - i < NAME_LENGTH && nameCharacter(text.charAt(end))) end++;
        if (end == i || !letter(text.charAt(i)) && text.charAt(i) != '_' && text.charAt(i) != '-') return false;
        if (!q.isEmpty() && text.startsWith(q, end)) end += q.length();
        int sign = blanks(end, 8);
        return sign < length && separator(sign) > 0 && !text.startsWith("://", sign);
    }
    /** The end of a value without quotes: a blank, a delimiter before another pair, an unbalanced closer, an escaped line break or quote. */
    private int wordEnd(int start, int limit) {
        int depth = 0, i = start;
        while (text.startsWith(MARK, i)) i += MARK.length();
        for (; i < limit; i++) {
            char c = text.charAt(i), next = at(i + 1);
            if (space(c) || c == '"' || c == '`') break;
            if (c == '(' || c == '[' || c == '{') depth++;
            else if (c == ')' || c == ']' || c == '}') { if (depth-- == 0) break; }
            else if (c == ',' || c == ';' || c == '&') { if (i + 1 >= limit || space(next) || pairAhead(i + 1) || c == '&' && text.startsWith("&quot;", i)) break; }
            else if (c == '\\' && has("nrt\"'\\", next) || c == '<' && next == '/' || c == '|' && (i + 1 == length || next == ' ') || c == '\'' && (i + 1 >= limit || !alnum(next))) break;
        }
        while (i > start && (text.charAt(i - 1) == ',' || text.charAt(i - 1) == ';')) i--;
        return i;
    }
    /** Whether no sentence goes on at {@code i}: the end of the line, a delimiter, a comment, a flag or another pair follows. */
    boolean closed(int i) {
        int j = allBlanks(i);
        if (j >= length || has("\r\n,;)]}(|&<>\"'`#", text.charAt(j))) return true;
        for (String mark : new String[] {"//", "\\n", "\\r", "\\\"", "--"}) if (text.startsWith(mark, j)) return true;
        if (text.charAt(j) == '.' && (j + 1 >= length || space(text.charAt(j + 1)))) return true;
        return j > i && (text.charAt(j) == '-' || pairAhead(j));
    }
    private boolean reference(String word, int start, int end, String name) { return CredentialValue.reference(word, text, start, end, name); }

    private static final String NO_VALUE = "[^ \\t\\r\\n\\x0b\\f\\x1c-\\x1f\\x85\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff";
    private static final Pattern USER_PAIR = anyCase("(?:user|user[ _-]?name|usr|uid|login|e-?mail|user[ _-]?id)[\"'`*]{0,3}[ \\t]*(?:=>|[:=])[* \\t]*[\"'`]?" + NO_VALUE
        + ",;&\"'`(){}=]{1,80}[\"'`]?[ \\t]*(?:[,;&/]|and|or)?[ \\t]*(?:\\r?\\n)?[ \\t]*(?:- )?[\"'`*:]{0,2}"),
        PASS_PAIR = anyCase("(?:pass|password|passcode|pwd)[\"']?[ \\t]*(?:=>|[:=])[ \\t]*[\"']?" + NO_VALUE + ",;&\"'{}()=]{1,80}[\"']?[ \\t]*[,;&]?[ \\t]*[\"':]{0,2}");
    /** Whether a pair such as {@code user=bob} ends at {@code i}. */
    private boolean userBefore(int i) {
        int from = Math.max(0, i - LOOK_BACK);
        for (int k = from; k < i; k++) if (has("uUlLeE", text.charAt(k)) && (k == from || !alnum(text.charAt(k - 1))) && USER_PAIR.matcher(text).region(k, i).matches()) return true;
        return false;
    }
    private boolean passBefore(int i) {
        for (int k = Math.max(0, i - LOOK_BACK); k < i; k++) if (has("pP", text.charAt(k)) && PASS_PAIR.matcher(text).region(k, i).matches()) return true;
        return false;
    }

    private static final int READS_OF_ONE_WORD = 16;
    private int longWord = -1, reads;
    /** Whether the word {@code text[start, end)} is very long and holds so many pairs that it is no longer read for each: it is hidden. */
    private boolean endless(int start, int end) {
        if (end - start <= LOOK_AHEAD) return false;
        if (end != longWord) { longWord = end; reads = 0; }
        return ++reads > READS_OF_ONE_WORD;
    }

    // Pairs

    private void pairs() {
        int done = 0;
        for (int i = 0; i < length;) {
            int width = separator(i);
            if (width > 0 && i >= done) { hidden = -1; done = Math.max(done, pair(i, i + width)); }
            i += Math.max(width, 1);
        }
    }

    private static final Pattern TYPED = pattern("(?:!![a-z]+|&[A-Za-z_][A-Za-z0-9_]*)[ \\t]+(?=[^ \\t\\r\\n])|string\\([0-9]+\\)[ ]+(?=\")");

    /** Reads the pair whose separator is {@code text[sign, first)}. Gives the place up to which later separators belong to it. */
    private int pair(int sign, int first) {
        char before = at(sign - 1);
        boolean one = first - sign == 1, colon = one && text.charAt(sign) == ':', equals = one && !colon, arrow = text.startsWith("=>", sign);
        boolean compare = text.startsWith("==", sign) || text.charAt(sign) == '!';
        if (!colon && before == '`') return 0;
        if (colon && (text.startsWith("//", first) || at(first) == ':' || before == ':')) return 0;
        if (equals && (at(first) == '~' && (first + 1 >= length || has(" \t/\"'", text.charAt(first + 1))) || has("<>~+*/|^:-", before))) return 0;

        int end = sign;
        while (end > 0 && sign - end < 128 && blank(text.charAt(end - 1))) end--;
        boolean gap = end < sign;
        for (int stars = 0; stars < 3 && at(end - 1) == '*'; stars++) end--;
        char q = 0;
        boolean index = false, plainIndex = false; // x["name"], [name] =>
        if (at(end - 1) == ']') {
            char inner = quoteBefore(text, end - 1);
            if (inner == '"' || inner == '\'') { q = inner; end -= 2; index = true; }
            else if (arrow) { end--; plainIndex = true; }
        } else if ((q = quoteBefore(text, end)) != 0) end--;
        int from = end;
        while (from > 0 && end - from < NAME_LENGTH && nameCharacter(text.charAt(from - 1)) && !((index || plainIndex) && has("[]", text.charAt(from - 1)))) from--;
        String name = text.substring(from, end);
        int open = name.lastIndexOf('[');
        if (open >= 0 && name.indexOf(']', open) < 0) { from += open + 1; name = text.substring(from, end); } // map[password:x

        CredentialName k = names.of(name);
        int start = from;
        if (!name.isEmpty() && at(from - 1) == ' ') {
            int word = from - 1;
            while (word > 0 && from - 1 - word < 12 && letter(text.charAt(word - 1))) word--;
            if (from - 1 - word >= 2 && !CredentialName.word(at(word - 1))) {
                String ahead = text.substring(word, from - 1), low = lower(ahead), two = PrivacyCatalog.normalize(ahead + name);
                if (CredentialName.TWO_WORDS.contains(two) || two.endsWith("s") && CredentialName.TWO_WORDS.contains(two.substring(0, two.length() - 1))) { start = word; k = names.of(ahead + "_" + name); }
                else if (k.is(Kind.PIN) && CredentialName.PIN_OWNER.contains(low)) k = new CredentialName(Kind.PIN, "pin", false, false, true, name);
                else if (k.last.equals("key") && (CredentialName.NOT_KEY.contains(low) || low.equals("public"))) k = new CredentialName(Kind.AMBIGUOUS, "key", false, false, true, name);
                else if (k.is(Kind.SECRET) && CredentialName.NOT_TOKEN.contains(low)) k = new CredentialName(Kind.AMBIGUOUS, k.last, false, false, false, name);
            }
        }
        if (q != 0 && at(start - 1) != q && at(from - 1) != q) return 0;
        boolean typed = false;
        if (equals && q == 0 && (k.is(Kind.NONE) || k.is(Kind.AMBIGUOUS))) { // password: String = "x"
            CredentialName declared = declared(sign, from);
            if (declared != null) { k = declared; typed = true; }
        }
        if (k.is(Kind.NONE)) return 0;
        int outer = q != 0 ? start - 1 : start;
        if (colon && q != 0 && gap && questionBefore(start)) return 0; // a ? "SECRET_KEY" : "API_KEY"
        if (colon && q == 0 && at(start - 1) == ':' && first < length && !blank(text.charAt(first))) return 0; // user:password:generate
        if (k.strongerWithUser() && userBefore(outer) || k.is(Kind.PIN) && passBefore(outer)) k = k.withUser();
        boolean dash = colon && start > 1 && at(start - 1) == '/' && blank(at(start - 2)); // /password:x
        if (dash && k.last.equals("pass")) k = new CredentialName(Kind.CLEAR, "pass", false, false, true, name);

        int v = first;
        while (v - first < 3 && (at(v) == '*' || at(v) == '_')) v++; // **Password:** x
        v = v > first && blank(at(v)) ? blanks(v) : blanks(first);
        boolean joined = false;
        if (at(v) == '\\' && newline(at(v + 1))) { joined = v == first; v = blanks(afterBreak(v + 1)); }
        if ((colon || arrow) && has("!&s", at(v))) {
            Matcher m = TYPED.matcher(text).region(v, Math.min(length, v + LOOK_BACK));
            if (m.lookingAt()) v = m.end();
        }
        int[] url = address(first);
        int limit = lineEnd(v);
        if (url != null) limit = Math.min(limit, url[1]);
        boolean tight = (equals || dash) && (v == first || joined) && !gap;
        char around = q != 0 ? 0 : openQuote(start);
        String vq = "";
        if (url == null) {
            int prefixed = prefix(v);
            vq = quoteAt(prefixed);
            if (!vq.isEmpty()) v = prefixed;
        }
        if (vq.length() == 1 && vq.charAt(0) == around && (v + 1 >= length || has(" \t\r\n),;]}.:+>|", text.charAt(v + 1)))) return 0; // it closes the text the name stands in
        if (text.startsWith(MARK, v)) { // text right after a marker is a rest of the value
            if (alnum(at(v + MARK.length())) && v + MARK.length() < limit) out.put(v, wordEnd(v, limit), MARK);
            return v + MARK.length();
        }
        if (vq.isEmpty() && at(v) == '<' && (letter(at(v + 1)) || has("/!%", at(v + 1)))) {
            int close = next('>', v);
            if (close >= limit || !k.is(Kind.CLEAR)) return 0;
            String inner = text.substring(v + 1, close);
            if (inner.indexOf(' ') >= 0 || !mixed(inner) || !names.of(inner).is(Kind.NONE)) return 0; // a tag or <your key>
        }

        if (!vq.isEmpty()) return quoted(k, v, vq);
        if (compare || typed) { if (typed) statement(v, limit, k); }
        else if (k.is(Kind.AUTHORIZATION)) {
            if (url != null) return 0;
            int close = around != 0 ? close(String.valueOf(around), v, limit) : -1;
            String front = before(start);
            boolean header = around != 0 || front.equals("--header") || front.equals("-H") || has("<>", front.length() == 1 ? front.charAt(0) : 0) || CredentialValue.strip(front, "*`\"'- ").isEmpty();
            int[] found = authorization(v, close >= 0 ? close : limit, false, tight, header, curlHeader(start));
            if (found != null) hide(found[0], found[1], q != 0 ? q + MARK + q : MARK);
        } else if (k.is(Kind.COOKIE)) cookiePair(v, limit, url, tight, around);
        else {
            bare(new Pair(k, name, start, end, q, colon, equals, arrow, index, plainIndex, dash, tight, url, around), v, limit);
            if (hidden < 0 && url == null && k.is(Kind.CLEAR)) statement(v, lineEnd(v), k);
        }
        return Math.max(hidden, 0);
    }
    /** The declared name of {@code password: String = "x"}, when it is a clear name or a PIN. */
    private CredentialName declared(int sign, int from) {
        int colon = sign - 1, floor = Math.max(lineStart(from), from - 200);
        while (colon >= floor && !has("=:\"'", text.charAt(colon))) colon--;
        if (colon < floor || text.charAt(colon) != ':' || colon == sign - 1) return null;
        int type = colon + 1;
        while (type < sign - 1 && blank(text.charAt(type))) type++;
        if (sign - type > 60) return null;
        int end = colon;
        while (end > floor && blank(text.charAt(end - 1))) end--;
        if (end > floor && text.charAt(end - 1) == '?') end--;
        int start = end;
        while (start > floor && end - start < NAME_LENGTH && (CredentialName.word(text.charAt(start - 1)) || has(".-", text.charAt(start - 1)))) start--;
        while (start < end && !letter(text.charAt(start)) && text.charAt(start) != '_') start++;
        if (start == end) return null;
        CredentialName k = names.of(text.substring(start, end));
        return k.is(Kind.CLEAR) || k.is(Kind.PIN) ? k : null;
    }
    /** The place after a string prefix ({@code b"}, {@code f'}, {@code @"}), or {@code i}. */
    private int prefix(int i) {
        for (String set : new String[] {"bfruBFRUL", "@$"}) {
            int k = i;
            while (k - i < 2 && has(set, at(k))) k++;
            if (k > i && (at(k) == '"' || at(k) == '\'')) return k;
        }
        return i;
    }

    /** A value in quotes. */
    private int quoted(CredentialName k, int v, String q) {
        int start = v + q.length(), end = close(q, start, length);
        if (end < 0) end = wordEnd(start, lineEnd(start));
        String value = text.substring(start, end);
        int after = end + q.length();
        if (value.equals(MARK)) return end;
        if (value.startsWith(MARK) && alnum(value.charAt(MARK.length()))) hide(start, end, MARK);
        else if (k.is(Kind.AUTHORIZATION)) { int[] found = authorization(start, end, true, false, true, false); if (found != null) hide(found[0], found[1], MARK); }
        else if (k.is(Kind.COOKIE)) { int[] found = cookie(start, end); if (found != null) hide(found[0], found[1], MARK); }
        else if (value.isEmpty()) return 0;
        else if (CredentialValue.hidden(value, k)) {
            char next = at(after);
            if (k.is(Kind.CLEAR) && text.startsWith(q, end) && (alnum(next) || has("\"'\\", next))) { // 'a'b, 'a''b'
                after = Math.max(after, wordEnd(after, lineEnd(after)));
                int rest = after;
                while (rest < length && !space(text.charAt(rest)) && !has(",;)]}", text.charAt(rest))) rest++;
                hide(start, rest, MARK + q);
            } else hide(start, end, MARK);
            added(after);
        } else if (k.is(Kind.CLEAR) || k.is(Kind.PIN)) statement(v, lineEnd(end), k);
        return Math.max(hidden, 0);
    }
    /** The second string of {@code "a" + "b"}. */
    private void added(int i) {
        char sign = 0;
        for (; at(i) == ' ' || at(i) == '+'; i++) if (at(i) == '+') sign = '+';
        char q = at(i);
        if (sign == 0 || q != '"' && q != '\'') return;
        int end = i + 1;
        while (end < length && !has("\"'\r\n", text.charAt(end))) end++;
        if (at(end) == q && end - i > 4) hide(i + 1, end, MARK);
    }

    private static final Pattern WRAPPER = pattern("(?:await[ ]+|new[ ]+)?(?:[A-Za-z_][A-Za-z0-9_]*(?:\\.|::))*(?:SecretStr|SecretString|SecretBytes|Secret|Some|str|String|bytes|b64decode|new|from)\\([ ]*b?([\"'])([^\"'\\r\\n]+)\\1"),
        DEFAULT = pattern("(?:[ ](?:or|\\|\\||\\?\\?)[ ]+|(?:getenv|get|env|fetch|getOrDefault|getProperty)\\([ ]*[\"'][^\"'\\r\\n]+[\"'][ ]*,[ ]*|\\?[ ]*[\"'][^\"'\\r\\n]*[\"'][ ]*:[ ]*)([\"'`])([^\"'`\\r\\n]+)\\1");
    private int defaultsFrom = -1, defaultsTo = -1;
    private final List<int[]> defaults = new ArrayList<>();
    /** password = os.getenv("X", "secret"), = a or "secret", = SecretStr("secret") */
    private void statement(int start, int end, CredentialName k) {
        if (Math.min(next('"', start), Math.min(next('\'', start), next('`', start))) >= end) return;
        if (start < defaultsFrom || end != defaultsTo) {
            defaults.clear();
            for (Matcher m = DEFAULT.matcher(text).region(start, end); m.find();) defaults.add(new int[] {m.start(), m.start(2), m.end(2)});
            defaultsFrom = start;
            defaultsTo = end;
        }
        int depth = 0, read = start;
        for (int[] found : defaults) {
            if (found[0] < start) continue;
            if (found[0] - start > LONGEST_NAME) break;
            for (; read < found[0]; read++) depth += has("([{", text.charAt(read)) ? 1 : has(")]}", text.charAt(read)) ? -1 : 0;
            if (depth == 0 || !has(" ?", text.charAt(found[0]))) hideString(found[1], found[2], k);
        }
        Matcher m = WRAPPER.matcher(text).region(start, Math.min(end, start + LONGEST_NAME));
        if (m.lookingAt()) hideString(m.start(2), m.end(2), k);
    }
    private void hideString(int start, int end, CredentialName k) { if (CredentialValue.hidden(text.substring(start, end), k)) hide(start, end, MARK); }

    // Authorization and cookies

    private static final Set<String> SCHEMES = words("schemes");
    private static final Pattern STANDARD = pattern("[A-Z]{2,6}[ -]?[0-9.]+|(?:[Oo]?[Aa]uth|SAML|saml|HTTP|http|[Rr]bac|RBAC|[Ll]evel|[Aa]rgon)[0-9](?:[.][0-9])?"),
        CURL_HEADER = pattern("(?:-H|--header)[ \\t]*[\"']$"), PARAMETER = pattern("[A-Za-z][A-Za-z0-9_-]*="), PARAMETER_VALUE = pattern("=[\"']?[^ \"',]{6,}");
    /** ISO27001, OAuth2.0, level2 */
    static boolean standard(String v) { return matches(STANDARD, v); }
    private boolean curlHeader(int i) { return CURL_HEADER.matcher(text).region(Math.max(0, i - 24), i).find(); }

    /** The credential of an authorization header whose value is {@code text[start, end)}, as {start, end}, or null. */
    int[] authorization(int start, int end, boolean quoted, boolean tight, boolean header, boolean curl) {
        int m = start;
        if (m < end && letter(text.charAt(m))) while (m < end && (alnum(text.charAt(m)) || text.charAt(m) == '-')) m++;
        if (m == start || m == end || !blank(text.charAt(m))) {
            int stop = quoted ? end : wordEnd(start, end);
            String v = text.substring(start, stop);
            if (v.isEmpty() || placeholder(v, PLAIN) || reference(v, start, end, "authorization") || CredentialValue.path(v)) return null;
            boolean hide = quoted && v.indexOf(' ') < 0 || tight || curl && stop >= end || token(v)
                || header && closed(stop) && at(stop) != ',' && v.length() >= 8 && mixed(v) && !standard(v);
            return hide ? new int[] {start, stop} : null;
        }
        String word = lower(text.substring(start, m));
        int v = allBlanks(m), stop = wordEnd(v, end);
        String w = text.substring(Math.min(v, stop), stop);
        if (w.isEmpty() || has("<[{(", w.charAt(0)) || w.startsWith("${") || placeholder(w, PLAIN) || reference(w, v, end, "")) return null;
        boolean alone = allBlanks(stop) >= end || has(",;", at(stop)), known = SCHEMES.contains(word), looks = mixed(w);
        int[] one = {start, stop}, all = {start, end};
        if (word.equals("bearer") || word.equals("basic")) return alone || looks || quoted ? one : null;
        if ((known || header) && PARAMETER.matcher(w).lookingAt() && PARAMETER_VALUE.matcher(text).region(v, Math.min(end, v + LONGEST_NAME)).find())
            return known && !word.equals("token") || !alone || mixed(CredentialValue.strip(w.substring(w.indexOf('=') + 1), "\"'")) ? all : null;
        if (known) return looks && !standard(w) || header && alone && w.length() > 2 && w.indexOf(':', 1) > 0 && w.indexOf(':', 1) < w.length() - 1 || (quoted || curl) && alone && !w.endsWith(".") && !w.endsWith("?") ? one : null;
        return header && alone && (looks && w.length() >= 8 && !standard(w) || CredentialValue.UUID.matcher(w).find()) ? all : null;
    }

    private void cookiePair(int v, int limit, int[] url, boolean tight, char around) {
        int start = v, end = limit;
        if (tight || url != null) {
            end = wordEnd(v, limit);
            if (url != null) for (int i = v; i < end; i++) if (has("&#;", text.charAt(i))) end = i;
            if (endless(v, end)) { hide(v, end, MARK); return; }
            String value = text.substring(v, end);
            if (v < limit && trimEnd(value, "=").indexOf('=') < 0 && !weak(value, true)) return;
        } else {
            int close = around != 0 ? close(String.valueOf(around), v, limit) : -1;
            if (close >= 0) end = close;
        }
        if (v >= limit && url == null) { // the cookies stand on the next line
            start = limit;
            while (start < length && space(text.charAt(start))) start++;
            end = endOfLine(start);
        }
        int[] found = cookie(start, end);
        if (found != null) hide(found[0], found[1], MARK);
    }
    private static final Set<String> COOKIE_SETTINGS = Set.of("samesite", "path", "domain", "max-age", "expires", "version"), COOKIE_SESSIONS = Set.of("sid", "ssid", "jsessionid", "phpsessid", "connect.sid"),
        COOKIE_WORDS = Set.of("session", "token", "sid", "auth");
    private int noCookieTo = -1;
    /** The whole cookie header when one of its parts holds a credential, as {start, end}; Path=/ and theme=dark hold none. */
    int[] cookie(int start, int end) {
        int from = start, to = end;
        while (from < to && blank(text.charAt(from))) from++;
        while (to > from && blank(text.charAt(to - 1))) to--;
        int name = from;
        while (name < to && cookieName(text.charAt(name))) name++;
        boolean parts = name > from && name < to && text.charAt(name) == '=' && name + 1 < to && cookieValue(text.charAt(name + 1));
        if (parts && end == noCookieTo) return null;
        int gap = from;
        while (gap < to && text.charAt(gap) != ' ') gap++;
        if (gap < to && !parts) return null;
        if (gap == to) {
            String v = text.substring(from, to);
            if (!parts || matches(CredentialValue.BASE64, v)) return weak(v, false) || token(v) ? new int[] {start, start + v.length()} : null;
        }
        for (int i = start, last = start; i < end; i++) {
            if (text.charAt(i) != '=') continue;
            int first = i, stop = i + 1;
            while (first > last && cookieName(text.charAt(first - 1))) first--;
            while (stop < end && cookieValue(text.charAt(stop))) stop++;
            if (first == i || stop == i + 1) continue;
            if (secretCookie(text.substring(first, i), CredentialValue.strip(text.substring(i + 1, stop), "\"',"))) return new int[] {start, end};
            last = stop;
            i = stop - 1;
        }
        noCookieTo = end;
        return null;
    }
    private static boolean cookieName(char c) { return alnum(c) || has("!#$%&'*+.^_`|~-", c); }
    private static boolean cookieValue(char c) { return c != ';' && !space(c); }
    private boolean secretCookie(String name, String x) {
        String low = lower(name);
        if (COOKIE_SETTINGS.contains(low) || x.equals(MARK) || placeholder(x, PLAIN)) return false;
        if (token(x) && !CredentialValue.date(x) || weak(x, true) || x.length() > 3 && COOKIE_SESSIONS.contains(low)) return true;
        CredentialName k = names.of(name);
        return !k.is(Kind.NONE) && x.length() > 3 && (mixed(x) || COOKIE_WORDS.contains(k.last));
    }

    // Values without quotes

    /** What stands around a value: {@code start} and {@code end} of the name, {@code q} its quote, {@code around} the quote of the text it stands in. */
    private record Pair(CredentialName k, String name, int start, int end, char q, boolean colon, boolean equals, boolean arrow, boolean index, boolean plainIndex, boolean dash, boolean tight, int[] url, char around) {
        /** A bare value after a quoted name gets quotes, so that JSON stays JSON. */
        String mark() { return q != 0 && colon && !index ? q + MARK + q : MARK; }
    }
    private static final Set<String> BLOCK_MARKS = Set.of("|", ">", "|-", ">-", "|+", ">+"), URL_NAMES = Set.of("session", "key", "pass", "signature", "sessionid", "cookie");
    private static final Pattern HEADER_LINE = pattern("[Xx]-.*"), NUMBER_GOES_ON = pattern("[.,/][0-9]"), WITH_DEFAULT = pattern("\\$\\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}\\r\\n]{4,})\\}"),
        WORD = pattern("[A-Za-z_][A-Za-z_.]*"), DOTTED = pattern(IDENTIFIER + "(?:\\." + IDENTIFIER + ")+"), CALL = pattern(IDENTIFIER + "(?:\\." + IDENTIFIER + ")*(?:\\([\"')A-Za-z]|\\[[\"'])"),
        CAPITALS = pattern("[A-Z][A-Z_]+"), APP_PASSWORD = pattern("[a-z]{4}(?: [a-z]{4}){3}(?![A-Za-z0-9 ])");

    private void bare(Pair p, int s, int limit) {
        CredentialName k = p.k;
        boolean clear = k.is(Kind.CLEAR);
        if (p.around != 0) { int close = close(String.valueOf(p.around), s, limit); if (close >= 0) limit = close; }
        int e = s;
        if (p.url == null) e = wordEnd(s, limit);
        else while (e < limit && !has("&#;?", text.charAt(e)) && !(text.charAt(e) == '/' && !inQuery(p.url, s))) e++;
        String mark = p.mark();
        if (endless(s, e)) { hide(s, e, mark); return; }
        String value = text.substring(s, e);
        if (value.isEmpty()) {
            if (clear && (p.colon || p.equals) && p.url == null && p.around == 0 && allBlanks(s) >= lineEnd(s)) nextLine(lineEnd(s), k);
            return;
        }
        if (clear && p.colon && BLOCK_MARKS.contains(value)) { block(p.start, lineEnd(s)); return; }
        boolean list = at(p.start - 1) == ';';
        if (has("[({", value.charAt(0)) && k.clearOrSecret() && (p.url == null || list)) {
            int close = list && clear && p.tight && value.charAt(0) == '{' ? next('}', s) : -1;
            if (close >= 0 && close < limit) { // Pwd={a;b}
                String inner = text.substring(s + 1, close);
                if (names.of(inner).is(Kind.NONE) && !PLAIN.contains(lower(inner))) hide(s, close + 1, mark);
                return;
            }
            if (value.charAt(0) != '{' || !CredentialValue.template(value)) {
                bracket(p, s);
                if (hidden >= 0 || !CredentialValue.bracketed(trimEnd(value))) return;
            }
        }
        String raw = p.url != null ? PrivacyCatalog.decode(value, false) : value;
        boolean setting = p.tight && p.url == null && at(e) != ',' && (k.upper || !PrivacyCatalog.normalize(raw).equals(PrivacyCatalog.normalize(p.name))) && setting(p.start);
        if (k.is(Kind.PIN)) {
            if (CredentialValue.pin(raw, k) && !NUMBER_GOES_ON.matcher(text).region(e, Math.min(length, e + 2)).lookingAt() || CredentialValue.ambiguous(raw, k)) hide(s, has(".!?", raw.charAt(raw.length() - 1)) ? e - 1 : e, mark);
            return;
        }
        String front = p.tight ? "" : before(p.start);
        if (k.clearOrSecret() && !p.tight && matches(HEADER_LINE, p.name) && (p.around != 0 || front.isEmpty() || front.equals(">") || front.equals("<") || front.equals("-")) && allBlanks(e) >= limit) {
            if (!placeholder(raw, PLAIN) && !reference(raw, s, limit, p.name) && !digits(raw)) hide(s, e, mark);
            return;
        }
        boolean upperSetting = setting && k.upper;
        if (k.is(Kind.SECRET) && !(upperSetting && (k.owner || k.last.equals("secret") || mixed(raw)))) {
            if (placeholder(raw, PLAIN) || raw.startsWith("$") || reference(raw, s, limit, p.name)) return;
            if (p.tight) { if (weak(raw, true)) hide(s, e, mark); return; }
            int colon = raw.indexOf(':');
            if (k.last.equals("auth") && colon > 0 && raw.indexOf(':', colon + 1) < 0) return;
            if (weak(raw, false) && (closed(e) || token(raw))) hide(s, e, mark);
            return;
        }
        if (k.is(Kind.AMBIGUOUS) && !(upperSetting && k.last.equals("credential"))) {
            if (CredentialValue.ambiguous(raw, k) || p.tight && k.last.equals("pass") && weak(raw, true)
                || p.url != null && !digits(raw) && !k.owner && URL_NAMES.contains(k.last) && weak(raw, true)) hide(s, e, mark);
            return;
        }
        clear(p, s, e, limit, value, raw, setting);
    }

    /** A clear name, or X_TOKEN=value in a settings line in capitals. */
    private void clear(Pair p, int s, int e, int limit, String value, String raw, boolean setting) {
        CredentialName k = p.k;
        String mark = p.mark();
        if (raw.startsWith("$")) {
            Matcher d = WITH_DEFAULT.matcher(text).region(s, Math.min(limit, s + LOOK_AHEAD));
            if (d.lookingAt() && !PLAIN.contains(lower(d.group(1))) && !has("?+$", d.group(1).charAt(0)) && !CredentialValue.path(d.group(1))) { hide(s, d.end(), mark); return; }
        }
        if (CredentialValue.keyDummy(raw, k)) return;
        String number = trimEnd(raw);
        if (digits(number) && !number.equals(raw)) { e -= value.length() - number.length(); raw = number; }
        boolean folder = k.last.equals("pwd"), list = at(p.start - 1) == ';';
        if (folder && CredentialValue.folder(raw) && !list && !userBefore(p.start)) return;
        if (CredentialValue.date(raw) && !digits(raw) || !folder && CredentialValue.path(raw)) return;
        if (digits(raw)) {
            if (k.plural || raw.length() < 4 || k.last.equals("pass") && CredentialValue.passNumber(raw)) return;
            if (k.last.equals("passcode") || closed(e) || p.tight && !(p.colon && raw.length() == 4)) hide(s, e, mark);
            return;
        }
        if (code(p, s, limit, raw, setting)) return;
        if (setting && p.around == 0) {
            String front = before(p.start);
            boolean after = at(beforeBlanks(p.start) - 1) == ';';
            if (after || front.isEmpty() || front.equals("export") || front.equals("set") || front.equals("-")) {
                int end = settingEnd(s, e, limit, k.upper);
                if (end > e) {
                    if (after || !CredentialValue.label(text.substring(s, end))) hide(s, end, mark);
                    return;
                }
                if (!mixed(raw) && (SENTENCE.contains(CredentialValue.strip(lower(raw), ".,")) && allBlanks(e) < limit || CredentialValue.label(text.substring(s, Math.min(limit, s + LOOK_AHEAD))))) return;
                if (k.upper) { e = Math.max(capitalsEnd(s, limit), e); raw = text.substring(s, e); }
            }
        }
        if (has("([{", raw.charAt(0)) && !CredentialValue.bracketed(trimEnd(raw))) return;
        if (p.tight) {
            if (at(p.start - 1) == '-' && matches(CAPITALS, raw)) return; // --password=PASS
            if (placeholder(raw, setting && k.upper ? FIXED : PLAIN) || !setting && namesASecret(raw)) return;
            hide(s, e, mark);
            return;
        }
        spaced(p, s, e, limit, raw);
    }
    private boolean code(Pair p, int s, int limit, String raw, boolean setting) {
        if (!setting) return reference(raw, s, limit, p.name) || matches(WORD, raw) && openBracket(p.start) == '(' && !userBefore(p.start);
        return CALL.matcher(text).region(s, Math.min(limit, s + LONGEST_NAME)).lookingAt()
            || !p.k.upper && raw.length() <= LONGEST_NAME && matches(DOTTED, raw) && CredentialValue.ROOTS.contains(raw.substring(0, raw.indexOf('.')));
    }
    /** A value with a blank before it: a sentence may go on here, so a plain word stays unless the text around it is a list of settings. */
    private void spaced(Pair p, int s, int e, int limit, String raw) {
        CredentialName k = p.k;
        String mark = p.mark();
        if (placeholder(raw, PLAIN) || CredentialValue.startsWithAny(raw, "http://", "https://", "--", "!")) return;
        if (k.last.equals("password") && raw.length() == 4) { // an app password: four groups of four letters
            Matcher m = APP_PASSWORD.matcher(text).region(s, Math.min(length, s + 20)).useTransparentBounds(true);
            if (m.lookingAt() && lowerWords(m.group())) { hide(s, m.end(), mark); return; }
        }
        boolean goesOn = !closed(e);
        if (mixed(raw) && !namesASecret(raw) && !(p.colon && standard(raw))) {
            boolean hide = token(raw) || (goesOn ? !k.plural && lower(raw.charAt(0)) && has("0123456789!@#$%^&*", raw.charAt(raw.length() - 1)) && raw.chars().anyMatch(c -> digit((char)c))
                : !k.plural || allBlanks(e) >= limit);
            if (hide) hide(s, e, mark);
            return;
        }
        String word = trimEnd(raw);
        if (!lowerWords(word)) return;
        if (raw.length() >= 24) { hide(s, e, mark); return; }
        if (word.length() <= 3) return;
        if ((p.colon || p.equals) && p.around == 0 && settingsBlock(p.start, limit, p.colon)) {
            int end = limit;
            while (end > s && blank(text.charAt(end - 1))) end--;
            if (lowerWords(text.substring(s, end))) { hide(s, end, mark); return; }
        }
        boolean user = userBefore(p.start) && (!goesOn || has(".,;", raw.charAt(raw.length() - 1))) && openBracket(p.start) != '(';
        boolean dump = p.colon && s == p.end + (p.q != 0 ? 1 : 0) + 1 && dump(p.start, e) || p.plainIndex || p.arrow && at(p.start - 1) == ':';
        if (user || dump || p.dash) hide(s, e, mark);
    }

    private static boolean lowerWords(String v) {
        for (String w : CredentialValue.split(v)) if (SENTENCE.contains(w) || !lowerOnly(w)) return false;
        return true;
    }
    private static boolean lowerOnly(String word) {
        for (int i = 0; i < word.length(); i++) if (!lower(word.charAt(i))) return false;
        return true;
    }
    private static final Set<String> COMMANDS = words("commands");
    /** The end of a setting's value, which may hold blanks: it runs to the next pair, a comment or the end of the line, and ends at its first
     *  word ({@code e}) when the rest is a command or a sentence. */
    private int settingEnd(int s, int e, int limit, boolean upper) {
        int i = s;
        for (; i < limit; i++) {
            char c = text.charAt(i);
            if (has(",;&", c) && (i + 1 >= limit || pairAhead(i + 1)) || blank(c) && (has("# \t", at(i + 1)) || pairAhead(i + 1))) break;
            if (has(")]}\"'`<", c) && !(upper && i < e) || c == '\\' && has("nr\"", at(i + 1)) || c == '&' && text.startsWith("&quot;", i)) break;
        }
        while (i > s && blank(text.charAt(i - 1))) i--;
        if (i <= e) return e;
        String rest = text.substring(e, i);
        for (String sign : new String[] {" -", " /", "|", "&&", ">", ", "}) if (rest.contains(sign)) return e;
        List<String> words = CredentialValue.split(rest);
        if (words.isEmpty()) return i;
        if (COMMANDS.contains(lower(words.get(0))) || rest.endsWith(".") || rest.endsWith("?")) return e;
        for (String w : words) if (SENTENCE.contains(CredentialValue.strip(lower(w), ".,"))) return e;
        return i;
    }
    /** DB_PASSWORD=ab)c"d : in a settings line in capitals only a blank, an escape or a closing tag ends the word. */
    private int capitalsEnd(int s, int limit) {
        int i = s;
        for (; i < limit; i++) {
            char c = text.charAt(i);
            if (space(c) || c == '\\' && has("nr\"'", at(i + 1)) || c == '&' && text.startsWith("&quot;", i) || c == '<' && at(i + 1) == '/' || has(",;&", c) && pairAhead(i + 1)) break;
        }
        while (i > s && has(",;", text.charAt(i - 1))) i--;
        return i;
    }

    private static final Pattern PAIR_LINE = pattern("[ \\t]*(?:- )?[\"']?[A-Za-z_][A-Za-z0-9_.-]*[\"']?[ \\t]*:(?:[ \\t]+[^ \\t].*)?"),
        SECTION = pattern("(?:^|\\n)[ \\t]*\\[[A-Za-z0-9_. :\"-]+\\][ \\t]*\\r?\\n");
    private int section = -1;
    /** Whether the pair stands alone on its line in a YAML block, or below a [section] line. */
    private boolean settingsBlock(int start, int lineEnd, boolean colon) {
        String front = before(start);
        if (!front.isEmpty() && !front.equals("-")) return false;
        int from = lineStart(start);
        if (!colon) {
            if (section < 0) { Matcher m = SECTION.matcher(text); section = m.find() ? m.end() : Integer.MAX_VALUE; }
            return section <= from;
        }
        for (int end = from - 1; end > 0;) { // the last line above that is not empty
            int begin = end;
            while (begin > 0 && text.charAt(begin - 1) != '\n') begin--;
            if (!CredentialPairs.pyStrip(text.substring(begin, end)).isEmpty()) { if (pairLine(begin, end)) return true; break; }
            end = begin - 1;
        }
        for (int begin = lineEnd; begin < length;) {
            int end = text.indexOf('\n', begin);
            if (end < 0) end = length;
            if (!CredentialPairs.pyStrip(text.substring(begin, end)).isEmpty()) return pairLine(begin, end);
            begin = end + 1;
        }
        return false;
    }
    private boolean pairLine(int start, int end) {
        while (end > start && text.charAt(end - 1) == '\r') end--;
        return PAIR_LINE.matcher(text).region(start, end).matches();
    }
    /** {Host:db Password:x} or map[a:b password:x]: tight pairs side by side. */
    private boolean dump(int start, int e) {
        if (!has("[{", openBracket(start))) return false;
        int from = lineStart(start), gap = start;
        while (gap > from && text.charAt(gap - 1) == ' ') gap--;
        if (gap < start) {
            int colon = gap;
            while (colon > from && !has(" \t:\"'", text.charAt(colon - 1))) colon--;
            if (colon - 1 > from && text.charAt(colon - 1) == ':' && (letter(text.charAt(colon - 2)) || text.charAt(colon - 2) == '_')) return true;
        }
        int next = e;
        while (at(next) == ' ') next++;
        if (next == e || !letter(at(next)) && at(next) != '_') return false;
        while (CredentialName.word(at(next))) next++;
        return at(next) == ':' && next + 1 < length && !blank(at(next + 1));
    }

    private static final Pattern STRING = pattern("([\"'])([^\"'\\r\\n]*)\\1([ \\t]*:)?"), SCHEMA = pattern("[\"']?(?:type|description|minLength|required|valueFrom)[\"']?[ \\t]*:"),
        TUPLE = pattern("\\([ \\t\\r\\n]*b?([\"'])[^\"'\\r\\n]*\\1(?:[ \\t\\r\\n]*,[ \\t\\r\\n]*b?([\"'])[^\"'\\r\\n]*\\2)*[ \\t\\r\\n,]*\\)");
    /** A value that begins with a bracket: up to the closing one when a word in it is a credential. */
    private void bracket(Pair p, int s) {
        CredentialName k = p.k;
        int close = bracketEnd(s, Math.min(length, s + LOOK_AHEAD));
        if (close < 0) return;
        String v = text.substring(s, close);
        if (SCHEMA.matcher(v).find() || v.charAt(0) == '(' && !matches(TUPLE, v)) return;
        boolean clear = k.is(Kind.CLEAR), strings = false, bad = false;
        for (Matcher m = STRING.matcher(v); m.find();) if (m.group(3) == null) {
            String x = m.group(2);
            strings = true;
            bad |= x.length() > 1 && !(clear && x.indexOf(' ') >= 0) && CredentialValue.hidden(x, k);
        }
        if (!strings) {
            if (v.charAt(0) == '(') return;
            List<String> words = new ArrayList<>();
            for (String w : v.split("[\\]\\[(){},; \\t\\r\\n]+")) if (!w.isEmpty()) words.add(w);
            for (String w : words) bad |= clear ? mixed(w) && !CredentialValue.reference(w, "") : weak(w, false);
            bad |= clear && p.tight && v.charAt(0) == '[' && words.size() == 1 && !PLAIN.contains(words.get(0)) && lowerOnly(words.get(0));
        }
        if (bad) hide(s, close, p.colon && p.q != 0 ? p.q + MARK + p.q : MARK);
    }
    /** The place after the bracket that closes the one at {@code s}, or -1. Quoted strings are stepped over. */
    private int bracketEnd(int s, int limit) {
        int depth = 0;
        for (int i = s; i < limit; i++) {
            char c = text.charAt(i);
            if (c == '"' || c == '\'') {
                for (i++; i < limit && text.charAt(i) != c; i++) if (text.charAt(i) == '\\') i++;
                if (i >= limit) return -1;
            } else if (c == '{' || c == '[' || c == '(') depth++;
            else if ((c == '}' || c == ']' || c == ')') && --depth == 0) return i + 1;
        }
        return -1;
    }

    /** Nothing stands after the name: one word or string on the next line that is not empty, or a list of words. */
    private void nextLine(int lineEnd, CredentialName k) {
        List<int[]> full = new ArrayList<>();
        int others = 0, emptyFirst = 0;
        for (int i = lineEnd, lines = 0; i < length && lines < 40; lines++) {
            int start = afterBreak(i);
            i = endOfLine(start);
            int first = allBlanks(start);
            if (first < i && !text.startsWith("```", first)) full.add(new int[] {first, i});
            else others++;
            if (lines < 3 && first >= i) emptyFirst++;
            if (lines >= 2 && emptyFirst < 3 && !full.isEmpty() && !text.startsWith("- ", full.get(0)[0])) break; // the later lines decide nothing
        }
        if (full.isEmpty() || others > 3 && emptyFirst == 3) return;
        int start = full.get(0)[0], end = full.get(0)[1];
        if (text.startsWith("- ", start)) {
            for (int[] item : full) {
                if (!text.startsWith("- ", item[0])) break;
                int x = blanks(item[0] + 1);
                String v = CredentialValue.strip(trimEnd(text.substring(x, item[1]), BLANK), "\"'");
                if (v.indexOf(' ') < 0 && mixed(v)) { int at = text.indexOf(v, x); hide(at, at + v.length(), MARK); }
            }
            return;
        }
        String q = quoteAt(start);
        if (q.equals("\"") || q.equals("'")) {
            int close = close(q, start + 1, end);
            if (close > 0 && blanks(close + 1) >= end - 1 && CredentialValue.hidden(text.substring(start + 1, close), k)) hide(start + 1, close, MARK);
            return;
        }
        String v = trimEnd(text.substring(start, end), BLANK);
        if (v.indexOf(' ') < 0 && mixed(v) && !placeholder(v, PLAIN) && !CredentialValue.reference(v, k.name) && !CredentialValue.date(v)) hide(start, start + v.length(), MARK);
    }
    /** YAML | and >: the deeper lines below. */
    private void block(int name, int lineEnd) {
        int own = indentOf(lineStart(name));
        List<int[]> spans = new ArrayList<>();
        StringBuilder joined = new StringBuilder();
        for (int i = lineEnd; i < length;) {
            int start = afterBreak(i);
            i = endOfLine(start);
            int first = allBlanks(start);
            if (first >= i) continue;
            if (first - start <= own) break;
            spans.add(new int[] {first, i});
            if (!joined.isEmpty()) joined.append(' ');
            joined.append(text, first, i);
        }
        String v = joined.toString();
        if (!v.isEmpty() && !CredentialValue.label(v) && !placeholder(v, PLAIN)) for (int[] span : spans) hide(span[0], span[1], MARK);
    }
    private int indentOf(int lineStart) { return blanks(lineStart) - lineStart; }

    // Command line

    private static final Set<String> AFTER_WORDS = words("after_words"), COMMAND_WORDS = Set.of("run", "add", "pass", "in", "a", "at", "e");
    private static final Pattern FILE_WORD = pattern("[A-Z][A-Z_]*"),
        COMMAND = pattern("[ \\t]*(?:[$>#%] )?(?:(?:sudo|env|time|nohup)[ \\t]+)*(?:[A-Z_][A-Z0-9_]*=[^ \\t]*[ \\t]+)*[a-z./~][A-Za-z0-9_./~+-]*(?:[ \\t]|$)");
    /** {@code --name value} and {@code -name value} */
    private void flags() {
        for (int i = text.indexOf('-'); i >= 0; i = text.indexOf('-', i)) {
            int start = i, name = i + (at(i + 1) == '-' ? 2 : 1), end = name;
            i = name;
            if (start > 0 && !has(" \t\r\n\u000b\f\"'`([", text.charAt(start - 1)) || !letter(at(name))) continue;
            while (end < length && end - name <= NAME_LENGTH && (CredentialName.word(text.charAt(end)) || has(".-", text.charAt(end)))) end++;
            i = end;
            if (end - name > NAME_LENGTH || !blank(at(end))) continue;
            int value = allBlanks(end);
            if (text.startsWith("\\\n", value) || text.startsWith("\\\r\n", value)) value = allBlanks(afterBreak(value + 1));
            if (value >= length || newline(text.charAt(value))) continue;
            CredentialName k = names.of(text.substring(name, end));
            if (k.is(Kind.NONE) || k.is(Kind.AUTHORIZATION) || name == start + 1 && !(k.clearOrSecret() && end - name > 3)) continue;
            i = value;
            flag(k, start, value);
        }
    }
    private void flag(CredentialName k, int flag, int s) {
        String q = quoteAt(s);
        int limit = lineEnd(s), e;
        if (!q.isEmpty() && q.length() == 1 && q.charAt(0) == openQuote(flag)) return;
        if (!q.isEmpty()) { s += q.length(); e = close(q, s, limit); if (e < 0) e = limit; }
        else e = wordEnd(s, limit);
        if (s >= e || at(s) == '-' || at(s) == '\\') return;
        String v = text.substring(s, e);
        if (v.equals(MARK)) return;
        if (k.is(Kind.COOKIE)) { int[] found = cookie(s, e); if (found != null) hide(found[0], found[1], MARK); return; }
        boolean hide;
        if (!q.isEmpty() || k.is(Kind.PIN) || k.is(Kind.AMBIGUOUS)) hide = CredentialValue.hidden(v, k);
        else if (placeholder(v, CredentialValue.PLAIN_OR_FLAG) || matches(FILE_WORD, trimEnd(v, ".,;]")) || reference(v, s, limit, k.name) || CredentialValue.path(v) || namesASecret(v) || CredentialValue.date(v)) hide = false;
        else if (k.is(Kind.SECRET)) hide = weak(v, true);
        else hide = mixed(v) || digits(v) && v.length() > 3 || v.length() > 3 && lowerWords(v) && !AFTER_WORDS.contains(CredentialValue.strip(lower(wordAfter(e, limit)), ".,")) && commandBefore(flag);
        if (hide) hide(s, e, MARK);
    }
    private String wordAfter(int i, int limit) {
        while (i < limit && CredentialPairs.pySpace(text.charAt(i))) i++;
        int end = i;
        while (end < limit && !CredentialPairs.pySpace(text.charAt(end))) end++;
        return text.substring(i, end);
    }

    private int commandFrom = -1, commandTo, lastQuoteFrom = -1, lastQuoteTo, lastQuote;
    private char lastQuoteOf;
    private boolean command, sentence;
    /** Whether the line begins like a command, and no word of a sentence stands before {@code i}. */
    private boolean commandBefore(int i) {
        char q = openQuote(i);
        int from = lineStart(i);
        if (q != 0) from = Math.max(from, lastQuote(q, i) + 1);
        if (from != commandFrom || i < commandTo) { commandFrom = commandTo = from; command = sentence = false; }
        for (int k = commandTo; k < i;) {
            while (k < i && CredentialPairs.pySpace(text.charAt(k))) k++;
            int word = k;
            while (k < i && !CredentialPairs.pySpace(text.charAt(k))) k++;
            String w = text.substring(word, k);
            sentence |= CredentialValue.FLAG_WORDS.contains(CredentialValue.strip(lower(w), ".,:")) && !COMMAND_WORDS.contains(w);
        }
        if (!command && commandTo - from < LOOK_AHEAD) command = COMMAND.matcher(text).region(from, Math.min(i, from + LOOK_AHEAD)).lookingAt();
        commandTo = i;
        return command && !sentence;
    }
    private int lastQuote(char q, int i) {
        if (q != lastQuoteOf || i < lastQuoteTo || lineStart(i) != lastQuoteFrom) { lastQuoteOf = q; lastQuoteFrom = lastQuoteTo = lineStart(i); lastQuote = -1; }
        for (; lastQuoteTo < i; lastQuoteTo++) if (text.charAt(lastQuoteTo) == q) lastQuote = lastQuoteTo;
        return lastQuote;
    }
}
