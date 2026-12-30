package ai.traceai.privacy;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Replaces credential-shaped words in free text, such as the message of a provider error.
 *
 * <p>The shapes are those the Python SDK replaces: provider, payment, code host, chat and cloud keys,
 * JSON web tokens, private keys and {@code Bearer} values. {@link KnownSecrets} covers credentials
 * whose value is known; this class covers those that are recognised by their form alone. A credential
 * without a recognisable form is not replaced here.</p>
 */
public final class CredentialText {
    private static final String START = "(?:(?<!\\w)|(?<=\\\\[ntr]))";
    private static final Pattern PRIVATE_KEY = Pattern.compile(
        "-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\\s\\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----");
    private static final Pattern KEY = Pattern.compile(START + "(?:"
        + "(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,256}"
        + "|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16,256}"
        + "|sk-[A-Za-z0-9]{20,256}"
        + "|gh[pousr]_[A-Za-z0-9]{36,256}"
        + "|github_pat_[A-Za-z0-9_]{20,256}"
        + "|xox[abprs]-[A-Za-z0-9-]{10,256}"
        + "|AIza[0-9A-Za-z_-]{35}"
        + "|(?:AKIA|ASIA)[0-9A-Z]{16}"
        + "|eyJ[A-Za-z0-9_-]{10,2048}\\.[A-Za-z0-9_-]{10,2048}\\.[A-Za-z0-9_-]{10,2048}"
        + ")");
    private static final Pattern BEARER = Pattern.compile(
        START + "([Bb][Ee][Aa][Rr][Ee][Rr][ \\t]+)[A-Za-z0-9._~+/=-]{16,2048}");

    private CredentialText() {
    }

    /**
     * Replaces every credential-shaped word with {@link KnownSecrets#PLACEHOLDER}.
     * @param text the text, may be null
     * @return the text with the replacements, or the same instance when there is nothing to replace
     */
    public static String replace(String text) {
        if (text == null || text.isEmpty()) return text;
        String result = replaceAll(PRIVATE_KEY, text, KnownSecrets.PLACEHOLDER);
        result = replaceAll(KEY, result, KnownSecrets.PLACEHOLDER);
        return replaceAll(BEARER, result, "$1" + KnownSecrets.PLACEHOLDER);
    }

    private static String replaceAll(Pattern pattern, String text, String replacement) {
        Matcher matcher = pattern.matcher(text);
        return matcher.find() ? matcher.replaceAll(replacement) : text;
    }
}
