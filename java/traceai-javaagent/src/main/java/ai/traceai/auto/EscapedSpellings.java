package ai.traceai.auto;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.BitSet;
import java.util.Comparator;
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

    /** What {@link #escapedOccurrences} found: the steps of one text ask more than once, always for the same snapshot. */
    private Spans occurrences;
    /** Each escaped occurrence of a registered secret: a view match that holds no barrier and whose source holds at least one escape
     *  (any other match is a raw occurrence), as its source span, overlapping matches too. */
    private Spans escapedOccurrences(KnownSecrets.Snapshot secrets) {
        if (occurrences != null) return occurrences;
        Spans spans = new Spans();
        secrets.escapedMatches(text, barriers, (start, end) -> {
            if (sourceAt[start] >= 0 && sourceAt[end] >= 0 && hasEscape(start, end)) spans.add(sourceAt[start], sourceAt[end], false);
        });
        return occurrences = spans;
    }

    // ---- Joined edits and the overlap union (the shared reference's Reference.joined_edits and Reference.close_overlaps) ----

    /** One edit by position: the source [start, end) written as {@code write}. */
    record Edit(int start, int end, String write) {}
    /** One step of a text's passes, recorded for the overlap union: the text it read, its sorted, disjoint edits on that text, the
     *  spans {start, end} of the edits whose rewrite is not known by position, and the text it wrote. */
    record Step(String before, List<Edit> edits, List<int[]> opaque, String after) {
        Step(String before, List<Edit> edits, String after) { this(before, edits, List.of(), after); }
    }
    private static final Comparator<Edit> EDIT_ORDER =
        Comparator.comparingInt(Edit::start).thenComparingInt(Edit::end).thenComparing(Edit::write);

    /** Each run {start, end} (sorted, disjoint) as a placeholder edit. */
    static List<Edit> placeholders(List<int[]> runs) {
        List<Edit> edits = new ArrayList<>(runs.size());
        for (int[] run : runs) edits.add(new Edit(run[0], run[1], CredentialPairs.REDACTED));
        return edits;
    }
    /** Write the sorted, disjoint edits once; every other character is copied in its original spelling. */
    static String apply(String text, List<Edit> edits) {
        if (edits.isEmpty()) return text;
        StringBuilder out = new StringBuilder(text.length());
        int copied = 0;
        for (Edit edit : edits) { out.append(text, copied, edit.start).append(edit.write); copied = edit.end; }
        return out.append(text, copied, text.length()).toString();
    }
    /** Coalesce edits read in order of start: overlapping edits become one over their union, written as the placeholder unless both
     *  write the same text. Touching edits stay apart. */
    static List<Edit> merge(List<Edit> sorted) {
        List<Edit> merged = new ArrayList<>(sorted.size());
        for (Edit edit : sorted) {
            int last = merged.size() - 1;
            if (last >= 0 && edit.start < merged.get(last).end) {
                Edit held = merged.get(last);
                merged.set(last, new Edit(held.start, Math.max(held.end, edit.end), held.write.equals(edit.write) ? held.write : CredentialPairs.REDACTED));
            } else merged.add(edit);
        }
        return merged;
    }

    /** Source spans, each with whether it is a raw occurrence, packed for one sort: start, then end, then the raw flag. */
    private static final class Spans {
        long[] data = new long[16];
        int size;
        void add(int start, int end, boolean raw) {
            // The third and later ones of overlapping spans in a row only lengthen the run: two of them tell that it holds more than one.
            if (size > 1 && start >= start(size - 1) && start < end(size - 1) && raw == ((data[size - 1] & 1) == 1)
                && start(size - 1) >= start(size - 2) && start(size - 1) < end(size - 2)) {
                if (end > end(size - 1)) data[size - 1] = (long)start(size - 1) << 32 | (long)end << 1 | (raw ? 1 : 0);
                return;
            }
            if (size == data.length) data = Arrays.copyOf(data, size * 2);
            data[size++] = (long)start << 32 | (long)end << 1 | (raw ? 1 : 0);
        }
        void add(Spans other) { for (int i = 0; i < other.size; i++) add(other.start(i), other.end(i), (other.data[i] & 1) == 1); }
        private int start(int i) { return (int)(data[i] >>> 32); }
        private int end(int i) { return (int)((data[i] & 0xFFFFFFFFL) >>> 1); }
        /** The maximal runs of overlapping spans: {start, end, count (more than two may count as two), raw (1 when the run holds a raw
         *  span)}, sorted. Runs that only touch stay apart. */
        List<int[]> runs() {
            long[] spans = Arrays.copyOf(data, size);
            Arrays.sort(spans);
            List<int[]> runs = new ArrayList<>();
            int[] run = null;
            for (long span : spans) {
                int start = (int)(span >>> 32), end = (int)((span & 0xFFFFFFFFL) >>> 1), raw = (int)(span & 1);
                if (run != null && start < run[1]) { run[1] = Math.max(run[1], end); run[2]++; run[3] |= raw; continue; }
                run = new int[] {start, end, 1, raw};
                runs.add(run);
            }
            return runs;
        }
    }

    /** The runs of overlapping registered-secret occurrences of {@code text} that the overlap union closes: {start, end, count},
     *  sorted, each holding at least one raw occurrence (a run of escaped occurrences alone is left to the escaped-spelling edits).
     *  Raw occurrences are every secret at every position ({@link KnownSecrets.Snapshot#everyRawMatch}); with {@code view} (the
     *  escaped view of this same text) the escaped occurrences are added ({@link #escapedOccurrences}). The caller checks the scan
     *  budget first. */
    static List<int[]> occurrenceRuns(KnownSecrets.Snapshot secrets, String text, EscapedSpellings view) {
        Spans spans = new Spans();
        secrets.everyRawMatch(text, (start, end) -> spans.add(start, end, true));
        if (view != null) spans.add(view.escapedOccurrences(secrets));
        List<int[]> runs = new ArrayList<>();
        for (int[] run : spans.runs()) if (run[3] == 1) runs.add(new int[] {run[0], run[1], run[2]});
        return runs;
    }

    /** The spans {start, end} of {@code text} that hold a registered secret, raw or (with {@code view}) escaped, or one of
     *  {@code others}: overlapping spans as one, sorted. The caller checks the scan budget first. */
    static List<int[]> heldSpans(KnownSecrets.Snapshot secrets, String text, EscapedSpellings view, List<int[]> others) {
        Spans spans = new Spans();
        if (secrets != null) secrets.everyRawMatch(text, (start, end) -> spans.add(start, end, true));
        if (secrets != null && view != null) spans.add(view.escapedOccurrences(secrets));
        for (int[] other : others) spans.add(other[0], other[1], true);
        return spans.runs();
    }

    /** The joined edits of a text before its raw steps (a text value or key that is not a whole URL value and not a JSON document), on
     *  this same text, as sorted, disjoint placeholder edits. An escaped spelling of a registered secret that a raw replacement overlaps
     *  is replaced whole, together with that replacement, as ONE placeholder. Three sets are read: the escaped occurrences of this view,
     *  overlapping ones coalesced; the runs the raw secret pass replaces ({@link KnownSecrets.Snapshot#rawRuns}); and the catalog's
     *  userinfo and sensitive query value edits of each URL token that an escaped run overlaps (an enclosing closing single quote outside
     *  the token, an edit that would reach an omission marker stopped before it). They merge by position (overlap joins, touching stays
     *  apart), and each merged group that holds an escaped run and a raw replacement or URL edit is one edit. The caller charges the
     *  text budget and checks the scan budget first. */
    static List<Edit> joined(KnownSecrets.Snapshot secrets, String text, EscapedSpellings view) {
        List<int[]> escaped = view.escapedOccurrences(secrets).runs();
        if (escaped.isEmpty()) return List.of();
        List<int[]> raw = new ArrayList<>(secrets.rawRuns(text));
        PrivacyCatalog.INSTANCE.urlTokens(text, (start, end, tokenEnd) -> {
            if (!overlaps(escaped, start, end)) return;
            PrivacyCatalog.INSTANCE.urlEdits(text.substring(start, tokenEnd), false, (first, last, written) -> {
                if (first >= last) return;
                int from = start + first, to = omissionCut(text, from, start + last);
                if (to > from) raw.add(new int[] {from, to});
            });
        });
        List<int[]> items = new ArrayList<>(escaped.size() + raw.size());
        for (int[] run : escaped) items.add(new int[] {run[0], run[1], 1});
        for (int[] run : raw) items.add(new int[] {run[0], run[1], 0});
        items.sort(Comparator.<int[]>comparingInt(item -> item[0]).thenComparingInt(item -> item[1]).thenComparingInt(item -> item[2]));
        List<Edit> edits = new ArrayList<>();
        int groupStart = -1, groupEnd = -1;
        boolean hasEscaped = false, hasRaw = false;
        for (int[] item : items) {
            if (groupStart >= 0 && item[0] < groupEnd) {
                groupEnd = Math.max(groupEnd, item[1]); hasEscaped |= item[2] == 1; hasRaw |= item[2] == 0;
                continue;
            }
            if (groupStart >= 0 && hasEscaped && hasRaw) edits.add(new Edit(groupStart, groupEnd, CredentialPairs.REDACTED));
            groupStart = item[0]; groupEnd = item[1]; hasEscaped = item[2] == 1; hasRaw = item[2] == 0;
        }
        if (groupStart >= 0 && hasEscaped && hasRaw) edits.add(new Edit(groupStart, groupEnd, CredentialPairs.REDACTED));
        return edits;
    }
    /** Whether a run of the sorted, disjoint runs overlaps [start, end). */
    static boolean overlaps(List<int[]> runs, int start, int end) {
        int low = 0, high = runs.size();
        while (low < high) { int mid = (low + high) >>> 1; if (runs.get(mid)[1] <= start) low = mid + 1; else high = mid; }
        return low < runs.size() && runs.get(low)[0] < end;
    }
    /** The start of the first omission marker in text[start, end), else end. */
    private static int omissionCut(String text, int start, int end) {
        for (int marker = text.indexOf("<omitted: ", start); marker >= 0 && marker < end; marker = text.indexOf("<omitted: ", marker + 1))
            if (PrivacyCatalog.markerEnd(text, marker) > marker) return marker;
        return end;
    }

    /** The catalog's rewrites of {@code before} (the tokens {@link PrivacyCatalog#text(String, boolean, List)} rewrote, or one whole URL
     *  value) as one step. A URL token whose userinfo and sensitive query value edits write exactly the catalog's rewrite gives those
     *  edits; a token replaced whole by one placeholder or omission marker gives one edit over the token. Any other rewrite (a URL path
     *  or fragment pair, a data URI inside a query value) gives one edit over the whole token that is also opaque: the overlap union
     *  writes a run that meets it as one placeholder over the whole token. */
    static Step catalogStep(String before, List<PrivacyCatalog.Rewritten> written, String after) {
        List<Edit> edits = new ArrayList<>();
        List<int[]> opaque = new ArrayList<>();
        for (PrivacyCatalog.Rewritten token : written) {
            if (token.url()) {
                String core = before.substring(token.start(), token.end());
                PrivacyCatalog.Framed framed = PrivacyCatalog.INSTANCE.framedUrl(core);
                if (framed.text.toString().equals(token.written()) && apply(core, framed.edits).equals(token.written())) {
                    for (Edit edit : framed.edits) edits.add(new Edit(token.start() + edit.start, token.start() + edit.end, edit.write));
                    continue;
                }
            }
            edits.add(new Edit(token.start(), token.end(), token.written()));
            String rewrite = token.written();
            if (rewrite.isEmpty() || PrivacyCatalog.markerEnd(rewrite, 0) != rewrite.length()) opaque.add(new int[] {token.start(), token.end()});
        }
        return new Step(before, edits, opaque, after);
    }

    /** The overlap union, after every step: each run of overlapping registered-secret occurrences ({@link #occurrenceRuns}, on the
     *  text the steps started from) becomes ONE placeholder in {@code value}, and nothing outside the runs changes but the tokens the
     *  fail-closed rule replaces whole. Each step's edits must write its result (else the value fails closed). Each run is carried
     *  through every step by position ({@link #image}), so its image holds exactly what its characters became; it is written as one
     *  placeholder over its image unless one edit of some step held the whole run. A run that meets an opaque edit never counts as
     *  held at that step, and its image widens to the whole written token. Images that overlap are written as one placeholder; images
     *  that touch stay apart. */
    static String close(String value, List<int[]> runs, List<Step> steps) {
        return close(value, runs, steps, null);
    }

    static String close(String value, List<int[]> runs, List<Step> steps, List<Edit> writesOut) {
        if (runs.isEmpty()) return value;
        int n = runs.size();
        int[] starts = new int[n], ends = new int[n];
        boolean[] kept = new boolean[n];
        for (int i = 0; i < n; i++) { starts[i] = runs.get(i)[0]; ends[i] = runs.get(i)[1]; }
        for (Step step : steps) {
            List<Edit> edits = step.edits();
            if (!apply(step.before(), edits).equals(step.after())) throw new IllegalStateException("Privacy overlap projection budget");
            int m = edits.size();
            int[] at = new int[m], shifts = new int[m + 1];
            for (int k = 0; k < m; k++) {
                Edit edit = edits.get(k);
                at[k] = edit.start;
                shifts[k + 1] = shifts[k] + edit.write.length() - (edit.end - edit.start);
            }
            for (int i = 0; i < n; i++) {
                if (meets(step.opaque(), starts[i], ends[i])) continue;
                int k = floor(at, starts[i]);
                if (k >= 0 && edits.get(k).start <= starts[i] && ends[i] <= edits.get(k).end) {
                    String w = edits.get(k).write;
                    boolean marker = !w.isEmpty() && PrivacyCatalog.markerEnd(w, 0) == w.length();
                    if (!marker && w.length() >= 2 && (w.charAt(0) == '"' || w.charAt(0) == '\'') && w.charAt(0) == w.charAt(w.length() - 1)) {
                        String inner = w.substring(1, w.length() - 1);
                        marker = !inner.isEmpty() && PrivacyCatalog.markerEnd(inner, 0) == inner.length();
                    }
                    if (marker) kept[i] = true;
                }
            }
            if (m == 0) continue;
            for (int i = 0; i < n; i++) {
                starts[i] = image(edits, at, shifts, starts[i], false);
                ends[i] = image(edits, at, shifts, ends[i], true);
            }
        }
        List<Edit> writes = new ArrayList<>();
        int start = -1, end = -1;
        for (int i = 0; i < n; i++) {
            if (kept[i] || starts[i] >= ends[i]) continue;
            if (start >= 0 && starts[i] < end) { end = Math.max(end, ends[i]); continue; }
            if (start >= 0 && !value.substring(start, end).equals(CredentialPairs.REDACTED)) writes.add(new Edit(start, end, CredentialPairs.REDACTED));
            start = starts[i]; end = ends[i];
        }
        if (start >= 0 && !value.substring(start, end).equals(CredentialPairs.REDACTED)) writes.add(new Edit(start, end, CredentialPairs.REDACTED));
        if (writesOut != null) writesOut.addAll(writes);
        return apply(value, writes);
    }

    /** Close any pre-secret credential-pair edits left exposed after a secret ended at or crossed the pair's separator. */
    static String closePairEdits(String value, List<Edit> pairEdits, List<Step> steps, int fromStep, List<Edit> covered, List<Edit> writesOut) {
        if (pairEdits == null || pairEdits.isEmpty()) return value;
        int n = pairEdits.size();
        int[] starts = new int[n], ends = new int[n];
        String[] reps = new String[n];
        boolean[] kept = new boolean[n], touched = new boolean[n];
        for (int i = 0; i < n; i++) {
            Edit e = pairEdits.get(i);
            starts[i] = e.start; ends[i] = e.end; reps[i] = e.write;
        }
        for (int s = fromStep; s < steps.size(); s++) {
            Step step = steps.get(s);
            List<Edit> edits = step.edits();
            int m = edits.size();
            if (m == 0) continue;
            int[] at = new int[m], shifts = new int[m + 1];
            for (int k = 0; k < m; k++) {
                Edit edit = edits.get(k);
                at[k] = edit.start;
                shifts[k + 1] = shifts[k] + edit.write.length() - (edit.end - edit.start);
            }
            for (int i = 0; i < n; i++) {
                if (kept[i]) continue;
                if (meets(step.opaque(), starts[i], ends[i])) { touched[i] = true; continue; }
                int k = floor(at, starts[i]);
                if (k >= 0 && edits.get(k).start <= starts[i] && ends[i] <= edits.get(k).end) { kept[i] = true; continue; }
                if ((k >= 0 && edits.get(k).end > starts[i]) || (k + 1 < m && edits.get(k + 1).start < ends[i])) touched[i] = true;
            }
            for (int i = 0; i < n; i++) {
                starts[i] = image(edits, at, shifts, starts[i], false);
                ends[i] = image(edits, at, shifts, ends[i], true);
            }
        }
        if (covered != null && !covered.isEmpty()) {
            int m = covered.size();
            int[] covAt = new int[m];
            for (int k = 0; k < m; k++) covAt[k] = covered.get(k).start;
            for (int i = 0; i < n; i++) {
                if (kept[i]) continue;
                int k = floor(covAt, starts[i]);
                if (k >= 0 && covered.get(k).start <= starts[i] && ends[i] <= covered.get(k).end) kept[i] = true;
            }
        }
        List<Edit> writes = new ArrayList<>();
        int start = -1, end = -1;
        String rep = CredentialPairs.REDACTED;
        for (int i = 0; i < n; i++) {
            if (kept[i] || starts[i] >= ends[i]) continue;
            String w = touched[i] ? CredentialPairs.REDACTED : reps[i];
            if (start >= 0 && starts[i] < end) { end = Math.max(end, ends[i]); rep = CredentialPairs.REDACTED; continue; }
            if (start >= 0 && !value.substring(start, end).equals(rep)) writes.add(new Edit(start, end, rep));
            start = starts[i]; end = ends[i]; rep = w;
        }
        if (start >= 0 && !value.substring(start, end).equals(rep)) writes.add(new Edit(start, end, rep));
        if (writesOut != null) writesOut.addAll(writes);
        return apply(value, writes);
    }
    private static boolean meets(List<int[]> opaque, int start, int end) {
        for (int[] span : opaque) if (span[0] < end && start < span[1]) return true;
        return false;
    }
    /** The index of the last edit that starts at or before {@code position}, or -1. */
    private static int floor(int[] at, int position) {
        int low = 0, high = at.length;
        while (low < high) { int mid = (low + high) >>> 1; if (at[mid] <= position) low = mid + 1; else high = mid; }
        return low - 1;
    }
    /** Where a span start or end moves in the text the sorted, disjoint edits write: one inside an edit's source moves to that edit's
     *  written start (a start) or written end (an end), so the replacement is inside the image; every other position moves by the
     *  length change of the edits before it. An edit that writes at a position without reading (start == end) is inside an image only
     *  when the span holds the characters on both sides of that position. */
    private static int image(List<Edit> edits, int[] at, int[] shifts, int position, boolean isEnd) {
        int character = isEnd ? position - 1 : position;
        int k = floor(at, character);
        if (k >= 0 && character < edits.get(k).end) return edits.get(k).start + shifts[k] + (isEnd ? edits.get(k).write.length() : 0);
        return character + shifts[k + 1] + (isEnd ? 1 : 0);
    }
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
