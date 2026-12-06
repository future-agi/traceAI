package ai.traceai.auto;

import java.util.*;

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
        environment.forEach((name, value) -> { if (environmentCredential(name)) register(value); });
        if (config != null) config.credentialValues.forEach(this::register);
    }
    static boolean environmentCredential(String name) { return PrivacyCatalog.INSTANCE.credentialName(name, true); }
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
        private boolean withinScanBudget(int length) {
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
        String scrub(String text) {
            if (!withinScanBudget(text.length())) return "<redacted>";
            for (Secret secret : secrets) text = secret.replace(text);
            return text;
        }
        /** Known secrets in a URL value the catalog framed: the spans the catalog recorded move with each replacement (a span a secret
         *  overlaps is dropped). False when the value is too large to scan, and the whole value becomes the placeholder. */
        boolean scrub(PrivacyCatalog.Framed framed) {
            if (!withinScanBudget(framed.text.length())) return false;
            for (Secret secret : secrets) PrivacyCatalog.INSTANCE.replaceRuns(framed, secret.runs(framed.text.toString()));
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
        /** A raw pass consumes each hit. In an escaped view keep the matched suffix to find overlaps. */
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
