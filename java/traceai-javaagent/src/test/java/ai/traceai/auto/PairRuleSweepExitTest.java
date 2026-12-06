package ai.traceai.auto;

import java.util.*;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/**
 * The escaped-separator sweep ({@link CredentialPairs#sweep}) runs once on each final exported string, after every other step. The
 * texts are built from a backslash constant and plain text; no escape sequence for u003d is typed anywhere.
 */
class PairRuleSweepExitTest {
    static final String BS = "\\", R = "<redacted>", EQ = BS + "u003d";

    static Object export(KnownSecrets registry, String key, Object value, boolean framed) {
        return new WirePrivacy(registry.snapshot(), false).clean(key, value, WirePrivacy.Scope.EMPTY, framed);
    }

    static String exported(String value) {
        Object out = export(new KnownSecrets(), "note", value, true);
        assertTrue(out instanceof String, String.valueOf(out));
        return (String)out;
    }

    /** The sweep changes only leaf b, and that change must not make the shapes read a re-dumped text. The AKIA shape
     *  matches on the raw text, where the backslash after EXAMPLE gives the word boundary; the sweep then hides b's value. */
    @Test void anAwsKeyNextToABackslashInAJsonStringStaysHidden() {
        String value = "{\"a\": \"AKIAIOSFODNN7EXAMPLE" + BS + "u00e9\", \"b\": \"log password" + BS + EQ + "TAILV\"}";
        String out = exported(value);
        assertFalse(out.contains("AKIAIOSFODNN7EXAMPLE"), out);
        assertFalse(out.contains("TAILV"), out);
        assertTrue(WireCore.parse(out) instanceof Map<?, ?> map && map.keySet().equals(Set.of("a", "b")), out);
        assertEquals(out, exported(out));
    }

    /** A registered secret that runs across two members is matched on the raw text; the sweep then writes in b only. */
    @Test void aRegisteredSecretAcrossMembersStaysHidden() {
        var registry = new KnownSecrets();
        registry.register("SEC12345\", \"y\": \"RET67890");
        String value = "{\"b\": \"log password" + BS + EQ + "X\", \"x\": \"SEC12345\", \"y\": \"RET67890\"}";
        Object out = export(registry, "note", value, true);
        assertTrue(out instanceof String, String.valueOf(out));
        String text = (String)out;
        assertFalse(text.contains("SEC12345"), text);
        assertFalse(text.contains("RET67890"), text);
        assertTrue(text.contains("password" + BS + EQ + R + "\""), text);
        assertTrue(WireCore.parse(text) instanceof Map, text);
        assertEquals(text, export(registry, "note", text, true));
    }

    /** A value that starts with or runs into a placeholder is replaced, the placeholder with it; a value never
     *  touches an omission marker. */
    @Test void aPlaceholderInTheValueIsNoStopAndAMarkerIsNeverWritten() {
        assertEquals("log password" + EQ + R, CredentialPairs.sweep("log password" + EQ + R + " tail", false));
        assertEquals("password" + EQ + " " + R + "<omitted: 12 base64 chars> tail",
            CredentialPairs.sweep("password" + EQ + " abc <omitted: 12 base64 chars> tail", false));
        String marker = "password" + EQ + "<omitted: media> tail";
        assertEquals(marker, CredentialPairs.sweep(marker, false));
        // Reached through an export: the sk- value shape writes the placeholder first, and the tail after it is still hidden.
        String out = exported("log password" + EQ + " sk-" + "a".repeat(24) + " SECRETTAIL more");
        assertFalse(out.contains("SECRETTAIL"), out);
        assertEquals("log password" + EQ + " " + R, out);
        assertEquals(out, exported(out));
    }

    /** Document mode: a value stops at the close of its JSON string, a separator in an object key writes nothing, and the result is
     *  still valid JSON with the same keys. */
    @Test void aDocumentKeepsItsKeysAndStaysValidJson() {
        String document = "{\"m\":\"password" + BS + EQ + "K\",\"password" + BS + EQ + "Z\":1}";
        String swept = CredentialPairs.sweep(document, true);
        assertEquals("{\"m\":\"password" + BS + EQ + R + "\",\"password" + BS + EQ + "Z\":1}", swept);
        assertTrue(WireCore.parse(swept) instanceof Map<?, ?> map && map.containsKey("password" + EQ + "Z"), swept);
        assertEquals(swept, CredentialPairs.sweep(swept, true));

        String out = exported("{\"a\":\"x\",\"password" + BS + EQ + "K\":1}");
        assertTrue(WireCore.parse(out) instanceof Map<?, ?> map && map.containsKey("password" + EQ + "K"), out);
        assertEquals(out, exported(out));
    }

    @Test void trailingSeparatorAtActualEndStillChecksPathBudget() {
        var privacy = new WirePrivacy(new KnownSecrets().snapshot(), false);
        String text = "order shipped. token=" + "0.".repeat(70) + "x=";
        assertEquals(R, privacy.clean("note", text));
        assertTrue(privacy.failed); // The exporter must fall back for the whole span, not just mask token's value.
    }

    @Test void escapedValueReaderHonorsItsLimitAndSkipsMarkerStarts() {
        String unit = "token" + EQ + "<omitted ";
        String text = unit.repeat(10_000);
        assertEquals(1, CredentialPairs.pairValueEnd(text, 0, 1));
        assertEquals(text, CredentialPairs.sweep(text, false, size -> fail("marker-start read")));
        String markerDoc = WireCore.dump(Map.of("m", text));
        assertEquals(markerDoc, CredentialPairs.sweep(markerDoc, true, size -> fail("marker-start read")));
        int[] reads = {0};
        java.util.function.IntConsumer one = size -> { assertEquals(1, size); reads[0]++; };
        String cut = "token" + EQ + "X<omitted ";
        assertEquals(cut.replace("X", R).repeat(10_000), CredentialPairs.sweep(cut.repeat(10_000), false, one));
        String doc = WireCore.dump(Collections.nCopies(10_000, "token" + EQ + "X"));
        assertEquals(doc.replace("X", R), CredentialPairs.sweep(doc, true, one));
        assertEquals(20_000, reads[0]);
    }

    /** The sweep is off with the pair rule, and the base pass alone does not read an escaped separator. */
    @Test void theSweepIsOffWithThePairRuleAndTheBaseRuleIsBaseOnly() {
        String text = "log password" + EQ + "TAILV then more";
        assertEquals(text, CredentialPairs.redactCredentialPairs(text));
        CredentialPairs.setEnabledForTests(false);
        try { assertEquals(text, CredentialPairs.sweep(text, false)); }
        finally { CredentialPairs.setEnabledForTests(true); }
        assertEquals("log password" + EQ + R, CredentialPairs.sweep(text, false));
    }

    @Test void annotationCaptureLeavesTextAndMediaPathsForExport() {
        String value = "log password" + EQ + "TAILV then more";
        assertEquals(value, CapturedValue.of(value, 4096));
        assertEquals("log password" + EQ + R, exported(value));

        String key = "z".repeat(140) + EQ + ".audio";
        Map<String, String> input = Map.of(key, "call notes for Tuesday");
        String captured = AnnotationTracing.render(input, 4096);
        assertEquals(input, WireCore.parse(captured));
        String emitted = (String) export(new KnownSecrets(), "output.value", captured, true);
        assertEquals(Map.of(key, "<omitted: media>"), WireCore.parse(emitted));
    }

    /** A map key's credential name is read from the key before the sweep. The key's 140-character run of z makes the
     *  sweep's name window overflow, so the sweep writes the placeholder over 'password'; the name is still read from the unswept key,
     *  and the value stays hidden. Capture retains the key; it is not rewritten in the exported JSON document. */
    @Test void aMapKeyIsJudgedBeforeTheSweep() {
        String key = "z".repeat(140) + EQ + "password";
        Map<String, Object> map = new HashMap<>();
        map.put(key, "hunter2-db-pass");
        Object captured = CapturedValue.of(map, 4096);
        assertTrue(captured instanceof Map<?, ?>, String.valueOf(captured));
        Map<?, ?> view = (Map<?, ?>)captured;
        assertEquals(1, view.size(), String.valueOf(view));
        assertEquals(R, view.values().iterator().next(), String.valueOf(view));
        assertEquals(R, view.get(key), String.valueOf(view));
        assertFalse(String.valueOf(view).contains("hunter2-db-pass"), String.valueOf(view));
        String rendered = AnnotationTracing.render(map, 4096);
        assertFalse(rendered.contains("hunter2-db-pass"), rendered);
        assertTrue(WireCore.parse(rendered) instanceof Map, rendered);
    }

    /** render chooses its budget on the view from before the sweep, so the sweep never buys room. Each U+0001 is six
     *  characters in the JSON; at budgets 500 and 250 that JSON is over 1000, so the budget halves to 125, where the first value is cut
     *  and the second is not exported. The swept first value would have fit at 500, with the second value whole. */
    @Test void renderChoosesItsBudgetBeforeTheSweep() {
        String controls = String.valueOf((char)1).repeat(300);
        String prose = "quarterly planning notes covering roadmap items and hiring plans ".repeat(3).substring(0, 150);
        Map<String, Object> values = new LinkedHashMap<>();
        values.put("query", "password" + EQ + controls);
        values.put("notes", prose);
        String rendered = AnnotationTracing.render(values, 1000);
        assertTrue(rendered.length() <= 1000, rendered);
        assertFalse(rendered.contains("quarterly"), rendered);
        assertFalse(rendered.contains(R), rendered);
        assertTrue(exported(rendered).contains("password" + BS + EQ + R));
        assertTrue(WireCore.parse(rendered) instanceof Map<?, ?> map && map.containsKey("query"), rendered);
        // Without the pair rule (and so without the sweep) the same budget is chosen: the base pass reads nothing in these texts.
        CredentialPairs.setEnabledForTests(false);
        String unswept;
        try { unswept = AnnotationTracing.render(values, 1000); }
        finally { CredentialPairs.setEnabledForTests(true); }
        assertFalse(unswept.contains("quarterly"), unswept);
        assertTrue(unswept.length() <= 1000 && unswept.contains("..." + CapturedValue.CUT), unswept);
        assertFalse(unswept.contains(R), unswept);
    }
}
