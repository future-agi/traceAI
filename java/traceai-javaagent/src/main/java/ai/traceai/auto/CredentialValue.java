package ai.traceai.auto;

import static ai.traceai.auto.CredentialName.alnum;
import static ai.traceai.auto.CredentialName.digit;
import static ai.traceai.auto.CredentialName.digits;
import static ai.traceai.auto.CredentialName.letter;
import static ai.traceai.auto.CredentialName.lower;
import static ai.traceai.auto.CredentialName.upper;
import static ai.traceai.auto.CredentialName.words;

import ai.traceai.auto.CredentialName.Kind;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** What a value looks like: a credential, or a word, a label, a path, a template or a piece of code that only names one. */
final class CredentialValue {
    private CredentialValue() {}

    /** Longer words are never a template, a path or code; this also bounds the regular expressions that read them. */
    static final int LONGEST_NAME = 1024;
    private static final String SENTENCE_END = ".,;:!?";

    static final Set<String> SENTENCE = words("sentence"), ROOTS = words("roots"), NOUNS = words("nouns"), PASSWORD_WORDS = words("password_words"), PLAIN = words("plain"),
        FIXED = union(words("states"), words("types")), FIXED_OR_PASSWORD = union(FIXED, PASSWORD_WORDS), FLAG_WORDS = words("flag_words"), PLAIN_OR_FLAG = union(PLAIN, FLAG_WORDS);
    private static final Set<String> ALGORITHMS = words("algorithms"), KEY_DUMMY = words("key_dummy"), RULES = union(FIXED, Set.of("bail", "confirmed", "min", "max")),
        SECRET_NOUNS = Set.of("password", "passwd", "secret", "token", "key", "credentials", "apikey", "pwd");

    static Set<String> union(Set<String> a, Set<String> b) { Set<String> out = new HashSet<>(a); out.addAll(b); return Set.copyOf(out); }
    /** As Python reads it: a dot is everything but a line feed. */
    static Pattern pattern(String regex) { return Pattern.compile(regex, Pattern.UNIX_LINES); }
    static Pattern anyCase(String regex) { return Pattern.compile(regex, Pattern.UNIX_LINES | Pattern.CASE_INSENSITIVE); }
    static boolean matches(Pattern pattern, String text) { return pattern.matcher(text).matches(); }
    static boolean starts(Pattern pattern, String text) { return pattern.matcher(text).lookingAt(); }

    static String strip(String text, String chars) {
        int start = 0;
        while (start < text.length() && chars.indexOf(text.charAt(start)) >= 0) start++;
        return trimEnd(text.substring(start), chars);
    }
    static String trimEnd(String text, String chars) {
        int end = text.length();
        while (end > 0 && chars.indexOf(text.charAt(end - 1)) >= 0) end--;
        return text.substring(0, end);
    }
    static String trimEnd(String text) { return trimEnd(text, SENTENCE_END); }
    private static boolean any(String text, java.util.function.IntPredicate test) {
        for (int i = 0; i < text.length(); i++) if (test.test(text.charAt(i))) return true;
        return false;
    }
    static List<String> split(String text) {
        List<String> out = new ArrayList<>();
        int start = -1;
        for (int i = 0; i <= text.length(); i++) {
            boolean gap = i == text.length() || CredentialPairs.pySpace(text.charAt(i));
            if (gap && start >= 0) { out.add(text.substring(start, i)); start = -1; }
            if (!gap && start < 0) start = i;
        }
        return out;
    }
    /** The runs of letters and digits in a text. */
    private static List<String> runs(String text) {
        List<String> out = new ArrayList<>();
        int start = -1;
        for (int i = 0; i <= text.length(); i++) {
            boolean inside = i < text.length() && alnum(text.charAt(i));
            if (!inside && start >= 0) { out.add(text.substring(start, i)); start = -1; }
            if (inside && start < 0) start = i;
        }
        return out;
    }

    // Values that look like a credential

    static final Pattern UUID = pattern("[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"), BASE64 = pattern("[A-Za-z0-9+/]{8,}={1,2}");
    private static final Pattern MAIL = pattern("[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}"), HASH = pattern("sha(?:1|256|384|512)[:-]"), VOWEL_WORD = pattern("[A-Za-z][a-z]{2,}"),
        WITH = pattern("(?:SHA|MD)[0-9]+with"), HEXADECIMAL = pattern("[0-9a-f-]+|[0-9A-F-]+"), SESSION_ID = pattern("session[_-]?id$"),
        JOINED_WORDS = pattern("[A-Za-z]+(?:[-_./:][A-Za-z0-9.]+)+"), CAPITAL_WORDS = pattern("[A-Za-z][a-z]{2,}(?:[A-Z][a-z]{2,})+[0-9]{0,4}|[A-Z][a-z]{3,}[0-9]{1,4}"),
        DAY= pattern("[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?(?![0-9A-Za-z-])|[0-9]{4}-[0-9]{2}-[0-9]{2}T"),
        AMOUNT = pattern("[0-9]+(?:[.,][0-9]+)*(?:%|ms|s|m|h|d|x|px|kb|mb|gb|min|sec|chars)?"), DAY_AT_END = pattern("[-/_.][0-9]{4}-[0-9]{2}-[0-9]{2}$");
    private static final String SYMBOLS = "!@#$%^&*";

    private static boolean joint(char a, char b) { return letter(a) && digit(b) || digit(a) && letter(b); }
    /** Neighbours letter-digit, digit-letter and small-capital: random text has many, words have few. */
    private static int changes(String v) {
        int n = 0;
        for (int i = 1; i < v.length(); i++) if (joint(v.charAt(i - 1), v.charAt(i)) || lower(v.charAt(i - 1)) && upper(v.charAt(i))) n++;
        return n;
    }
    private static boolean symbolInside(String v) {
        for (int i = 1; i < v.length() - 1; i++) if (SYMBOLS.indexOf(v.charAt(i)) >= 0) return true;
        return false;
    }
    private static boolean printable(String v) { return !v.isEmpty() && !any(v, c -> c < '!' || c > '~'); }
    private static boolean fileEnd(String v) {
        int slash = v.lastIndexOf('/'), dot = v.lastIndexOf('.');
        return slash >= 0 && dot > slash && v.length() - dot >= 2 && v.length() - dot <= 6 && letter(v.charAt(dot + 1)) && !any(v.substring(dot + 1), c -> !alnum((char)c));
    }
    private static boolean mail(String v) { return v.indexOf('@') > 0 && matches(MAIL, v); }
    /** Whether this one word is a credential by its look alone: a known shape, or letters and digits mixed as no name mixes them. */
    static boolean token(String v) {
        v = trimEnd(v);
        if (v.length() < 8 || !printable(v)) return false;
        if (CredentialShape.is(v)) return true;
        if (v.startsWith("./") || v.startsWith("~/") || v.startsWith("http://") || v.startsWith("https://") || fileEnd(v) || mail(v)) return false;
        for (String run : runs(v)) if (run.length() >= 16 && any(run, c -> digit((char)c)) && any(run, c -> letter((char)c)) && changes(run) * 5 >= run.length()) return true;
        if (!any(v, c -> lower((char)c)) || !any(v, c -> upper((char)c)) || !any(v, c -> digit((char)c))) return false;
        if (v.length() >= 20 && !any(v, c -> !alnum((char)c) && "+/=_-".indexOf(c) < 0) && changes(v) * 4 >= v.length()) return true;
        return v.length() <= 64 && symbolInside(v) && changes(v) >= 3;
    }
    /** A hash with a word, a path or a prefix in front, or a 0x number: it names a thing. */
    private static boolean digest(String v) {
        if (v.startsWith("0x") || v.startsWith("0X") || starts(HASH, v)) return true;
        List<String> runs = runs(v);
        String longest = "";
        for (String run : runs) if (run.length() > longest.length()) longest = run;
        if (longest.length() < 16 || !matches(HEXADECIMAL, longest)) return false;
        for (String run : runs) if (!run.equals(longest) && run.length() > 1 && !any(run, c -> !letter((char)c))) return true;
        return false;
    }
    /** A name built of words, such as iPhone15ProMax256GB: half of its characters stand in words with a vowel. */
    private static boolean wordy(String v) {
        int inWords = 0;
        for (Matcher m = VOWEL_WORD.matcher(v); m.find();) if (any(m.group(), c -> "aeiouyAEIOUY".indexOf(c) >= 0)) inWords += m.end() - m.start();
        return inWords * 2 >= v.chars().filter(c -> alnum((char)c)).count() || starts(WITH, v);
    }
    static boolean randomToken(String v) { return token(v) && !digest(v) && !wordy(v); }
    static boolean date(String v) {
        if (v.isEmpty() || v.length() > LONGEST_NAME || !digit(v.charAt(0)) && v.indexOf('-') < 0) return false;
        return starts(DAY, v) || !digits(v) && matches(AMOUNT, lower(v)) || DAY_AT_END.matcher(v).find();
    }
    /** For names such as key, session or signature: a known shape, or a random token. A session and a key with a kind may be a plain hexadecimal id. */
    static boolean ambiguous(String v, CredentialName name) {
        v = trimEnd(v);
        if (CredentialShape.is(v)) return true;
        if (!randomToken(v) || date(v)) return false;
        if (matches(HEXADECIMAL, v) && (name.owner || name.last.equals("session") || SESSION_ID.matcher(lower(name.name)).find())) return false;
        if (name.last.equals("pass") || name.last.equals("pin")) return true;
        for (String run : runs(v)) if (run.length() >= 16) return true;
        return v.length() >= 20 && !any(v, c -> SYMBOLS.indexOf(c) >= 0);
    }
    /** For names such as token or secret: a UUID, or 8 or more letters and digits mixed. Symbols count only when nothing separates the
     *  value from its name ({@code tight}), or in quotes. */
    static boolean weak(String v, boolean tight) {
        if (v.endsWith("...")) return false;
        v = trimEnd(v);
        if (matches(UUID, v) || randomToken(v)) return true;
        if (v.length() < 8 || !printable(v) || date(v) || mail(v) || v.startsWith("0x") || any(v, c -> "()[]{}<>\"'`$".indexOf(c) >= 0)) return false;
        if (v.length() >= 20 && !any(v, c -> !lower((char)c)) || v.length() >= 24 && digits(v)) return true;
        boolean mix = false;
        for (int i = 1; i < v.length() && !mix; i++) mix = joint(v.charAt(i - 1), v.charAt(i));
        if (!mix) return false;
        if (v.length() > LONGEST_NAME) return true;
        if (matches(CAPITAL_WORDS, v) && wordy(v)) return false;
        return !any(v, c -> !alnum((char)c)) || matches(BASE64, v) || tight && !matches(JOINED_WORDS, v);
    }
    private static boolean anyLetter(char c) { return letter(c) || c > '~'; }
    private static final Pattern MARKED = pattern("[@&*]|[A-Z]&[A-Z]");
    /** For clear names: hunter2, p@ssword. Letters are ASCII, Latin and Cyrillic. */
    static boolean mixed(String v) {
        v = trimEnd(v);
        if (v.length() < 5 || !any(v, c -> letter((char)c)) || any(v, c -> !(c >= '!' && c <= '~' || c >= '\u00c0' && c <= '\u04ff')) || ALGORITHMS.contains(lower(v)) || date(v)) return false;
        for (int i = 1; i < v.length(); i++) {
            char a = v.charAt(i - 1), b = v.charAt(i);
            if (anyLetter(a) && digit(b) || digit(a) && anyLetter(b)) return v.length() >= 6;
        }
        return token(v) || matches(UUID, v) || v.length() >= 6 && symbolInside(v) && !mail(v) && !starts(MARKED, v);
    }

    // Values that hold nothing secret

    private static final Pattern TEMPLATE = pattern("\\$\\{([^{}]*)\\}|\\$\\([^()]*\\)?|\\$\\{?[A-Za-z_][A-Za-z0-9_]*(?:(?:->|::)[A-Za-z0-9_]+|\\[[^\\]]*\\]?|:[A-Za-z_][A-Za-z0-9_]*)*\\}?|\\$[0-9]"
        + "|\\{\\{[^{}]*\\}\\}|\\{[A-Za-z_][A-Za-z0-9_.]*(?:\\[[^\\]]*\\]|\\([^()]*\\))?(?:![rsa])?(?::[^{}]{0,12})?\\}|#\\{[^{}]*\\}|\\\\\\([^()]*\\)|%\\([^()]*\\)s?|%[A-Za-z_][A-Za-z0-9_.:()]*%"
        + "|%[a-z](?![A-Za-z0-9])|%[0-9](?![A-Za-z0-9])|@[A-Za-z_][A-Za-z0-9_.]*@|<%[^%]*%>");
    private static final Pattern DEFAULT = pattern("\\$\\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}]+)\\}"), PLACE = pattern("<[^<>]*>|\\{[^{}]*\\}|\\[[^\\[\\]]*\\]|\\([^()]*\\)"),
        TOOL_WORD = pattern("\\^[A-Z]+\\^?|(?:FILE|PASS|FUZZ|USER|KEY|VALUE|STRING)[0-9]?");
    /** Only a template: nothing but its frame is left when the variables are taken out. ${NAME:-word} holds a value. */
    static boolean template(String v) {
        if (v.length() > 1 && v.charAt(0) == '`') return true;
        if (v.length() > LONGEST_NAME || !any(v, c -> "$%{\\@<".indexOf(c) >= 0) || !TEMPLATE.matcher(v).find()) return false;
        Matcher d = DEFAULT.matcher(v);
        if (d.find() && d.group(1).length() > 3 && !PLAIN.contains(lower(d.group(1))) && "?+".indexOf(d.group(1).charAt(0)) < 0) return false;
        return TEMPLATE.matcher(v).replaceAll("").chars().filter(c -> alnum((char)c)).count() < 4;
    }
    /** One thing between a pair of brackets: {@code <your key>}. */
    static boolean bracketed(String v) { return matches(PLACE, v); }
    private static boolean only(String v, String chars) { return !any(v, c -> chars.indexOf(c) < 0); }
    /** Nothing secret can be read here: empty, a word of {@code words}, a template, a mask, the name of an algorithm. */
    static boolean placeholder(String v, Set<String> words) {
        String t = strip(v, " \t");
        if (t.endsWith("...") && t.length() < 12) return true;
        t = trimEnd(t);
        String low = lower(t);
        if (t.codePointCount(0, t.length()) < 2 || words.contains(low) || ALGORITHMS.contains(low) || startsWithAny(low, "enc[", "!vault", "!secret", "!ref", "!env", "!sub") || template(t)) return true;
        if (bracketed(t)) {
            String inner = t.substring(1, t.length() - 1);
            return !mixed(inner) || !CredentialName.of(inner).is(Kind.NONE) || template(inner);
        }
        if (t.length() <= 3 && only(t, "|>-+?!/.\\*") || only(t, "\u2022\u2026*.") || "*xX.-_#".indexOf(t.charAt(0)) >= 0 && only(t, t.substring(0, 1))) return true;
        return matches(TOOL_WORD, t) || t.startsWith("/^") || startsWithAny(low, "your-", "your_", "your ", "my-api-key", "enter ", "insert ");
    }
    static boolean startsWithAny(String text, String... starts) {
        for (String start : starts) if (text.startsWith(start)) return true;
        return false;
    }

    private static final Pattern NAME_ONLY = pattern("[A-Za-z_./:@ -]+");
    /** db-password, RESET_PASSWORD, auth/resetPassword: the name of a secret, not the secret. */
    static boolean namesASecret(String v) {
        v = trimEnd(v, ",;)!.");
        if (!matches(NAME_ONLY, v)) return false;
        List<String> seg = CredentialName.segments(v);
        return seg.size() > 1 && seg.stream().anyMatch(SECRET_NOUNS::contains);
    }
    private static final Pattern VAULT = pattern("(?:file|vault|op|env|arn|ref\\+[a-z0-9]+|awssm|gcpsm|keyvault|doppler|secretsmanager|ssm):[A-Za-z/_]"), PATH_SIGNS = pattern("[A-Za-z0-9_.,:$~@%+\\\\/{}-]+"),
        PATH_START = pattern("(?:~|\\.\\.?)[/\\\\]|[A-Za-z]:[/\\\\][A-Za-z_]|\\$[A-Za-z_{][A-Za-z0-9_}]*[/\\\\]"), ABSOLUTE = pattern("/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?"),
        RELATIVE = pattern("[a-z_][a-z0-9_-]*(?:/[a-z_][a-z0-9_.-]*){2,}|[A-Za-z0-9_./-]+\\.(?:pem|key|crt|cer|p12|pfx|jks|pub|ppk|txt|json|gpg)");
    /** A file or folder, or the address of a secret in a vault. */
    static boolean path(String v) {
        if (v.indexOf(':') > 0 && starts(VAULT, v)) return true;
        if (v.length() > LONGEST_NAME || !any(v, c -> c == '/' || c == '\\' || c == '.')) return false;
        return (starts(PATH_START, v) || matches(ABSOLUTE, v) || matches(RELATIVE, v)) && matches(PATH_SIGNS, v) && !token(v.substring(v.lastIndexOf('/') + 1)) && !token(v);
    }
    static boolean folder(String v) { return startsWithAny(v, "/", "~", ".") || v.indexOf('/') >= 0 || v.indexOf('\\') >= 0 || path(v); }

    static final String IDENTIFIER = "[A-Za-z_$][A-Za-z0-9_$]*";
    private static final Pattern POINTER = pattern("[&*]'?[A-Za-z_]"), GENERIC_TYPE = pattern("[A-Za-z_][A-Za-z0-9_.]*(?:\\[[A-Za-z_(\\[]|<[A-Z a-z])"),
        TYPE = pattern("(?:Uint|Int|Float|BigInt|Utf)[0-9]+(?:Array|String)?$|" + IDENTIFIER + "\\?$"), DOTTED = pattern(IDENTIFIER + "(?:(?:\\.|\\?\\.|->|::|!\\.|\\?->)" + IDENTIFIER + ")*"),
        JOINT = pattern("\\?\\.|!\\.|\\?->|->|::|\\."), INDEX = pattern("[\"':$A-Za-z_-]|[0-9]{1,3}\\]"), OR_NOTHING = pattern("[ ]*[|][ ]*(?:undefined|null|None|string|str)(?![A-Za-z0-9_])");
    /** Code that names a value instead of holding it: a call, an index, a dotted path, a type. {@code word} stands in {@code text} at
     *  {@code at}; the code after it is read up to {@code end}. */
    static boolean reference(String word, String text, int at, int end, String name) {
        String v = trimEnd(word, ",;)!?");
        if (v.isEmpty()) return false;
        if (starts(POINTER, v)) return true;
        char first = v.charAt(0);
        if ((letter(first) || first == '_') && GENERIC_TYPE.matcher(text).region(at, end).lookingAt() || starts(TYPE, v)) return true;
        if (v.length() > LONGEST_NAME) return false;
        Matcher m = DOTTED.matcher(v);
        if (!m.lookingAt()) return false;
        int after = Math.min(end, at + m.end());
        if (after < end) {
            char next = text.charAt(after);
            if (next == '(' || next == '`' || next == '[' && INDEX.matcher(text).region(after + 1, end).lookingAt()) return true;
        }
        if (m.end() != v.length()) return false;
        if (OR_NOTHING.matcher(text).region(after, end).lookingAt()) return true;
        List<String> names = CredentialName.components(name);
        String folded = PrivacyCatalog.normalize(v);
        if (folded.equals(names.isEmpty() ? "" : PrivacyCatalog.normalize(names.get(names.size() - 1))) || folded.equals(PrivacyCatalog.normalize(name)) || namesASecret(v)) return true;
        String[] parts = JOINT.split(v);
        return parts.length > 1 && (!any(v, c -> digit((char)c)) || ROOTS.contains(parts[0]) || CredentialName.of(parts[parts.length - 1]).clearOrSecret());
    }
    static boolean reference(String word, String name) { return reference(word, word, 0, word.length(), name); }

    private static final Pattern DURATION = pattern("[0-9]+[a-z]{1,5}"), RULE_LIST = pattern("[a-z_]+(?::[^|]*)?(?:[|][a-z_]+(?::[^|]*)?)+");
    /** Text for a person: more than one word, and it ends like a sentence, has a small word of a sentence, or names the password. */
    static boolean label(String v) {
        if (any(v, c -> c > '\u04ff' && !CredentialShape.space((char)c))) return true;
        List<String> words = split(v);
        if (words.size() < 2) return false;
        for (String w : words) if (mixed(w) && !matches(DURATION, w)) return false;
        String last = words.get(words.size() - 1);
        if (".?\u3002\uff1f".indexOf(last.charAt(last.length() - 1)) >= 0) return true;
        boolean plain = true;
        for (String w : words) {
            String low = strip(lower(w), ".,;:!?\u00bf\u00a1\"'()");
            if (SENTENCE.contains(low) || PASSWORD_WORDS.contains(low)) return true;
            plain &= PLAIN.contains(low);
        }
        return plain;
    }
    /** required|min:8 */
    private static boolean rules(String v) {
        if (v.indexOf('|') < 0 || v.length() > LONGEST_NAME || !matches(RULE_LIST, v)) return false;
        return RULES.contains(lower(v.split("[|:]", 2)[0]));
    }
    static boolean keyDummy(String v, CredentialName name) {
        return (name.last.equals("key") || name.last.equals("apikey") || name.last.equals("token")) && KEY_DUMMY.contains(lower(v));
    }
    static boolean pin(String v, CredentialName name) {
        v = trimEnd(strip(v, " \t"));
        return name.owner && v.length() >= 4 && v.length() <= 8 && digits(v);
    }
    private static final Pattern FRACTION = pattern("[0-9]+[.,/][0-9]+");
    /** A count or a score under the name pass. */
    static boolean passNumber(String v) { return digits(v) && v.length() < 6 || matches(FRACTION, v); }

    /** Whether a value in quotes, a JSON string under a name the published rule does not know, or an attribute is hidden. */
    static boolean hidden(String v, CredentialName name) {
        switch (name.kind) {
            case PIN: return pin(v, name) || ambiguous(v, name);
            case SECRET: return weak(v, true);
            case CLEAR: break;
            default: return ambiguous(v, name);
        }
        if (keyDummy(v, name) || placeholder(v, FIXED_OR_PASSWORD) || label(v) || rules(v) || path(v) || namesASecret(v) || date(v) && !digits(v)) return false;
        if (name.last.equals("pwd") && folder(v)) return false;
        if (name.last.equals("pass") && (passNumber(v) || !name.upper && split(v).size() > 1)) return false;
        return !digits(v) || v.length() >= 3 && (!name.plural || name.last.equals("passcode"));
    }
}
