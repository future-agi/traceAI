package ai.traceai.privacy;

import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.StandardCharsets;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The address of an MCP server as it is recorded, by the same rule as in the TypeScript, Python and Go packages: the host, an
 * ordinary path, versions, dates and UUIDs stay; user name and password, the values of the query and the parts of the path that
 * look like a key show {@code <redacted>}.
 */
final class ServerAddress {
    private static final String MARKER = KnownSecrets.PLACEHOLDER;
    /** Scheme, host with the user part, path, query, fragment. */
    private static final Pattern ADDRESS = Pattern.compile("((?:[a-z][a-z0-9+.-]*+:)?[/\\\\]*+)([^/\\\\?#]*+)([^?#]*+)(\\?[^#]*+)?(#.*+)?",
        Pattern.CASE_INSENSITIVE | Pattern.DOTALL);
    private static final Pattern PART = Pattern.compile("[^/\\\\]++");
    private static final Pattern UUID = Pattern.compile("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", Pattern.CASE_INSENSITIVE);
    private static final Pattern KEY_SHAPE = Pattern.compile("\\bsk-[A-Za-z0-9_-]{20,}+|\\b(?:AKIA|ASIA)[A-Z0-9]{16}\\b|"
        + "\\beyJ[A-Za-z0-9_-]{8,}+\\.[A-Za-z0-9_-]{8,}+\\.[A-Za-z0-9_-]{8,}+|(?i:\\b(?:Bearer|Basic)\\s++[A-Za-z0-9+/_=-]{8,}+)");
    private static final Pattern SEPARATORS = Pattern.compile("[^A-Za-z0-9]+");
    /** Numbers, versions and the parts of a date with a time say nothing either way. */
    private static final Pattern NUMBER_OR_DATE = Pattern.compile("v?[0-9]*+|[0-9]{2,8}T[0-9]{2,6}Z?|[0-9]{2,6}Z", Pattern.CASE_INSENSITIVE);
    /** Letters in the ordinary case; four of them or more when digits follow. */
    private static final Pattern WORD = Pattern.compile("[A-Z]?[a-z]{2,}+|(?=[A-Za-z]{4})[A-Z]?[a-z]++(?:[A-Z][a-z]++)*+[0-9]{0,8}");
    private static final Pattern NO_WORD = Pattern.compile("[bcdfghjklmnpqrstvwxz]{5}", Pattern.CASE_INSENSITIVE);
    private static final Pattern ABBREVIATION = Pattern.compile("[A-Z]{1,8}");

    private ServerAddress() {
    }

    static String withoutCredentials(String address) {
        Matcher m = ADDRESS.matcher(address);
        if (!m.matches()) return MARKER;
        String scheme = m.group(1), authority = m.group(2);
        String host = authority.substring(authority.lastIndexOf('@') + 1);
        String user = host.length() == authority.length() ? "" : MARKER + "@";
        // Without two slashes there is no host: localhost:3000/mcp, or a path alone.
        int slashes = scheme.length() - scheme.replaceAll("[/\\\\]+$", "").length();
        return scheme + user + (slashes < 2 ? parts(host) : host) + parts(m.group(3)) + pairs(m.group(4)) + pairs(m.group(5));
    }

    private static String parts(String path) {
        return PART.matcher(path).replaceAll(part -> Matcher.quoteReplacement(looksLikeKey(part.group()) ? MARKER : part.group()));
    }

    /** A query or a fragment with its first character: names and empty values stay. */
    private static String pairs(String query) {
        if (query == null) return "";
        StringBuilder out = new StringBuilder(query.length()).append(query.charAt(0));
        String[] pairs = query.substring(1).split("&", -1);
        for (int i = 0; i < pairs.length; i++) {
            int equals = pairs[i].indexOf('=');
            String name = equals < 0 ? pairs[i] : pairs[i].substring(0, equals);
            String value = equals < 0 ? "" : pairs[i].substring(equals + 1);
            out.append(i == 0 ? "" : "&").append(looksLikeKey(name) ? MARKER : name).append(equals < 0 ? "" : "=")
                .append(value.replace("=", "").isEmpty() ? "" : MARKER);
        }
        return out.toString();
    }

    /** A known shape, or 16 or more characters with a letter, a digit and 8 different ones that are no name and no UUID. */
    private static boolean looksLikeKey(String part) {
        String text = decoded(part);
        if (text.equals(MARKER)) return false;
        if (KEY_SHAPE.matcher(text).find()) return true;
        boolean letter = text.chars().anyMatch(c -> c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z');
        boolean digit = text.chars().anyMatch(c -> c >= '0' && c <= '9');
        return text.length() >= 16 && letter && digit && text.chars().distinct().limit(8).count() == 8
            && !UUID.matcher(text).matches() && !readableName(text);
    }

    /** Words, numbers, dates and versions, such as {@code my-company-mcp-server-v2}, and not a random text with separators in it. */
    private static boolean readableName(String text) {
        int words = 0, other = 0;
        for (String piece : SEPARATORS.split(text)) {
            if (NUMBER_OR_DATE.matcher(piece).matches()) continue;
            if (piece.length() > 200) return false; // no word is that long
            if (WORD.matcher(piece).matches() && !NO_WORD.matcher(piece).find()) words += piece.length();
            else if (ABBREVIATION.matcher(piece).matches()) other = Math.max(other, 1);
            else if (piece.length() >= 8) return false;
            else other += piece.length();
        }
        return words > other || other == 0;
    }

    /** Percent-decodes as UTF-8; the text as written when an escape is not valid. */
    private static String decoded(String part) {
        if (part.indexOf('%') < 0) return part;
        byte[] in = part.getBytes(StandardCharsets.UTF_8), out = new byte[in.length];
        int length = 0;
        for (int i = 0; i < in.length; i++) {
            if (in[i] != '%') { out[length++] = in[i]; continue; }
            int high = i + 2 < in.length ? Character.digit(in[i + 1], 16) : -1, low = high < 0 ? -1 : Character.digit(in[i + 2], 16);
            if (low < 0) return part;
            out[length++] = (byte) (high * 16 + low);
            i += 2;
        }
        try { return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(out, 0, length)).toString(); }
        catch (CharacterCodingException notText) { return part; }
    }
}
