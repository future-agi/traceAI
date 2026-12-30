package ai.traceai.auto;

import static ai.traceai.auto.CredentialName.alnum;
import static ai.traceai.auto.CredentialName.letter;
import static ai.traceai.auto.CredentialName.word;
import static ai.traceai.auto.CredentialValue.anyCase;
import static ai.traceai.auto.CredentialValue.mixed;
import static ai.traceai.auto.CredentialValue.pattern;
import static ai.traceai.auto.CredentialValue.placeholder;
import static ai.traceai.auto.CredentialValue.token;
import static ai.traceai.auto.CredentialValue.trimEnd;

import ai.traceai.auto.CredentialName.Kind;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * A name and its value that stand together without {@code =} or {@code :} between them: tags, calls, argument lists, name and value
 * members, form data, a few commands. Each form is looked for only where its first sign stands.
 */
final class CredentialForms {
    private static final String MARK = CredentialPairs.REDACTED, QUOTED = "([\"'])([^\"'\\r\\n]{2,128})\\1", VALUE = "([\"'])([^\"'\\r\\n]+)\\3";
    /** No form is longer than this up to its value. */
    private static final int REACH = 2048;

    private final String text;
    private final CredentialName.Cache names;
    private final EscapedSpellings.Writer out;
    private CredentialForms(String text, CredentialName.Cache names, EscapedSpellings.Writer out) { this.text = text; this.names = names; this.out = out; }

    static void each(String text, CredentialName.Cache names, EscapedSpellings.Writer out) {
        var forms = new CredentialForms(text, names, out);
        for (int i = 0; i < text.length(); i++) switch (text.charAt(i)) {
            case '(': forms.call(i); forms.twoItems(i); break;
            case '[': forms.twoItems(i); break;
            case '<': forms.tag(i); break;
            case '"': case '\'': forms.flagItem(i); break;
            case ' ': forms.afterBlank(i); break;
            case '=': case ':': forms.otherLanguage(i); break;
            default:
        }
        forms.nameAndValue();
        forms.commands();
    }
    /** The forms that stand in a JSON document: {@code "name": "DB_PASSWORD", "value": "x"}, {@code ["--password", "x"]}, {@code ["password", "x"]}. */
    static void json(String text, CredentialName.Cache names, EscapedSpellings.Writer out) {
        var forms = new CredentialForms(text, names, out);
        if (text.contains("value")) for (String name : new String[] {"name", "key"}) for (int i = text.indexOf(name); i >= 0; i = text.indexOf(name, i + 1)) {
            Matcher m = forms.nameWithValue(i);
            if (m != null) forms.member(m, true);
        }
        for (int i = text.indexOf("-"); i > 0; i = text.indexOf("-", i + 1)) if (text.charAt(i - 1) == '"') {
            Matcher m = forms.at(FLAG_ITEM, i - 1);
            if (m != null) forms.member(m, false);
        }
        for (int i = text.indexOf('['); i >= 0; i = text.indexOf('[', i + 1)) if (forms.at(forms.blanks(i + 1)) == '"') {
            Matcher m = forms.at(TWO_ITEMS, i);
            if (m != null && mixed(m.group(4))) forms.member(m, false);
        }
    }
    private void member(Matcher m, boolean headers) {
        CredentialName k = names.of(m.group(2));
        if (k.clearOrSecret() || k.is(Kind.PIN)) hide(m.start(4), m.end(4), k);
        else if (headers && (k.is(Kind.AUTHORIZATION) || k.is(Kind.COOKIE)) && header(k, m.start(4), m.end(4)) != null) out.put(m.start(4), m.end(4), MARK);
    }
    private int[] header(CredentialName k, int start, int end) {
        var value = new CredentialText(text, names, out);
        return k.is(Kind.AUTHORIZATION) ? value.authorization(start, end, true, false, true, false) : value.cookie(start, end);
    }

    private char at(int i) { return i >= 0 && i < text.length() ? text.charAt(i) : 0; }
    private static boolean blank(char c) { return c == ' ' || c == '\t'; }
    private static boolean quote(char c) { return c == '"' || c == '\''; }
    private int blanks(int i) { while (blank(at(i))) i++; return i; }
    private Matcher at(Pattern pattern, int i) {
        Matcher m = pattern.matcher(text).region(i, text.length()).useTransparentBounds(true);
        return m.lookingAt() ? m : null;
    }
    private boolean endsWith(String word, int end) { return end >= word.length() && text.startsWith(word, end - word.length()); }

    private void pair(String name, int start, int end) {
        CredentialName k = names.of(name);
        if (k.is(Kind.AUTHORIZATION) || k.is(Kind.COOKIE)) {
            int[] found = header(k, start, end);
            if (found != null) out.put(found[0], found[1], MARK);
        } else if (!k.is(Kind.NONE)) hide(start, end, k);
    }
    private void hide(int start, int end, CredentialName k) {
        String v = text.substring(start, end);
        if (!v.equals(MARK) && CredentialValue.hidden(v, k)) out.put(start, end, MARK);
    }

    private static final String[] SETTERS = {"setHeader", "SetHeader", "setRequestHeader", "SetRequestHeader", "addHeader", "AddHeader", "setenv", "putenv", "define", "setdefault", "getenv",
        ".header", ".Header", ".Add", ".get", ".set", ".put", ".append", ".fetch"};
    private static final Pattern TWO_ARGUMENTS = pattern("\\([ \\t]*" + QUOTED + "[ \\t]*,[ \\t]*" + VALUE), ONE_ARGUMENT = pattern("\\([ \\t]*([\"'])([^\"'\\r\\n]+)\\1[ \\t]*\\)"),
        AUTH = pattern("\\([ \\t]*([\"'])[^\"'\\r\\n]*\\1[ \\t]*,[ \\t]*([\"'])([^\"'\\r\\n]+)\\2[ \\t]*\\)");
    /** setHeader("X-Api-Key", "x"), .password("x"), auth=("user", "x") */
    private void call(int i) {
        if (!quote(at(blanks(i + 1)))) return;
        for (String setter : SETTERS) if (endsWith(setter, i)) {
            Matcher m = at(TWO_ARGUMENTS, i);
            if (m != null) pair(m.group(2), m.start(4), m.end(4));
            return;
        }
        if (endsWith(".password", i) || endsWith("Password", i) && CredentialName.lower(at(i - 9))) {
            Matcher m = at(ONE_ARGUMENT, i);
            if (m != null) hide(m.start(2), m.end(2), CredentialName.PASSWORD);
        }
        int name = i;
        while (blank(at(name - 1))) name--;
        if (at(name - 1) != '=') return;
        name--;
        while (blank(at(name - 1))) name--;
        if (!endsWith("auth", name) || word(at(name - 5))) return;
        Matcher m = at(AUTH, i);
        if (m != null) hide(m.start(3), m.end(3), CredentialName.PASSWORD);
    }

    private static final Pattern TWO_ITEMS = pattern("[\\[(][ \\t]*" + QUOTED + "[ \\t]*,[ \\t]*" + VALUE + "[ \\t]*[\\])]");
    /** ["password", "x"], when the value is mixed or has a blank */
    private void twoItems(int i) {
        if (word(at(i - 1)) || !quote(at(blanks(i + 1)))) return;
        Matcher m = at(TWO_ITEMS, i);
        if (m != null && (mixed(m.group(4)) || m.group(4).indexOf(' ') >= 0)) pair(m.group(2), m.start(4), m.end(4));
    }
    private static final Pattern FLAG_ITEM = pattern("([\"'])--?([A-Za-z][A-Za-z0-9_.-]{1,127})\\1[ \\t]*,[ \\t\\r\\n]*([\"'])([^\"'\\r\\n-][^\"'\\r\\n]*)\\3");
    /** "--password", "x" */
    private void flagItem(int i) {
        if (at(i + 1) != '-') return;
        Matcher m = at(FLAG_ITEM, i);
        if (m != null) pair(m.group(2), m.start(4), m.end(4));
    }

    private static final Pattern NAME_VALUE = pattern("(?:name|key)[\"']?[ \\t]*[:=][ \\t]*" + QUOTED + "[ \\t\\r\\n,;]*[\"']?value[\"']?[ \\t]*[:=][ \\t]*" + VALUE),
        YAML_VALUE = pattern("(?:name|key):[ \\t]*[\"']?([A-Za-z_][A-Za-z0-9_.-]{1,127})[\"']?[ \\t]*\\r?\\n[ \\t]*value:[ \\t]*[\"']?([^\"'\\r\\n]+)"),
        FORM_DATA = pattern("name=\"([^\"\\r\\n]{2,128})\"(?:;[^\\r\\n]*)?\\r?\\n(?:[A-Za-z-]+:[^\\r\\n]*\\r?\\n){0,16}\\r?\\n([^\\r\\n]+)(?=\\r?\\n--)");
    private void nameAndValue() {
        boolean value = text.contains("value"), form = text.contains("name=\"");
        for (String name : new String[] {"name", "key"}) for (int i = value || form ? text.indexOf(name) : -1; i >= 0; i = text.indexOf(name, i + 1)) {
            Matcher member = value ? nameWithValue(i) : null;
            if (member != null) pair(member.group(2), member.start(4), member.end(4));
            if (value && at(i + name.length()) == ':' && firstOnLine(i)) {
                Matcher m = at(YAML_VALUE, i);
                if (m != null) pair(m.group(1), m.start(2), m.end(2));
            }
            if (form && text.startsWith("name=\"", i)) {
                Matcher m = at(FORM_DATA, i);
                if (m != null) pair(m.group(1), m.start(2), m.end(2));
            }
        }
    }
    private Matcher nameWithValue(int i) { return word(at(i - 1)) || at(i - 1) == '-' ? null : at(NAME_VALUE, i); }
    private boolean firstOnLine(int i) {
        if (endsWith("- ", i)) i -= 2;
        while (blank(at(i - 1))) i--;
        return i == 0 || at(i - 1) == '\n';
    }

    private static final Pattern ENTRY = pattern("<[A-Za-z][A-Za-z0-9_:-]*[ \\t][^<>]*?(?:name|key)=([\"'])([^\"'<>\\r\\n]{2,128})\\1[^<>]*>([^<>\\r\\n]+)</"),
        TAG = pattern("(?:[ \\t][^<>]*)?>(?:[ \\t\\r\\n]*<!\\[CDATA\\[)?([^<>\\]]+)(?:\\]\\]>[ \\t\\r\\n]*)?</"), USER_TAG = anyCase("<(?:user|username|login)>[^<>]+</[a-z]+>[ \\t\\r\\n]*$");
    /** {@code <password>x</password>}, {@code <entry key="db.password">x</entry>} */
    private void tag(int i) {
        int start = i + 1, end = start;
        while (word(at(end))) end++;
        if (end > start && at(end) == ':') start = ++end; // a namespace
        while (word(at(end)) || at(end) == '.' || at(end) == '-') end++;
        if (letter(at(i + 1)) && blank(at(end))) {
            Matcher m = ENTRY.matcher(text).region(i, Math.min(text.length(), i + REACH));
            if (m.lookingAt()) pair(m.group(2), m.start(3), m.end(3));
        }
        if (!letter(at(start)) && at(start) != '_' || end - start > 128) return;
        CredentialName k = names.of(text.substring(start, end));
        if (k.is(Kind.NONE)) return;
        Matcher m = at(TAG, end);
        if (m == null) return;
        if (k.last.equals("pass") && USER_TAG.matcher(text).region(Math.max(0, i - 200), i).find()) k = k.withUser();
        int first = m.start(1), last = m.end(1);
        while (first < last && CredentialPairs.pySpace(text.charAt(first))) first++;
        while (last > first && CredentialPairs.pySpace(text.charAt(last - 1))) last--;
        String v = text.substring(first, last);
        if (v.isEmpty() || v.endsWith(":") || v.indexOf('\n') >= 0 || k.is(Kind.CLEAR) && k.last.equals("pass") && k.owner && v.indexOf(' ') >= 0) return;
        if (CredentialValue.hidden(v, k)) out.put(first, last, MARK);
    }

    private static final String[] SAID = {"password", "passwd", "passphrase", "api key", "access token", "secret key"};
    private static final Pattern IS = anyCase("[ ](?:is[ ]?:?|->|:[ ]is)[ ]+[\"'`]?([^ \\t\\r\\n\"'`]+)"), COUNT = pattern("[0-9]+[a-z]+");
    private void afterBlank(int i) {
        char before = at(i - 1), next = at(i + 1);
        if ((next == 'i' || next == 'I' || next == '-' || next == ':') && letter(before)) for (String said : SAID)
            if (text.regionMatches(true, i - said.length(), said, 0, said.length()) && !alnum(at(i - said.length() - 1))) said(i);
        if (credentialCharacter(at(i + 16)) && (word(before) || before == '-')) spaced(i);
    }
    /** the password is hunter2 */
    private void said(int i) {
        Matcher m = at(IS, i);
        if (m == null) return;
        String v = trimEnd(m.group(1));
        int start = m.start(1), end = start + v.length();
        if (mixed(v) && !placeholder(v, CredentialValue.PLAIN) && !CredentialText.standard(v) && !CredentialValue.matches(COUNT, v) && new CredentialText(text, names, out).closed(end)) out.put(start, end, MARK);
    }
    private static boolean credentialCharacter(char c) { return alnum(c) || c != 0 && "+/_=.-".indexOf(c) >= 0; }
    /** aws_secret_access_key wJalr..., the token 9f3c... */
    private void spaced(int i) {
        int end = i + 1;
        while (credentialCharacter(at(end))) end++;
        if (end - i <= 16) return;
        int start = i;
        while (word(at(start - 1)) || at(start - 1) == '-') start--;
        if (i - start < 5 || i - start > 64 || at(start - 1) == '.' || !letter(at(start)) && at(start) != '_') return;
        String v = trimEnd(text.substring(i + 1, end));
        if (names.of(text.substring(start, i)).clearOrSecret() && CredentialValue.randomToken(v) && !CredentialValue.path(v)) out.put(i + 1, i + 1 + v.length(), MARK);
    }

    private static final String[] PASSWORD_WORDS = {"passwort", "kennwort", "mot de passe", "contrase\u00f1a", "contrasena", "senha", "wachtwoord", "has\u0142o", "heslo",
        "\u043f\u0430\u0440\u043e\u043b\u044c", "\u5bc6\u7801", "\u30d1\u30b9\u30ef\u30fc\u30c9"};
    /** Passwort: x */
    private void otherLanguage(int i) {
        int end = i;
        while (blank(at(end - 1))) end--;
        char last = at(end - 1);
        if (last < 0x80 && "teadoTEADO".indexOf(last) < 0) return;
        for (String name : PASSWORD_WORDS) {
            if (!text.regionMatches(true, end - name.length(), name, 0, name.length()) || word(at(end - name.length() - 1))) continue;
            int start = blanks(i + 1), stop = start;
            while (at(stop) >= '!' && at(stop) <= '~') stop++;
            String v = text.substring(start, stop);
            if (v.length() >= 6 && new CredentialText(text, names, out).closed(stop) && mixed(v) && !CredentialText.standard(v) && !CredentialValue.reference(v, "")) out.put(start, stop, MARK);
            return;
        }
    }

    private static final Pattern NETRC = pattern("(?:^|\\n)[ \\t]*(?:machine[ \\t]+[^ \\t\\r\\n]+|default)[ \\t\\r\\n]+login[ \\t]+[^ \\t\\r\\n]+[ \\t\\r\\n]+(?:account[ \\t]+[^ \\t\\r\\n]+[ \\t\\r\\n]+)?password[ \\t]+([^ \\t\\r\\n]+)"),
        IDENTIFIED = pattern("[ \\t]+'([^'\\r\\n]+)'"), DEFINE = pattern("[ \\t]+([A-Za-z_][A-Za-z0-9_]*)[ \\t]+\"([^\"\\r\\n]+)\""), PASS_ARGUMENT = pattern("(?:in|out)[ \\t]+pass:([^ \\t\\r\\n\"']+)"),
        USER_ARGUMENT = pattern("[ \\t]+[\"']?[^ \\t\\r\\n:\"'$]+:([^ \\t\\r\\n\"']+)"), QUOTED_WORD = pattern("[ ]'([^' \\r\\n]+)'(?=[ ])");
    private void commands() {
        if (text.contains("login") && text.contains("password"))
            for (Matcher m = NETRC.matcher(text); m.find();) out.put(m.start(1), m.end(1), MARK);
        password("IDENTIFIED BY", IDENTIFIED);
        password("PASSWORD", IDENTIFIED);
        password("-pass", PASS_ARGUMENT);
        password("password", QUOTED_WORD);
        password("passwd", QUOTED_WORD);
        for (int i = text.indexOf("#define"); i >= 0; i = text.indexOf("#define", i + 1)) {
            Matcher m = at(DEFINE, i + 7);
            if (m != null && names.of(m.group(1)).is(Kind.CLEAR)) hide(m.start(2), m.end(2), CredentialName.PASSWORD);
        }
        if (text.contains("curl")) curl();
    }
    /** curl -u user:x */
    private void curl() {
        int curl = -1, lineEnd = -1, next = text.indexOf("curl");
        for (int i = text.indexOf("-u"); i >= 0; i = text.indexOf("-u", i + 1)) {
            boolean spelled = at(i - 1) == '-' && text.startsWith("user", i + 1);
            int start = spelled ? i - 1 : i;
            if (!blank(at(start - 1))) continue;
            for (; next >= 0 && next < start; next = text.indexOf("curl", next + 1)) {
                if (word(at(next - 1)) || !blank(at(next + 4))) continue;
                curl = next;
                if (lineEnd < curl) for (lineEnd = curl; lineEnd < text.length() && at(lineEnd) != '\r' && at(lineEnd) != '\n';) lineEnd++;
            }
            if (curl < 0 || lineEnd < start) continue;
            Matcher m = at(USER_ARGUMENT, start + (spelled ? 6 : 2));
            if (m == null) continue;
            hide(m.start(1), m.end(1), CredentialName.PASSWORD);
            curl = -1;
        }
    }
    /** IDENTIFIED BY 'x', -passin pass:x, password 'x' */
    private void password(String word, Pattern after) {
        for (int i = text.indexOf(word); i >= 0; i = text.indexOf(word, i + 1)) {
            char before = at(i - 1);
            if (word.equals("PASSWORD") && i > 0 && before != ' ' && before != '\n') continue;
            int end = i + word.length();
            Matcher m = after.matcher(text).region(end, Math.min(text.length(), end + REACH)).useTransparentBounds(true);
            if (!m.lookingAt() || after == QUOTED_WORD && !mixed(m.group(1))) continue;
            hide(m.start(1), m.end(1), CredentialName.PASSWORD);
        }
    }
}
