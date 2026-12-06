package ai.traceai.auto;

import java.util.ArrayList;
import java.util.BitSet;
import java.util.List;

/** A recognition-only view of a logical string. All writes, including the separator sweep's,
 * are expressed as half-open UTF-16 intervals of the unchanged source. */
final class EscapedSpellings {
    final String text;
    private final int[] sourceAt;
    private final BitSet barriers = new BitSet(), omissions = new BitSet();
    private final Edits edits;
    private int nextOmission;

    static EscapedSpellings jsonString(String raw) { return new EscapedSpellings(raw, null, List.of(), true); }
    EscapedSpellings(String source, Edits edits, List<int[]> documents) { this(source, edits, documents, false); }
    private EscapedSpellings(String source, Edits edits, List<int[]> documents, boolean container) {
        this.edits = edits;
        sourceAt = new int[source.length() + 1];
        StringBuilder view = new StringBuilder(source.length());
        for (int i = 0, doc = 0; i < source.length();) {
            int k = view.length(), end = i + 1;
            char c = source.charAt(i);
            sourceAt[k] = i;
            if (doc < documents.size() && documents.get(doc)[0] == i) {
                // A parsed fragment owns its logical strings; neither prose matcher crosses it.
                barriers.set(k); view.append('\\'); i = documents.get(doc++)[1]; continue;
            }
            if (c == '\\') {
                int scalar = escape(source, i);
                if (scalar >= 0) {
                    end = i + (source.charAt(i + 1) == 'u' ? 6 : 2);
                    if (Character.isHighSurrogate((char)scalar)) {
                        int low = unicodeUnit(source, end);
                        if (low >= 0 && Character.isLowSurrogate((char)low)) {
                            scalar = Character.toCodePoint((char)scalar, (char)low);
                            end += 6;
                        }
                    }
                    if (container || scalar > Character.MAX_VALUE || !Character.isSurrogate((char)scalar)) {
                        view.appendCodePoint(scalar);
                        if (scalar > Character.MAX_VALUE) sourceAt[k + 1] = -1; // no edge inside one scalar
                        i = end; continue;
                    }
                }
                // An incomplete escape owns just its backslash; a complete lone surrogate owns six.
                barriers.set(k, k + end - i);
            } else if (c == '<') {
                int marker = PrivacyCatalog.markerEnd(source, i);
                if (marker > i) {
                    end = marker;
                    barriers.set(k, k + end - i);
                    if (source.startsWith("<omitted", i)) omissions.set(k);
                }
            }
            view.append(source, i, end);
            for (int j = i + 1; j < end; j++) sourceAt[k + j - i] = j;
            if (Character.isLowSurrogate(c) && i > 0 && Character.isHighSurrogate(source.charAt(i - 1))) sourceAt[k] = -1;
            i = end;
        }
        text = view.toString();
        sourceAt[text.length()] = source.length();
        nextOmission = omissions.nextSetBit(0);
    }

    private static int unicodeUnit(String source, int i) {
        return source.startsWith("\\u", i) ? CredentialPairs.hex4(source, i + 2) : -1;
    }
    private static int escape(String source, int i) {
        if (i + 1 == source.length()) return -1;
        return switch (source.charAt(i + 1)) {
            case '"', '\\', '/' -> source.charAt(i + 1);
            case 'b' -> '\b'; case 'f' -> '\f'; case 'n' -> '\n'; case 'r' -> '\r'; case 't' -> '\t';
            case 'u' -> unicodeUnit(source, i);
            default -> -1;
        };
    }

    void collect(KnownSecrets.Snapshot secrets) { collect(secrets, false); }
    private void collect(KnownSecrets.Snapshot secrets, boolean escapedOnly) {
        secrets.escapedMatches(text, barriers, (start, end) -> {
            if (sourceAt[start] >= 0 && sourceAt[end] >= 0 && (!escapedOnly || hasEscape(start, end)))
                edits.add(sourceAt[start], sourceAt[end], CredentialPairs.REDACTED);
        });
        PrivacyCatalog.INSTANCE.escapedUrls(this, null);
    }

    private record Mask(int start, int end, int outputStart) {
        int outputEnd() { return outputStart + CredentialPairs.REDACTED.length(); }
    }

    /** A raw secret may have removed the middle of an escaped owner before final emit. Carry the
     * exposed ends onto the final base, without changing what the sweep or any base rule sees.
     * Use a position-based projection, never guess offsets by searching for a marker. */
    static void carry(KnownSecrets.Snapshot secrets, String source, String base, Edits finalEdits,
                      List<int[]> documents) {
        Edits raw = new Edits(source);
        secrets.rawMatches(source, (a, b) -> raw.add(a, b, CredentialPairs.REDACTED));
        if (raw.empty()) return;
        Edits owners = new Edits(source);
        new EscapedSpellings(source, owners, documents).collect(secrets, true);
        if (owners.empty()) return;
        List<Mask> masks = new ArrayList<>();
        int[] shift = {0};
        raw.each((a, b, marker) -> {
            masks.add(new Mask(a, b, a + shift[0]));
            shift[0] += marker.length() - (b - a);
        });
        int[] cursor = {0};
        boolean[] verified = {false};
        owners.each((a, b, write) -> {
            while (cursor[0] < masks.size() && masks.get(cursor[0]).end <= a) cursor[0]++;
            if (cursor[0] == masks.size()) return;
            Mask first = masks.get(cursor[0]), last = first;
            if (first.start >= b) return;
            while (cursor[0] + 1 < masks.size() && masks.get(cursor[0] + 1).start < b) last = masks.get(++cursor[0]);
            if (!verified[0]) {
                // Only use this map if it describes the actual base. An independent rewrite
                // inside a crossing owner cannot be aligned by retrying on already masked text.
                if (!base.equals(raw.apply())) throw new IllegalStateException("Privacy source projection budget");
                verified[0] = true;
            }
            if (first.start <= a && b <= first.end) return;
            finalEdits.add(first.outputStart + Math.min(0, a - first.start), last.outputEnd() + Math.max(0, b - last.end),
                CredentialPairs.REDACTED);
        });
    }
    boolean hasEscape(int start, int end) { return sourceAt[end] - sourceAt[start] > end - start; }
    void urlEdit(int start, int end, String replacement) {
        if (nextOmission >= 0 && nextOmission < start) nextOmission = omissions.nextSetBit(start);
        if (nextOmission >= start) end = Math.min(end, nextOmission);
        if (end > start) edits.add(sourceAt[start], sourceAt[end], replacement);
    }

    /** Lift edits in a parsed logical string through its enclosing JSON string token. Only the
     * inserted text needs quoting; unchanged source bytes (including other escapes) stay put. */
    void project(Edits logical, Edits document, int offset) {
        logical.each((start, end, write) -> {
            String quoted = WireCore.dump(write);
            document.add(offset + sourceAt[start], offset + sourceAt[end], quoted.substring(1, quoted.length() - 1));
        });
    }
    interface Writer { void put(int start, int end, String text); }

    /** Index by source start rather than queuing or sorting every hit. The furthest end at each
     * start suffices for the union; disjoint (including touching) edits retain their own markers. */
    static final class Edits {
        private final String source;
        private int[] ends;
        private String[] writes;
        Edits(String source) { this.source = source; }
        void add(int start, int end, String write) {
            if (ends == null) {
                ends = new int[source.length() + 1];
                writes = new String[ends.length];
            }
            ends[start] = Math.max(ends[start], end);
            writes[start] = writes[start] == null || writes[start].equals(write) ? write : CredentialPairs.REDACTED;
        }
        boolean empty() { return ends == null; }
        void each(Writer writer) {
            if (empty()) return;
            for (int i = 0; i < ends.length;) {
                if (writes[i] == null) { i++; continue; }
                int start = i, end = ends[i];
                String written = writes[i++];
                while (i < end) {
                    if (writes[i] != null) {
                        end = Math.max(end, ends[i]);
                        if (!written.equals(writes[i])) written = CredentialPairs.REDACTED;
                    }
                    i++;
                }
                writer.put(start, end, written);
            }
        }
        String apply() {
            if (empty()) return source;
            StringBuilder out = new StringBuilder(source.length());
            int[] copied = {0};
            each((start, end, written) -> {
                out.append(source, copied[0], start).append(written);
                copied[0] = end;
            });
            return out.append(source, copied[0], source.length()).toString();
        }
    }
}
