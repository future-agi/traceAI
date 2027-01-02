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
    private static final Pattern PATH_START = Pattern.compile("[\\\\/~.]|[A-Za-z]:[\\\\/]");
    /** A setting, whatever its name: a switch, the kind of environment, this machine, or a web address without user, path and query. */
    private static final Pattern PLAIN_VALUE = Pattern.compile("(?i)production|development|disabled|required|optional|undefined"
        + "|(?:localhost|127\\.0\\.0\\.1)(?::\\d+)?|https?://[^\\s/\\\\?#@]+/?");
    /** A variable that names a file or folder, when it holds a path: SSH_AUTH_SOCK, SSL_KEY_FILE. */
    private static final Pattern PLACE_NAME = Pattern.compile("(?i)(?:_(?:sock|socket|file|dir|directory|folder)|^google_application_credentials)$");
    /** Ordinary words with a credential pattern in them; the rest of the name decides (MONKEY_API_KEY is a secret). */
    private static final Pattern ORDINARY_WORD = Pattern.compile("(?i)(?<![a-z0-9])(?:keyboard|monkey|keywords?|tokenizers?|authors?|xauthority)(?![a-z0-9])");
    static boolean secretVariable(String name, String value) {
        if (PLAIN_VALUE.matcher(value).matches() || PLACE_NAME.matcher(name).find() && PATH_START.matcher(value).lookingAt()) return false;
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
    /** As {@link #observeBody(Object)}, for the parsed request of a library that holds it whole in memory. No body limit came before it, so
     *  all of it is read, and a value that cannot be read is left out: a closed registry would take the content of every later span. */
    void observeWhole(Object value) {
        try { observeBody(value, "", 0, null); } catch (Throwable ignored) { }
    }
    private static boolean readable(String path, String text) {
        try { PrivacyCatalog.path(path, false); return text.length() <= MAX_CHARACTERS; } catch (IllegalStateException tooDeep) { return false; }
    }
    /** {@code remaining}: how many values may still be read, or null for {@link #observeWhole}. */
    private void observeBody(Object value, String path, int depth, int[] remaining) {
        // An unseen suffix may contain a credential echoed by any later span. Budget
        // exhaustion is a privacy failure, not a successful partial observation.
        if (remaining == null) { if (value instanceof String text && !readable(path, text)) return; }
        else if (depth > 32 || --remaining[0] < 0) throw new IllegalStateException("Credential observation budget exceeded");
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
    record Snapshot(List<Secret> secrets, boolean unavailable, Index index) {
        Snapshot(List<Secret> secrets, boolean unavailable) { this(secrets, unavailable, new Index(secrets)); }
        /** The length of the longest registered secret, 0 when none. */
        int longest() { return secrets.isEmpty() ? 0 : secrets.get(0).value.length(); }
        /** How many characters at the end of {@code text} could be the start of a registered secret that continues past the end. */
        int trailingPartial(String text) {
            int best = 0;
            for (Secret secret : secrets) {
                int n = secret.value.length(), j = 0;
                int[] prefix = secret.prefix();
                for (int i = Math.max(0, text.length() - (n - 1)); i < text.length(); i++) {
                    while (j > 0 && text.charAt(i) != secret.value.charAt(j)) j = prefix[j - 1];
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
        /** The occurrences of each secret in {@code text} that hold no {@code held} character: the secrets in snapshot order, the
         *  occurrences of one left to right, overlapping ones too; with {@code consumed}, each starts at or after the end of the one
         *  before it. {@code found} may add what it was given to {@code held}. The index finds the places in one read however many secrets
         *  there are. When that costs more than its budget (values that repeat themselves, in a text that repeats them), each secret reads
         *  the text on its own, with the same result. */
        private void find(String text, BitSet held, boolean consumed, Found found) {
            long[] places = index.places(text);
            if (places == null) {
                for (Secret secret : secrets) if (!secret.value.equals(CredentialPairs.REDACTED)) secret.find(text, held, consumed, found);
                return;
            }
            int last = -1, free = 0, next = 0; // next: the first held character at or after the last place, of one secret
            Secret secret = null;
            for (long place : places) {
                int id = (int)(place >>> 32), start = (int)place;
                if (id != last) { last = id; secret = secrets.get(id); free = 0; next = -1; }
                if (start < free || secret.value.equals(CredentialPairs.REDACTED)) continue;
                int end = start + secret.value.length();
                if (next < start) { next = held.nextSetBit(start); if (next < 0) next = Integer.MAX_VALUE; }
                if (next < end) continue;
                found.accept(secret, start, end);
                if (consumed) free = end;
            }
        }
        /** The characters of {@code text} that belong to a placeholder (found left to right, without overlap). */
        private static BitSet placeholders(String text) {
            BitSet held = new BitSet();
            String marker = CredentialPairs.REDACTED;
            for (int found = text.indexOf(marker); found >= 0; found = text.indexOf(marker, found + marker.length()))
                held.set(found, found + marker.length());
            return held;
        }
        void rawMatches(String text, Hit hit) {
            requireScanBudget(text.length());
            find(text, placeholders(text), true, (secret, start, end) -> hit.accept(start, end));
        }
        void escapedMatches(String view, BitSet boundaries, Hit hit) {
            requireScanBudget(view.length());
            find(view, boundaries, false, (secret, start, end) -> hit.accept(start, end));
        }
        /** Every-position mode of the raw read: each secret at every position of {@code text}, overlapping and self-overlapping
         *  occurrences included. An occurrence that holds a character of a placeholder already in the text (found left to right, without
         *  overlap) is not one. The caller checks the scan budget first. */
        void everyRawMatch(String text, Hit hit) {
            find(text, placeholders(text), false, (secret, start, end) -> hit.accept(start, end));
        }
        /** The runs {start, end} of {@code text} that {@link #scrub(String)} replaces, by position, sorted: the secrets in snapshot order
         *  (longest first), each found left to right without overlap in every stretch of the text that holds no placeholder and no run an
         *  earlier secret took. */
        List<int[]> rawRuns(String text) {
            BitSet held = placeholders(text);
            List<int[]> runs = new ArrayList<>();
            find(text, held, true, (secret, start, end) -> { held.set(start, end); runs.add(new int[] {start, end}); });
            runs.sort(Comparator.comparingInt(run -> run[0]));
            return runs;
        }
        String scrub(String text) {
            return withinScanBudget(text.length()) ? EscapedSpellings.apply(text, EscapedSpellings.placeholders(rawRuns(text))) : "<redacted>";
        }
        /** Known secrets in a URL value the catalog framed: the spans the catalog recorded move with each replacement (a span a secret
         *  overlaps is dropped). False when the value is too large to scan, and the whole value becomes the placeholder. */
        boolean scrub(PrivacyCatalog.Framed framed) { return scrub(framed, null); }
        /** As {@link #scrub(PrivacyCatalog.Framed)}; with {@code steps}, each secret that replaces anything is recorded as one step. */
        boolean scrub(PrivacyCatalog.Framed framed, List<EscapedSpellings.Step> steps) {
            if (!withinScanBudget(framed.text.length())) return false;
            String source = framed.text.toString();
            // The secrets that replace something, in order. No other can: a placeholder is a boundary, and replacing only adds placeholders.
            BitSet held = placeholders(source);
            Set<Secret> replacing = new LinkedHashSet<>();
            find(source, held, true, (secret, start, end) -> { held.set(start, end); replacing.add(secret); });
            for (Secret secret : replacing) {
                String before = framed.text.toString();
                List<int[]> runs = new ArrayList<>();
                secret.find(before, placeholders(before), true, (same, start, end) -> runs.add(new int[] {start, end}));
                PrivacyCatalog.INSTANCE.replaceRuns(framed, runs);
                if (steps != null) steps.add(new EscapedSpellings.Step(before, EscapedSpellings.placeholders(runs), framed.text.toString()));
            }
            return true;
        }
    }
    @FunctionalInterface interface Hit { void accept(int start, int end); }
    @FunctionalInterface private interface Found { void accept(Secret secret, int start, int end); }
    private static final class Secret {
        final String value;
        private volatile int[] prefix;
        Secret(String value) { this.value = value; }
        /** The KMP table, made when a read first needs it: a new snapshot stays cheap however long its secrets are. */
        private int[] prefix() {
            int[] table = prefix;
            if (table != null) return table;
            table = new int[value.length()];
            for (int i = 1, j = 0; i < value.length(); i++) {
                while (j > 0 && value.charAt(i) != value.charAt(j)) j = table[j - 1];
                if (value.charAt(i) == value.charAt(j)) j++;
                table[i] = j;
            }
            return prefix = table;
        }
        /** The occurrences of this one secret, as {@link Snapshot#find}. KMP keeps this linear even for long, repeated-prefix credentials. */
        void find(String text, BitSet held, boolean consumed, Found found) {
            int[] prefix = prefix();
            // Each stretch without a held character on its own, as far as the secret still fits into it.
            for (int from = held.nextClearBit(0), to; from < text.length(); from = held.nextClearBit(to)) {
                to = held.nextSetBit(from);
                if (to < 0) to = text.length();
                for (int i = from, j = 0; to - i >= value.length() - j; i++) {
                    while (j > 0 && text.charAt(i) != value.charAt(j)) j = prefix[j - 1];
                    if (text.charAt(i) == value.charAt(j)) j++;
                    if (j < value.length()) continue;
                    found.accept(this, i + 1 - j, i + 1);
                    j = consumed ? 0 : prefix[j - 1];
                }
            }
        }
    }
    /** Finds the secrets of one snapshot in a text in a single read: eight characters of each secret (the shortest a secret can be) are
     *  kept by their hash, a hash of the last eight characters runs along the text, and a secret is compared where its hash is met.
     *  Immutable, so exporting threads share it. */
    static final class Index {
        private static final int WINDOW = 8, BASE = 0x01000193, OLDEST = BASE * BASE * BASE * BASE * BASE * BASE * BASE * BASE;
        private static final long[] NONE = {};
        private final List<Secret> secrets;
        /** The first secret of each slot and the next one of each secret, counted from 1; the hash and the place of its eight characters. */
        private final int[] first, next, hashes, offsets;
        private final int shift;
        Index(List<Secret> secrets) {
            this.secrets = secrets;
            int count = secrets.size(), bits = 34 - Integer.numberOfLeadingZeros(Math.max(1, count));
            shift = 32 - bits;
            first = new int[1 << bits]; next = new int[count + 1]; hashes = new int[count]; offsets = new int[count];
            int[] sizes = new int[first.length];
            for (int id = 0; id < count; id++) {
                // The end of a credential differs most from other ones. When secrets share it, other places of the value are tried.
                String value = secrets.get(id).value;
                int last = value.length() - WINDOW, least = Integer.MAX_VALUE;
                for (int at = last, step = Math.max(1, last / WINDOW); at >= 0 && least > 0; at -= step) {
                    int hash = 0;
                    for (int i = at; i < at + WINDOW; i++) hash = hash * BASE + value.charAt(i);
                    if (sizes[slot(hash)] >= least) continue;
                    least = sizes[slot(hash)]; hashes[id] = hash; offsets[id] = at;
                }
                int slot = slot(hashes[id]);
                sizes[slot]++; next[id + 1] = first[slot]; first[slot] = id + 1;
            }
        }
        private int slot(int hash) { return hash * 0x9E3779B9 >>> shift; }
        /** Every place of every secret in {@code text}, each as the secret's number in its upper and the place in its lower half, sorted.
         *  Null when comparing takes more steps than its budget, a small part of what each secret reading the text on its own takes. */
        long[] places(String text) {
            int length = text.length(), size = 0;
            if (secrets.isEmpty() || length < WINDOW) return NONE;
            long[] found = NONE;
            long steps = length * (8L + secrets.size() / 32);
            for (int i = 0, hash = 0; i < length; i++) {
                hash = hash * BASE + text.charAt(i);
                if (i >= WINDOW) hash -= text.charAt(i - WINDOW) * OLDEST;
                if (i < WINDOW - 1) continue;
                for (int entry = first[slot(hash)]; entry > 0; entry = next[entry]) {
                    if (--steps < 0) return null;
                    int id = entry - 1, start = i - (WINDOW - 1) - offsets[id];
                    if (hashes[id] != hash || start < 0) continue;
                    String value = secrets.get(id).value;
                    if (value.length() > length - start) continue;
                    int same = 0;
                    while (same < value.length() && value.charAt(same) == text.charAt(start + same)) same++;
                    steps -= same;
                    if (same < value.length()) continue;
                    if (size == found.length) found = Arrays.copyOf(found, Math.max(8, size * 2));
                    found[size++] = (long)id << 32 | start;
                }
            }
            found = size == found.length ? found : Arrays.copyOf(found, size);
            Arrays.sort(found);
            return found;
        }
    }
}
