package ai.traceai.auto;

import io.opentelemetry.api.common.*;
import io.opentelemetry.api.trace.*;
import io.opentelemetry.sdk.resources.Resource;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.junit.jupiter.api.DynamicTest;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestFactory;
import org.junit.jupiter.api.extension.ExtendWith;
import static org.junit.jupiter.api.Assertions.*;

class PrivacyCatalogTest {
    private static final String R = "<redacted>";
    private record Spelling(String label, String secret, String input, String expected) {}

    private static void checkExports(String secret, Object input, Object expected, boolean framed) {
        var registry = new KnownSecrets();
        registry.register(secret);
        var privacy = new WirePrivacy(registry.snapshot(), false);
        Object first = privacy.clean("", input, WirePrivacy.Scope.EMPTY, framed);
        assertEquals(expected, first);
        assertEquals(WireCore.dump(first), WireCore.dump(privacy.clean("", first, WirePrivacy.Scope.EMPTY, framed)));
    }

    @TestFactory Collection<DynamicTest> escapedSpellings() {
        String s = "FABLE/123", slash = "\\/", eq = "\\u0041", hit = "F" + eq + "BLE" + slash + "123";
        String url = "go https:" + slash + slash, query = url + "h.invalid" + slash + "p?";
        String dots = "0\\u002e";
        var tests = new ArrayList<DynamicTest>();
        for (Spelling row : List.of(
            new Spelling("mixed-escape", s, "pre \"" + hit + "\" post", "pre \"" + R + "\" post"),
            new Spelling("backslash-quoted", s, "pre \\\"FABLE\\/123\\\" post", "pre \\\"" + R + "\\\" post"),
            new Spelling("unicode-escape", s, "xF" + eq + "BLE/123y", "x" + R + "y"),
            new Spelling("surrogate-pair", "FABLE\ud83d\ude80123", "xFABLE\\uD83D\\uDE80123y", "x" + R + "y"),
            new Spelling("quote-backslash", "FABLE\"\\123", "xFABLE\\\"\\\\123y", "x" + R + "y"),
            new Spelling("public-escape-beside-hit", s, "\"a\\/b\" " + hit, "\"a\\/b\" " + R),
            new Spelling("unpaired-high-surrogate", s, "x\\uD83D\\u0046ABLE\\/123y", "x\\uD83D" + R + "y"),
            new Spelling("unpaired-low-surrogate", s, "x\\uDE80" + hit + "y", "x\\uDE80" + R + "y"),
            new Spelling("invalid-escape", s, "x\\q" + hit + "y", "x\\q" + R + "y"),
            new Spelling("truncated-escape", s, "x\\u12" + hit + "y", "x\\u12" + R + "y"),
            new Spelling("userinfo", null, url + "user:pass@host/ now", url + R + "@host/ now"),
            new Spelling("userinfo-escaped-colon-at", null, "go HTTPS:\\/\\/al\\u003Apw\\u0040h.invalid\\/p now",
                "go HTTPS:\\/\\/" + R + "\\u0040h.invalid\\/p now"),
            new Spelling("query-value", null, query + "s\\u0076=demo&model=ok#f", query + "s\\u0076=" + R + "&model=ok#f"),
            new Spelling("control-double-escaped", s, "a FABLE\\\\/123 b F\\\\u0041BLE/123 c", null),
            new Spelling("control-case", s, "fABLE\\/123 and F\\u0061BLE\\/123", null),
            new Spelling("control-double-escaped-url", null, "go https:\\\\/\\\\/user:pass@host/ now", null),
            new Spelling("control-userinfo-name-only", null, url + "name@h.invalid\\/p now", null),
            new Spelling("control-plain-backslashes", s, "C:\\temp\\new folder\\q.txt and https:\\/\\/example.invalid\\/docs?page=2", null),
            new Spelling("control-budget-at-max", null, query + dots.repeat(31) + "field=demo now", null),
            new Spelling("budget-over-max", null, query + dots.repeat(32) + "field=demo now", R))) {
            String name = "escaped-spelling-" + row.label, expected = row.expected == null ? row.input : row.expected;
            tests.add(DynamicTest.dynamicTest(name + "-prose", () -> checkExports(row.secret, row.input, expected, false)));
            tests.add(DynamicTest.dynamicTest(name + "-json", () -> checkExports(row.secret, Map.of("message", row.input),
                row.label.equals("budget-over-max") ? R : Map.of("message", expected), true)));
        }
        tests.add(DynamicTest.dynamicTest("escaped-spelling-map-key", () -> checkExports(s,
            Map.of(hit + " note", "keep", "model", "keep"), Map.of(R + " note", "keep", "model", "keep"), true)));
        return tests;
    }

    @Test void escapedEditsCoalesceWithoutCrossingMarkersOrConsumingTheNextUrl() {
        String prefix = "https:\\/\\/", omitted = "<omitted: media>";
        checkExports("pass@host", prefix + "user:p\\u0061ss@host/ then " + prefix + "h/?s\\u0076=x" + omitted,
            prefix + R + "/ then " + prefix + "h/?s\\u0076=" + R + omitted, false);
        checkExports("FOO/FOO/", "FOO\\/FOO\\/FOO\\/", R, false);
        checkExports("PUBLIC/<redacted>tail", "PUBLIC\\/" + R + "tail", "PUBLIC\\/" + R + "tail", false);
        checkExports("PRIVATE/123", "log password\\u003d\"PRIVATE\\/123\" tail", "log password\\u003d\"" + R + "\" tail", false);
    }

    @ExtendWith(PairRuleOn.class)
    @Test void anEscapedSpellingInAPairIsReplacedWithTheRestOfThePairsValue() {
        checkExports("PRIVATE/123", "log password\\u003d\"PRIVATE\\/123\" tail", "log password\\u003d" + R, false);
    }

    @Test void aRawMatchCannotStrandTheEndOfAnEscapedOwner() {
        var registry = new KnownSecrets();
        registry.register("ABCDEFGH"); registry.register("BCDEFGHI");
        var privacy = new WirePrivacy(registry.snapshot(), false);
        String text = "before ABCDEFGH\\u0049 after";
        String expected = "before " + R + " after";
        assertEquals(expected, privacy.text(text));
        assertEquals(expected, privacy.text(expected));
        assertEquals(Map.of("m", expected), privacy.clean(Map.of("m", text)));
        // The leaf of the JSON document gets its joined edits on its own, before the document is serialized again.
        assertEquals(WireCore.dump(Map.of("m", expected)), privacy.text(WireCore.dump(Map.of("m", text))));
        assertFalse(privacy.failed);
    }

    private static Object export(List<String> secrets, Object input, boolean framed) {
        var registry = new KnownSecrets();
        for (String secret : secrets) registry.register(secret);
        return new WirePrivacy(registry.snapshot(), false).clean("", input, WirePrivacy.Scope.EMPTY, framed);
    }
    /** The export of input with the registered secrets, then a second export of that export with the same snapshot: byte-identical. */
    private static void checkJoined(List<String> secrets, Object input, Object expected, boolean framed) {
        Object first = export(secrets, input, framed);
        assertEquals(expected, first);
        assertEquals(WireCore.dump(first), WireCore.dump(export(secrets, first, framed)));
    }
    private record Joined(String label, String input, String expected, List<String> secrets) {}

    /** The shared reference's escaped-spelling-joined goldens (generate_privacy_fixtures.py), each in prose and as {"message": ...} at
     *  a JSON site, with a second export that is byte-identical. */
    @ExtendWith(PairRuleOn.class)
    @TestFactory Collection<DynamicTest> joinedEditsAndOverlapUnion() {
        String bs = "\\", longSecret = "ABCDEFGHIJ", shortSecret = "J0123456";
        String pathUrl = "https://h.invalid/ABCDEFGHIJ0123456/password=TAILP/b";
        var tests = new ArrayList<DynamicTest>();
        for (Joined row : List.of(
            // Joined edits: an escaped spelling that a raw replacement overlaps is one placeholder with it.
            new Joined("end", bs + "u0041BCDEFGHIJ0123456 x", R + " x", List.of(longSecret, shortSecret)),
            new Joined("start", "56789ABCDEFGH" + bs + "u0049J x", R + " x", List.of(longSecret, "56789ABC")),
            new Joined("inside", "x " + bs + "u0041BCDEFGHIJK" + bs + "u004C y", "x " + R + " y", List.of("ABCDEFGHIJKL", "CDEFGHIJ")),
            new Joined("two-escaped", bs + "u0041BCDEFGHIJKLMNO" + bs + "u0050 z", R + " z", List.of("ABCDEFGH", "EFGHIJKL", "IJKLMNOP")),
            new Joined("control-adjacent", bs + "u0041BCDEFGHIJKLMNOP z", R + R + " z", List.of("ABCDEFGH", "IJKLMNOP")),
            new Joined("control-no-backslash", longSecret + " then " + shortSecret + " x", R + " then " + R + " x", List.of(longSecret, shortSecret)),
            // The overlap union: each run of overlapping occurrences is one placeholder; runs that only touch stay apart.
            new Joined("raw-overlap", "ABCDEFGHIJ0123456 x", R + " x", List.of(longSecret, shortSecret)),
            new Joined("raw-three", "ABCDEFGHIJKLMNOPQRST z", R + " z", List.of("ABCDEFGH", "FGHIJKLMNO", "MNOPQRST")),
            new Joined("raw-self", "ABABABABAB q", R + " q", List.of("ABABABAB")),
            new Joined("pair-protect-1", "D1XDZ11Bauth=TAILV6", R + "th=" + R, List.of("XDZ11Bau", "D1XDZ11B")),
            new Joined("pair-protect-2", "note YXXBDC1api_key: TAILV43 tail", "note " + R + " " + R, List.of("api_key:", "YXXBDC1ap")),
            new Joined("raw-escaped", "ABCDEFGHIJKLMNO" + bs + "u0050QRST z", R + " z", List.of("ABCDEFGHIJ", "HIJKLMNO", "MNOPQRST")),
            new Joined("control-raw-touching", "ABCDEFGHIJK0123456 x", R + R + " x", List.of(longSecret, "K0123456")),
            // Exact-run mapping: URL path-pair rewrites record source positions, so only the secret run is redacted.
            new Joined("url-path-run", "see " + pathUrl + " next", "see https://h.invalid/" + R + "/password=" + R, List.of(longSecret, shortSecret)))) {
            String name = "escaped-spelling-joined-" + row.label;
            tests.add(DynamicTest.dynamicTest(name + "-prose", () -> checkJoined(row.secrets, row.input, row.expected, false)));
            tests.add(DynamicTest.dynamicTest(name + "-json", () -> checkJoined(row.secrets, Map.of("message", row.input),
                Map.of("message", row.expected), true)));
        }
        tests.add(DynamicTest.dynamicTest("escaped-spelling-joined-map-key", () -> checkJoined(List.of(longSecret, shortSecret),
            Map.of(bs + "u0041BCDEFGHIJ0123456 x", "keep", "model", "keep"), Map.of(R + " x", "keep", "model", "keep"), true)));
        tests.add(DynamicTest.dynamicTest("escaped-spelling-joined-raw-overlap-map-key", () -> checkJoined(List.of(longSecret, shortSecret),
            Map.of("ABCDEFGHIJ0123456 x", "keep", "model", "keep"), Map.of(R + " x", "keep", "model", "keep"), true)));
        // The same URL as the whole text in prose (one URL token) and as a whole URL value at a JSON site.
        tests.add(DynamicTest.dynamicTest("escaped-spelling-joined-url-whole-value-run-prose", () -> checkJoined(List.of(longSecret, shortSecret),
            pathUrl, "https://h.invalid/" + R + "/password=" + R, false)));
        tests.add(DynamicTest.dynamicTest("escaped-spelling-joined-url-whole-value-run-json", () -> checkJoined(List.of(longSecret, shortSecret),
            Map.of("url", pathUrl), Map.of("url", "https://h.invalid/" + R + "/password=" + R + "/b"), true)));
        return tests;
    }

    /** I3: a self-overlapping secret found at 0 and at 2 is ONE placeholder, and no character of either occurrence survives. */
    @Test void aSelfOverlappingSecretIsOnePlaceholder() {
        Object out = export(List.of("ABABABAB"), "ABABABABAB q", false);
        assertEquals(R + " q", out);
        assertEquals(1, ((String)out).split(R, -1).length - 1);
    }

    /** I2: secrets that overlap neither each other nor a credential name export as without the union; where overlapping secrets run
     *  into a credential name, only the run before the separator changes and the pair rule's value is what it was. */
    @ExtendWith(PairRuleOn.class)
    @Test void thePairRuleOutputIsUnchangedWhereNoSecretOverlapsAName() {
        var registry = new KnownSecrets();
        registry.register("ABCDEFGH"); registry.register("01234567");
        // No URL and no backslash: the export without the union is the raw pass, the value shapes and the pair rule alone.
        for (String text : List.of("log ABCDEFGH 01234567 api_key=TAILV67", "log ABCDEFGH01234567 api_key=TAILV67",
                "log ABCDEFGH01234567 token=TAILV89 then ABCDEFGH", "log ABCDEFGH password=TAILV6789")) {
            String without = CredentialPairs.scrub(registry.snapshot(), text);
            assertEquals(without, export(List.of("ABCDEFGH", "01234567"), text, false), text);
            assertFalse(without.contains("TAILV"), without);
        }
        assertEquals(R + "th=" + R, export(List.of("XDZ11Bau", "D1XDZ11B"), "D1XDZ11Bauth=TAILV6", false));
    }

    /** Monotonic second export: the union can leave a shorter name before the '=' that a second export reads as a credential name.
     *  The second export hides more, never less, and shows nothing the first export hid. */
    @ExtendWith(PairRuleOn.class)
    @Test void aSecondExportHidesMoreNeverLess() {
        List<String> secrets = List.of("ABCDEFGH", "DEFGHmon");
        Object once = export(secrets, "ABCDEFGHmonkey=val", false);
        assertEquals(R + "key=val", once);
        Object twice = export(secrets, once, false);
        assertEquals(R + "key=" + R, twice);
        assertEquals(twice, export(secrets, twice, false));
    }

    @ExtendWith(PairRuleOn.class)
    @Test void secretEndingAtPairSeparatorNeverExposesValue() {
        String eq = "\\u003d";
        Object[][] cases = {
            {List.of("password="), "password=TOPSECRET", R + R, false},
            {List.of("password"), "password=TOPSECRET", R + "=" + R, false},
            {List.of("password ="), "password = TOPSECRET", R + " " + R, false},
            {List.of("ABCDEFGH"), "api_key_ABCDEFGH=TOPSECRET", "api_key_" + R + "=" + R, false},
            {List.of("\"password\"="), "cfg \"password\"=TOPSECRET", "cfg " + R + R, false},
            {List.of("api_key%3D"), "cfg api_key%3DTOPSECRET", "cfg " + R + R, false},
            {List.of("password=TOP"), "password=TOPSECRET", R, false},
            {List.of("password=", "d=TOPSEC"), "a=1 password=TOPSECRET", "a=1 " + R, false},
            {List.of("password"), "password" + eq + "TOPSECRET", R + eq + R, false},
            {List.of("password" + eq), "password" + eq + "TOPSECRET", R + R, false},
            {List.of("password="), "https://e.invalid/?q=password=TOPSECRET", "https://e.invalid/?q=" + R + R, true},
            {List.of("model_name="), "model_name=keepvalue", R + "keepvalue", false},
        };
        for (Object[] tc : cases) {
            @SuppressWarnings("unchecked")
            List<String> secrets = (List<String>) tc[0];
            String input = (String) tc[1], expected = (String) tc[2];
            boolean framed = (Boolean) tc[3];
            Object once = export(secrets, input, framed);
            assertEquals(expected, once, input);
            assertEquals(expected, export(secrets, once, framed), input);
        }
    }

    @Test void shortEscapesAreExactAndMalformedEscapesAreNotSecretCharacters() {
        checkExports("FABLE\b\f\n\r\t123", "xFABLE\\b\\f\\n\\r\\t123y", "x" + R + "y", false);
        String broken = "FABLE\\/12\\qtail";
        checkExports("FABLE/12\\qtail", broken, broken, false);
        String prose = "log passw\\u006frd=public and B\\u0065arer not-a-real-shape";
        checkExports(null, prose, prose, false);
    }

    @Test void escapedRelativeQueryKeepsTheCatalogsPercentReadMediaAndSecondQuestionCut() {
        String query = "go ?%7\\u0033v=abc&model=ok "; // one JSON read and one percent read give 'sv'
        String clean = query.replace("=abc", "=" + R);
        String media = "?p\\u0075blic=";
        checkExports(null, query + media + MagicMediaApp.MEDIA, clean + media + "<omitted: 44 base64 chars>", false);
        String second = "go /p?public=keep?s\\u0076=";
        checkExports(null, second + "demo&x=1", second + R + "&x=1", false);
    }

    @Test void escapedEditsPreserveJsonSourceAndResolveKeyCollisions() {
        String s = "FABLE/123", key = "FABLE\\/123";
        checkExports(s, Map.of(key, 1, R, 2), Map.of(R, R), true);
        checkExports(s, WireCore.dump(Map.of(key, 1, R, 2)), WireCore.dump(Map.of(R, R)), true);
        String document = "{ \"a\" : 1.00, \"b\": \"public\\/path FABLE\\\\/123\" }";
        String clean = document.replace("FABLE\\\\/123", R);
        checkExports(s, document, clean, true);
        checkExports(s, "before " + document + " after", "before " + clean + " after", false);
    }

    @Test void malformedRegionsNeverHandTheUrlParserASuffix() {
        String token = "https://h/p?x=1", region = "\\q \\\" https:\\/\\/h/p?x=1\\uD800 ";
        String source = region.repeat(10_000);
        var edits = new EscapedSpellings.Edits(source);
        var view = new EscapedSpellings(source, edits, List.of());
        int[] work = {0};
        PrivacyCatalog.INSTANCE.escapedUrls(view, size -> { assertEquals(token.length(), size); work[0] += size; });
        assertEquals(10_000 * token.length(), work[0]);
        assertSame(source, edits.apply());
    }

    @Test void escapedReadsUseTheEnclosingValueBudget() {
        String large = "\\/".repeat(PrivacyCatalog.INSTANCE.maxText / 4 + 1);
        checkExports(null, Map.of("m", large), R, true);
    }

    @Test void exporterUsesTheObservedSecretSnapshotForEscapedText() {
        String secret = "CATALOG-SAMPLE/493", spelling = secret.replace("/", "\\/");
        KnownSecrets.observe(Map.of("Authorization", secret), null);
        var config = AutoConfig.resolve(Map.of("config_file", "target/no-privacy-config"), Map.of());
        var attrs = Attributes.builder().put("note", "pre \\\"" + spelling + "\\\" post")
            .put(spelling, 1L).put(R, false).build();
        var expected = Attributes.builder().put("note", "pre \\\"" + R + "\\\" post").put(R, R).build();
        var first = ExportPrivacy.attributes(attrs, ExportPrivacy.privacy(config), config, false, "");
        assertEquals(expected, first);
        assertEquals(first, ExportPrivacy.attributes(first, ExportPrivacy.privacy(config), config, false, ""));
        assertTrue(attrs.get(AttributeKey.stringKey("note")).contains(spelling));
    }

    @Test void magicMediaHandlesEveryCatalogSignatureAroundDecodePrefixBoundary() throws Exception {
        Map<String, Object> media;
        try (var in = PrivacyCatalog.class.getResourceAsStream("privacy.json")) {
            media = WireCore.map(WireCore.get(WireCore.parse(new String(Objects.requireNonNull(in).readAllBytes(), StandardCharsets.UTF_8)), "media"));
        }
        int prefixBytes = ((Number)media.get("base64_prefix_decoded_bytes")).intValue(), checks = 0;
        var encoders = List.of(Base64.getEncoder(), Base64.getUrlEncoder(), Base64.getEncoder().withoutPadding(), Base64.getUrlEncoder().withoutPadding());
        List<String> failures = new ArrayList<>();
        for (Object rule : WireCore.list(media.get("magic"))) {
            List<Object> tests = WireCore.list(WireCore.get(rule, "tests")); int minimum = 0;
            int minChars = WireCore.get(rule, "min_chars") instanceof Number n ? n.intValue() : 0;
            for (Object test : tests) minimum = Math.max(minimum, ((Number)WireCore.get(test, "offset")).intValue() + HexFormat.of().parseHex((String)WireCore.get(test, "hex")).length);
            for (int size = minimum; size <= 2 * prefixBytes + 2; size++) {
                byte[] bytes = new byte[size]; Arrays.fill(bytes, (byte)0xfb);
                for (Object test : tests) {
                    byte[] signature = HexFormat.of().parseHex((String)WireCore.get(test, "hex"));
                    System.arraycopy(signature, 0, bytes, ((Number)WireCore.get(test, "offset")).intValue(), signature.length);
                }
                for (var encoder : encoders) {
                    String encoded = encoder.encodeToString(bytes);
                    for (String wrap : List.of("", "\n", "\r\n")) {
                        StringJoiner wrapped = new StringJoiner(wrap);
                        for (int i = 0; i < encoded.length(); i += 7) wrapped.add(encoded.substring(i, Math.min(encoded.length(), i + 7)));
                        String value = wrapped.toString();
                        String actual = PrivacyCatalog.INSTANCE.mediaString(value, "arbitrary", false, false, Map.of(), true);
                        // A signature with min_chars leaves a shorter value readable.
                        String expected = value.length() < minChars ? null : PrivacyCatalog.INSTANCE.omitted(value.length());
                        if (!Objects.equals(expected, actual)) failures.add(WireCore.get(rule, "id") + " bytes=" + size + " value=" + value.replace("\r", "\\r").replace("\n", "\\n"));
                        checks++;
                    }
                }
            }
        }
        System.out.println("Magic-prefix boundary cases: " + checks + "; failures: " + failures.size());
        assertTrue(failures.isEmpty(), () -> String.join("\n", failures.subList(0, Math.min(20, failures.size()))));
        for (int size = 1; size <= 2 * prefixBytes + 2; size++) {
            String value = Base64.getEncoder().encodeToString(new byte[size]);
            assertNull(PrivacyCatalog.INSTANCE.mediaString(value, "arbitrary", false, false, Map.of(), true), "unrecognized bytes=" + size);
        }
    }

    @Test void paddedMagicMediaIsScrubbedAcrossDetachedExportSurfacesWithoutMutation() {
        String media = MagicMediaApp.MEDIA, omitted = "<omitted: 44 base64 chars>";
        String json = "{\"nested\":[{\"content\":\"" + media + "\"}]}";
        String url = "https://example.invalid/path?public=keep&sample=" + URLEncoder.encode(media, StandardCharsets.UTF_8) + "#fragment";
        var originalAttrs = Attributes.builder().put("probe", media).put("probe.json", json).put("http.response.url", url)
            .put(AttributeKey.stringArrayKey("probe.array"), List.of(media, "PUBLIC"))
            .put("parts[0].value", media).build();
        var expectedAttrs = Attributes.builder().put("probe", omitted).put("probe.json", "{\"nested\":[{\"content\":\"" + omitted + "\"}]}")
            .put("http.response.url", "https://example.invalid/path?public=keep&sample=" + omitted + "#fragment")
            .put(AttributeKey.stringArrayKey("probe.array"), List.of(omitted, "PUBLIC")).put("parts[0].value", omitted).build();
        var memory = InMemorySpanExporter.create();
        try (var provider = SdkTracerProvider.builder().setResource(Resource.create(originalAttrs)).addSpanProcessor(SimpleSpanProcessor.create(memory)).build()) {
            var link = SpanContext.create("12345678901234567890123456789012", "1234567890123456", TraceFlags.getSampled(), TraceState.getDefault());
            var span = provider.get("magic-media").spanBuilder(media).setAllAttributes(originalAttrs).addLink(link, originalAttrs).startSpan();
            span.setStatus(StatusCode.ERROR, media); span.addEvent(media, originalAttrs); span.end();
            var original = memory.getFinishedSpanItems().get(0);
            var serialized = new OtlpJsonExporter(AutoConfig.resolve(Map.of("config_file", "target/no-magic-config"), Map.of())).serialize(original);
            var scope = WireCore.map(WireCore.list(serialized.get("scopeSpans")).get(0));
            var data = WireCore.map(WireCore.list(scope.get("spans")).get(0));
            var expected = OtlpJsonExporter.attributes(expectedAttrs);
            assertEquals(expected, WireCore.get(serialized.get("resource"), "attributes"));
            assertEquals(expected, data.get("attributes"));
            assertEquals(expected, WireCore.get(WireCore.list(data.get("events")).get(0), "attributes"));
            assertEquals(expected, WireCore.get(WireCore.list(data.get("links")).get(0), "attributes"));
            assertEquals(omitted, data.get("name")); assertEquals(omitted, WireCore.get(data.get("status"), "message"));
            assertEquals(omitted, WireCore.get(WireCore.list(data.get("events")).get(0), "name"));
            assertFalse(WireCore.dump(serialized).contains(media));
            assertEquals(originalAttrs.asMap(), original.getAttributes().asMap()); assertEquals(originalAttrs.asMap(), original.getResource().getAttributes().asMap());
            assertEquals(originalAttrs.asMap(), original.getEvents().get(0).getAttributes().asMap()); assertEquals(originalAttrs.asMap(), original.getLinks().get(0).getAttributes().asMap());
            assertEquals(media, original.getName()); assertEquals(media, original.getStatus().getDescription());
        }
    }
}
