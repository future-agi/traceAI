package ai.traceai.privacy;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Replaces credentials in free text, such as the message of a provider error: every secret known to
 * {@link KnownSecrets#process()}, the values of the usual provider key variables of the process, and
 * every word that has the form of a credential.
 *
 * <p>The forms are those the Python SDK replaces: model provider, payment, code host, chat and cloud
 * keys, JSON web tokens, private keys and {@code Bearer} values. A match takes the whole word, however
 * long it is. The time grows with the length of the text only.</p>
 */
public final class CredentialText {
    private static final String START = "(?:(?<!\\w)|(?<=\\\\[ntr]))";
    private static final Pattern PRIVATE_KEY = Pattern.compile(
        "-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\\s\\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----");
    private static final Pattern KEY = Pattern.compile(START + "(?:"
        + "(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}+"
        + "|sk-or-v\\d{1,3}-[A-Za-z0-9_-]{16,}+"
        + "|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{20,}+"
        + "|sk-[A-Za-z0-9]{20,}+"
        + "|gh[pousr]_[A-Za-z0-9]{36,}+"
        + "|github_pat_[A-Za-z0-9_]{20,}+"
        + "|xox[abprs]-[A-Za-z0-9-]{10,}+"
        + "|(?:gsk_|xai-|hf_|r8_|csk-|fw_|pplx-)[A-Za-z0-9]{20,}+"
        + "|tgp_v1_[A-Za-z0-9_-]{20,}+"
        + "|pa-[A-Za-z0-9_-]{40,}+"
        + "|AIza[0-9A-Za-z_-]{35,}+"
        + "|(?:AKIA|ASIA)[0-9A-Z]{16}(?!\\w)"
        + ")");
    private static final Pattern BEARER = Pattern.compile(
        START + "([Bb][Ee][Aa][Rr][Ee][Rr][ \\t]++)[A-Za-z0-9._~+/=-]{16,}+");
    private static final String TOKEN_START = "eyJ";
    private static final int TOKEN_PART = 10;

    private CredentialText() {
    }

    /**
     * Replaces every known secret and every credential-shaped word with {@link KnownSecrets#PLACEHOLDER}.
     * @param text the text, may be null
     * @return the text with the replacements, or the same instance when there is nothing to replace
     */
    public static String replace(String text) {
        if (text == null || text.isEmpty()) return text;
        String result = replaceKnown(text);
        result = replaceAll(PRIVATE_KEY, result, KnownSecrets.PLACEHOLDER);
        result = replaceTokens(result);
        result = replaceAll(KEY, result, KnownSecrets.PLACEHOLDER);
        return replaceAll(BEARER, result, "$1" + KnownSecrets.PLACEHOLDER);
    }

    private static String replaceKnown(String text) {
        String result = text;
        KnownSecrets.Snapshot known = KnownSecrets.process().snapshot();
        // An unavailable registry stops the export itself.
        if (!known.isEmpty() && !known.isUnavailable()) result = known.scrub(result);
        result = EnvironmentSecrets.process().replace(result);
        return result.equals(text) ? text : result;
    }

    private static String replaceAll(Pattern pattern, String text, String replacement) {
        Matcher matcher = pattern.matcher(text);
        return matcher.find() ? matcher.replaceAll(replacement) : text;
    }

    /** JSON web tokens: three parts of token characters with a dot between them. Reads each character a fixed number of times. */
    private static String replaceTokens(String text) {
        StringBuilder result = null;
        int copied = 0;
        int at = text.indexOf(TOKEN_START);
        while (at >= 0) {
            if (!startsWord(text, at)) {
                at = text.indexOf(TOKEN_START, at + TOKEN_START.length());
                continue;
            }
            int first = partEnd(text, at);
            int second = first < text.length() && text.charAt(first) == '.' ? partEnd(text, first + 1) : first;
            int third = second > first && second < text.length() && text.charAt(second) == '.'
                ? partEnd(text, second + 1) : second;
            boolean token = first - at >= TOKEN_START.length() + TOKEN_PART
                && second - first > TOKEN_PART && third - second > TOKEN_PART;
            if (token) {
                if (result == null) result = new StringBuilder(text.length());
                result.append(text, copied, at).append(KnownSecrets.PLACEHOLDER);
                copied = third;
            }
            // Every other start inside the first part would end at the same place, so none of them is read again.
            at = text.indexOf(TOKEN_START, token ? third : first);
        }
        return result == null ? text : result.append(text, copied, text.length()).toString();
    }

    private static boolean startsWord(String text, int at) {
        if (at == 0) return true;
        char before = text.charAt(at - 1);
        if (!isWord(before)) return true;
        return at > 1 && text.charAt(at - 2) == '\\' && (before == 'n' || before == 't' || before == 'r');
    }

    private static int partEnd(String text, int from) {
        int end = from;
        while (end < text.length() && (isWord(text.charAt(end)) || text.charAt(end) == '-')) end++;
        return end;
    }

    private static boolean isWord(char c) {
        return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_';
    }
}
