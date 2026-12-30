package ai.traceai.auto;

import java.util.*;
import java.util.regex.Pattern;

/** Process-wide registry. Writers touch LRU order; exporters read one immutable snapshot. */
final class KnownSecrets {
    static final KnownSecrets PROCESS = new KnownSecrets();
    private static final int MAX_VALUES = 1024, MAX_CHARACTERS = 4 * 1024 * 1024;
    private final LinkedHashMap<String, Boolean> values = new LinkedHashMap<>(16, .75f, true);
    private int characters;
    private boolean unavailable;
    private volatile Snapshot cached = new Snapshot(List.of(), false);

    synchronized void register(String value) {
        if (value == null || value.length() < 8) return;
        if (value.length() > MAX_CHARACTERS) { unavailable = true; cached = null; return; }
        if (values.put(value, Boolean.TRUE) != null) return; // Refresh observation recency, not export recency.
        characters += value.length();
        while (values.size() > MAX_VALUES || characters > MAX_CHARACTERS) {
            var iterator = values.keySet().iterator(); String oldest = iterator.next();
            characters -= oldest.length(); iterator.remove();
        }
        cached = null;
    }
    synchronized void failClosed() { unavailable = true; cached = null; }
    Snapshot snapshot() {
        Snapshot snapshot = cached;
        return snapshot == null ? compile() : snapshot;
    }
    private synchronized Snapshot compile() {
        // Longest first, and secrets of one length in a fixed order (as the shared reference sorts them), so the export of two
        // overlapping secrets of one length does not depend on the order they were registered in.
        if (cached == null) cached = new Snapshot(values.keySet().stream().sorted(Comparator.comparingInt(String::length).reversed().thenComparing(Comparator.naturalOrder())).map(Secret::new).toList(), unavailable);
        return cached;
    }
    void seed(AutoConfig config, Map<String, String> environment) {
        environment.forEach((name, value) -> { if (secretVariable(name, value)) register(value); });
        if (config != null) config.credentialValues.forEach(this::register);
    }
    private static final Pattern ABSOLUTE_PATH = Pattern.compile("(?:[\\\\/]|[A-Za-z]:[\\\\/])");
    /** A setting, whatever its name: a switch, the kind of environment, this machine, or a web address without user, path and query. */
    private static final Pattern PLAIN_VALUE = Pattern.compile("(?i)production|development|disabled|required|optional|undefined"
        + "|(?:localhost|127\\.0\\.0\\.1)(?::\\d+)?|https?://[^\\s/\\\\?#@]+/?");
    /** A variable that names a file or folder, when it holds an absolute path: SSH_AUTH_SOCK, SSL_KEY_FILE. */
    private static final Pattern PLACE_NAME = Pattern.compile("(?i)(?:_(?:sock|socket|file|dir|directory|folder)|^google_application_credentials)$");
    /** Ordinary words with a credential pattern in them; the rest of the name decides (MONKEY_API_KEY is a secret). */
    private static final Pattern ORDINARY_WORD = Pattern.compile("(?i)(?<![a-z0-9])(?:keyboard|monkey|keywords?|tokenizers?|authors?|xauthority)(?![a-z0-9])");
    static boolean secretVariable(String name, String value) {
        if (PLAIN_VALUE.matcher(value).matches() || PLACE_NAME.matcher(name).find() && ABSOLUTE_PATH.matcher(value).lookingAt()) return false;
        return PrivacyCatalog.INSTANCE.credentialName(ORDINARY_WORD.matcher(name).replaceAll(""), true);
    }
    static void observe(Map<String, String> headers, String url) {
        PROCESS.observeRequest(headers, url);
    }
    void observeRequest(Map<String, String> headers, String url) {
        try { observeChecked(headers, url); } catch (Throwable ignored) { failClosed(); }
    }
    private void observeChecked(Map<String, String> headers, String url) {
        headers.forEach((name, value) -> {
            if (!PrivacyCatalog.INSTANCE.credentialName(name)) return;
            if (value == null) return;
            int start = 0;
            for (int i = 0; i <= value.length(); i++) if (i == value.length() || value.charAt(i) == '\n') {
                String entry = value.substring(start, i).trim(); start = i + 1;
                register(entry);
                if (PrivacyCatalog.leaf(name).endsWith("authorization")) {
                    String token = CredentialPairs.afterFirstWord(entry);
                    if (token != null) register(token);
                }
            }
        });
        if (url == null) return;
        int hash = url.indexOf('#'); String target = hash < 0 ? url : url.substring(0, hash);
        int question = target.indexOf('?'); if (question < 0) return;
        for (var pair : PrivacyCatalog.queryPairs(target.substring(question + 1)))
            if (!pair.equals().isEmpty() && PrivacyCatalog.INSTANCE.queryName(pair.decodedName())) register(pair.decodedValue());
    }
    void observeBody(Object value) {
        try { observeBody(value, "", 0, new int[]{8192}); } catch (Throwable ignored) { failClosed(); }
    }
    private void observeBody(Object value, String path, int depth, int[] remaining) {
        // An unseen suffix may contain a credential echoed by any later span. Budget
        // exhaustion is a privacy failure, not a successful partial observation.
        if (depth > 32 || --remaining[0] < 0) throw new IllegalStateException("Credential observation budget exceeded");
        // Called only on the agent's parsed JSON/multipart data, never SDK/application objects.
        if (value instanceof Map<?, ?> map) for (var entry : map.entrySet()) {
            if (entry.getKey() instanceof String name) observeBody(entry.getValue(), path.isEmpty() ? name : path + "." + name, depth + 1, remaining);
        } else if (value instanceof List<?> list) for (Object item : list) {
            observeBody(item, path, depth + 1, remaining);
        } else if (value instanceof String text && PrivacyCatalog.INSTANCE.credentialName(path)) {
            register(text);
            if (PrivacyCatalog.leaf(path).endsWith("authorization")) {
                String token = CredentialPairs.afterFirstWord(text);
                if (token != null) register(token);
            }
        }
    }
    record Snapshot(List<Secret> secrets, boolean unavailable) {
        /** The length of the longest registered secret, 0 when none. */
        int longest() { return secrets.isEmpty() ? 0 : secrets.get(0).value.length(); }
        /** How many characters at the end of {@code text} could be the start of a registered secret that continues past the end. */
        int trailingPartial(String text) {
            int best = 0;
            for (Secret secret : secrets) {
                int n = secret.value.length(), j = 0;
                for (int i = Math.max(0, text.length() - (n - 1)); i < text.length(); i++) {
                    while (j > 0 && text.charAt(i) != secret.value.charAt(j)) j = secret.prefix[j - 1];
                    if (text.charAt(i) == secret.value.charAt(j)) j++;
                }
                best = Math.max(best, j);
            }
            return best;
        }
        boolean withinScanBudget(int length) {
            if (unavailable) throw new IllegalStateException("Privacy registry unavailable");
            return (long)length * (secrets.size() + 1) <= 16 * 1024 * 1024;
        }
        void requireScanBudget(int length) {
            if (!withinScanBudget(length)) throw new IllegalStateException("Privacy registry scan budget");
        }
        void rawMatches(String text, Hit hit) {
            requireScanBudget(text.length());
            for (Secret secret : secrets) secret.matches(text, null, hit);
        }
        void escapedMatches(String view, BitSet boundaries, Hit hit) {
            requireScanBudget(view.length());
            for (Secret secret : secrets) if (!secret.value.equals(CredentialPairs.REDACTED)) secret.matches(view, boundaries, hit);
        }
        /** Every-position mode of the raw read: each secret at every position of {@code text}, overlapping and self-overlapping
         *  occurrences included. An occurrence that holds a character of a placeholder already in the text (found left to right, without
         *  overlap) is not one. The caller checks the scan budget first. */
        void everyRawMatch(String text, Hit hit) {
            BitSet held = new BitSet();
            String marker = CredentialPairs.REDACTED;
            for (int found = text.indexOf(marker); found >= 0; found = text.indexOf(marker, found + marker.length()))
                held.set(found, found + marker.length());
            for (Secret secret : secrets) if (!secret.value.equals(marker)) secret.matches(text, held, hit);
        }
        /** The runs {start, end} of {@code text} that {@link #scrub(String)} replaces, by position, sorted: the secrets in snapshot order
         *  (longest first), each found left to right without overlap in every stretch of the text that holds no placeholder and no run an
         *  earlier secret took. */
        List<int[]> rawRuns(String text) {
            String marker = CredentialPairs.REDACTED;
            List<int[]> taken = new ArrayList<>(), runs = new ArrayList<>();
            for (int found = text.indexOf(marker); found >= 0; found = text.indexOf(marker, found + marker.length()))
                taken.add(new int[] {found, found + marker.length()});
            Comparator<int[]> order = Comparator.comparingInt(run -> run[0]);
            for (Secret secret : secrets) {
                if (secret.value.equals(marker)) continue;
                List<int[]> blocked = new ArrayList<>(taken);
                blocked.addAll(runs);
                blocked.sort(order);
                List<int[]> found = new ArrayList<>();
                int position = 0;
                for (int[] block : blocked) {
                    if (block[0] > position) secret.consume(text, position, block[0], found);
                    position = Math.max(position, block[1]);
                }
                secret.consume(text, position, text.length(), found);
                runs.addAll(found);
            }
            runs.sort(order);
            return runs;
        }
        String scrub(String text) {
            if (!withinScanBudget(text.length())) return "<redacted>";
            for (Secret secret : secrets) text = secret.replace(text);
            return text;
        }
        /** Known secrets in a URL value the catalog framed: the spans the catalog recorded move with each replacement (a span a secret
         *  overlaps is dropped). False when the value is too large to scan, and the whole value becomes the placeholder. */
        boolean scrub(PrivacyCatalog.Framed framed) { return scrub(framed, null); }
        /** As {@link #scrub(PrivacyCatalog.Framed)}; with {@code steps}, each secret that replaces anything is recorded as one step. */
        boolean scrub(PrivacyCatalog.Framed framed, List<EscapedSpellings.Step> steps) {
            if (!withinScanBudget(framed.text.length())) return false;
            for (Secret secret : secrets) {
                String before = framed.text.toString();
                List<int[]> runs = secret.runs(before);
                PrivacyCatalog.INSTANCE.replaceRuns(framed, runs);
                if (steps != null && !runs.isEmpty()) steps.add(new EscapedSpellings.Step(before, EscapedSpellings.placeholders(runs), framed.text.toString()));
            }
            return true;
        }
    }
    @FunctionalInterface interface Hit { void accept(int start, int end); }
    /** KMP keeps replacement linear even for long, repeated-prefix credentials. */
    private static final class Secret {
        final String value;
        final int[] prefix;
        Secret(String value) {
            this.value = value; prefix = new int[value.length()];
            for (int i = 1, j = 0; i < value.length(); i++) {
                while (j > 0 && value.charAt(i) != value.charAt(j)) j = prefix[j - 1];
                if (value.charAt(i) == value.charAt(j)) j++;
                prefix[i] = j;
            }
        }
        /** The runs {start, end} that {@link #replace} replaces. */
        List<int[]> runs(String text) {
            List<int[]> runs = new ArrayList<>();
            matches(text, null, (start, end) -> runs.add(new int[]{start, end}));
            return runs;
        }
        /** The matches {@link #replace} takes in text[from, to) (a stretch with no placeholder), left to right, each consumed. */
        void consume(String text, int from, int to, List<int[]> out) {
            for (int i = from, j = 0; i < to; i++) {
                while (j > 0 && text.charAt(i) != value.charAt(j)) j = prefix[j - 1];
                if (text.charAt(i) == value.charAt(j)) j++;
                if (j == value.length()) { out.add(new int[] {i + 1 - j, i + 1}); j = 0; }
            }
        }
        /** A raw pass consumes each hit. With boundaries (an escaped view, or the every-position raw read) keep the matched suffix to
         *  find overlaps. */
        void matches(String text, BitSet boundaries, Hit hit) {
            for (int i = 0, j = 0; i < text.length(); i++) {
                if (boundaries != null) {
                    if (boundaries.get(i)) { j = 0; continue; }
                } else if (text.startsWith(CredentialPairs.REDACTED, i)) {
                    j = 0; i += CredentialPairs.REDACTED.length() - 1; continue;
                }
                while (j > 0 && text.charAt(i) != value.charAt(j)) j = prefix[j - 1];
                if (text.charAt(i) == value.charAt(j)) j++;
                if (j == value.length()) {
                    hit.accept(i + 1 - j, i + 1);
                    j = boundaries == null ? 0 : prefix[j - 1];
                }
            }
        }
        String replace(String text) {
            StringBuilder result = null; int copied = 0;
            for (int i = 0, j = 0; i < text.length(); i++) {
                // Redaction markers are boundaries, not new credential-bearing text.
                if (text.startsWith("<redacted>", i)) { j = 0; i += "<redacted>".length() - 1; continue; }
                while (j > 0 && text.charAt(i) != value.charAt(j)) j = prefix[j - 1];
                if (text.charAt(i) == value.charAt(j)) j++;
                if (j != value.length()) continue;
                if (result == null) result = new StringBuilder();
                result.append(text, copied, i + 1 - j).append("<redacted>"); copied = i + 1; j = 0;
            }
            return result == null ? text : result.append(text, copied, text.length()).toString();
        }
    }
}
