package ai.traceai.auto;

import java.nio.file.Files;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import static org.junit.jupiter.api.Assertions.*;

/** The credential rule all agents share, on its shared examples and on what this agent exports. All keys and texts are made up. */
class CredentialRuleTest {
    private static final String R = "<redacted>";

    private static Object export(String key, Object value, String... secrets) {
        var registry = new KnownSecrets();
        for (String secret : secrets) registry.register(secret);
        return new WirePrivacy(registry.snapshot(), false).clean(key, value);
    }
    private static Object export(String text) { return export("input.value", text); }

    /** The rule without the steps that the published agent adds. */
    private static Object rule(String key, Object value) {
        if (CredentialName.published(key) || CredentialRule.hides(key, value, false)) return R;
        return value instanceof String text ? EscapedSpellings.apply(text, CredentialRule.edits(text)) : value;
    }
    /** The agent replaces a text that begins like JSON and is none as a whole, also one that is nested too deeply. */
    private static boolean unreadable(Object value) {
        if (!(value instanceof String text) || !text.stripLeading().startsWith("{") && !text.stripLeading().startsWith("[")) return false;
        return WireCore.parse(text) == null || R.equals(export(text));
    }
    private static final Pattern RUN = Pattern.compile("[\\p{L}\\p{N}]+"), UNICODE_ESCAPE = Pattern.compile("\\\\+u([0-9A-Fa-f]{4})");
    /** How often each run of letters and digits is visible; an escaped letter counts as the letter. */
    private static Map<String, Integer> runs(Object value) {
        String text = value instanceof String string ? string : WireCore.dump(value);
        Object json = WireCore.parse(text);
        text = UNICODE_ESCAPE.matcher(json == null ? text : WireCore.dump(json)).replaceAll(m -> Matcher.quoteReplacement(String.valueOf((char)Integer.parseInt(m.group(1), 16))));
        Map<String, Integer> runs = new HashMap<>();
        for (Matcher m = RUN.matcher(text); m.find();) runs.merge(m.group(), 1, Integer::sum);
        return runs;
    }

    @Test void theWordListsAreTheSharedOnes() throws Exception {
        try (var in = CredentialRule.class.getResourceAsStream("credential-rule.json")) {
            assertArrayEquals(Files.readAllBytes(WireFixturesTest.SPEC.resolve("credential-rule.json")), Objects.requireNonNull(in).readAllBytes());
        }
    }

    /** A column of a shared example. A text with a long run like a key is stored in parts, so that no secret scan stops at the file. */
    private static Object shared(Object row, String column) {
        List<Object> parts = WireCore.list(WireCore.get(row, column + "_parts"));
        if (parts.isEmpty()) return WireCore.get(row, column);
        StringBuilder text = new StringBuilder();
        for (Object part : parts) text.append((String)part);
        return text.toString();
    }

    @Test void everySharedExampleGivesTheSharedTextAndTheExportShowsNoMore() throws Exception {
        List<String> failures = new ArrayList<>();
        int examples = 0, unreadable = 0, exact = 0;
        for (String line : Files.readAllLines(WireFixturesTest.SPEC.resolve("credential-rule-fixtures.jsonl"))) {
            Object row = WireCore.parse(line), value = shared(row, "value"), expected = shared(row, "expected");
            String key = (String)WireCore.get(row, "key"), name = WireCore.get(row, "id") + " " + WireCore.dump(value);
            examples++;
            Object exported = export(key, value);
            if (unreadable(value)) {
                unreadable++;
                if (!R.equals(exported)) failures.add(name + " begins like JSON and is exported as " + WireCore.dump(exported));
                continue;
            }
            Object actual = rule(key, value);
            if (!WireCore.dump(expected).equals(WireCore.dump(actual))) failures.add(name + "\n  expected " + WireCore.dump(expected) + "\n  actual   " + WireCore.dump(actual));
            if (WireCore.dump(expected).equals(WireCore.dump(exported))) exact++;
            Map<String, Integer> shown = runs(expected);
            runs(exported).forEach((run, times) -> { if (!run.equals("redacted") && times > shown.getOrDefault(run, 0)) failures.add(name + " shows " + run + ": " + WireCore.dump(exported)); });
            if (!WireCore.dump(exported).equals(WireCore.dump(export(key, exported)))) failures.add(name + " is exported another way the second time");
        }
        System.out.println("shared credential examples: " + examples + ", begin like JSON and are none: " + unreadable + ", exported byte for byte as the example says: " + exact + ", failures: " + failures.size());
        assertTrue(examples >= 7587, "every shared example: " + examples);
        assertTrue(unreadable < 500, "most examples test the rule: " + unreadable);
        assertTrue(failures.isEmpty(), () -> failures.size() + " failures\n" + String.join("\n", failures.subList(0, Math.min(30, failures.size()))));
    }

    @ParameterizedTest @ValueSource(strings = {
        "{\"pass\": true, \"score\": 0.9}",
        "{ \"pass\" : \"The answer is right.\",  \"pin\": 13, \"score\": 1.00 }",
        "Here is my grade: {\"pass\": false, \"score\": 1}",
        "Token: the smallest unit a model reads",
        "Key: C major, tempo 120",
        "Tests that pass: 12 of 14, session: morning yoga at 9",
        "password: configured",
        "api_key = os.getenv(\"OPENAI_API_KEY\")",
        "https://shop.example/list?page=2&sort=asc#token=basics",
        "NTLM authentication is switched off, the digest realm=intranet stays",
        "{\"cmd\": \"ls -la\", \"pwd\": \"/srv/app\"}"})
    void anOrdinaryTextArrivesAsItWas(String text) { assertEquals(text, export(text)); }

    @ParameterizedTest @CsvSource(delimiter = '|', quoteCharacter = '`', value = {
        "password=hunter2 | password=<redacted>",
        "log in with password=hunter2, then go on | log in with password=<redacted>, then go on",
        "password=\"correct horse battery staple\", port=1 | password=\"<redacted>\", port=1",
        "Server=db;User Id=sa;Password=Sum;mer,1;Database=shop | Server=db;User Id=sa;Password=<redacted>;Database=shop",
        "run login --api-key q7Xk2LmP9vRt4WzB8nYc --verbose | run login --api-key <redacted> --verbose",
        "{\"user\": \"bob\",  \"pass\": \"swordfish\", \"n\": 1.0} | {\"user\": \"bob\",  \"pass\": \"<redacted>\", \"n\": 1.0}",
        "see https://bob:pw@h.example/a?token=abc&page=2#top and go on | see https://<redacted>@h.example/a?token=<redacted>&page=2#top and go on",
        "log password\\u003dhunter2, then | log password\\u003d<redacted>, then",
        "the password is hunter2. | the password is <redacted>."})
    void onlyTheCredentialIsReplaced(String text, String expected) { assertEquals(expected, export(text)); }

    /** What the published agent replaces beyond the shared rule stays replaced. */
    @ParameterizedTest @CsvSource(delimiter = '|', quoteCharacter = '`', value = {
        "[INFO] server started | <redacted>",
        "{name}, please answer in one sentence. | <redacted>",
        "reply {\"session\": \"P@ssw0rd1x\"} end | reply {\"session\": \"<redacted>\"} end",
        "cut {\"token\": \"word\", \"n\": | cut {\"token\": \"<redacted>\", \"n\":",
        "{\"token\": \"USDC\", \"amount\": 12.50} | {\"token\": \"<redacted>\", \"amount\": 12.50}"})
    void thePublishedStepStays(String text, String expected) { assertEquals(expected, export(text)); }

    @Test void aShortNameHidesACredentialAndShowsAVerdict() {
        assertEquals(true, export("eval.pass", true));
        assertEquals("The answer is right.", export("eval.pass", "The answer is right."));
        assertEquals(0.84, export("result.pass", 0.84));
        assertEquals(R, export("db.pass", "swordfish"));
        assertEquals(R, export("login.password", "swordfish"));
        assertEquals(Map.of("user", "bob", "pass", R), export("body", Map.of("user", "bob", "pass", "swordfish")));
        assertEquals(Map.of("verdict", "good", "pass", "swordfish"), export("body", Map.of("verdict", "good", "pass", "swordfish")));
    }

    /** A known secret and a value of the rule that overlap become one placeholder: no part of either is left. */
    @Test void aKnownSecretThatOverlapsAValueLeavesNothing() {
        assertEquals("log in with password=" + R + " end", export("input.value", "log in with password=abc;12 and34 end", "abc;12 and34"));
        assertEquals("go " + R + R + " end", export("input.value", "go x1password=hunter2 end", "x1password="));
        assertEquals("go https:\\/\\/" + R + "/ now", export("input.value", "go https:\\/\\/user:p\\u0061ss@host/ now", "pass@host"));
    }

    /** Repeated a hundred thousand times on one line: every read back, look ahead and open quote of the rule. */
    @Test void theRuleIsLinearInTheText() {
        int size = 1 << 20;
        long bound = 10_000;
        List<String> failures = new ArrayList<>();
        for (String unit : List.of("password=abc123 ", "password: the ", "password='x ", "password=\"x ", "password=[a ", "password: {a", "password=\"\"\"a\"b ", "https://a:b/", "x://a:b/c",
                "--password word ", "token=", "user=a pin=1 ", "&pwd=", "?a?pwd=", "authorization: Digest a=b ", "cookie: a=b; ", "a.password", "\\\\u003d", "password: |\n ", "password:\n\n", "<password>", "<a name=\"password\"",
                "password = get(\"a\", ", "A=b export DB_PASSWORD=word ", ";DB_PASSWORD=the ", "%25", "name=\"password\"\r\n", "curl -u ", "\"password\" : \"a ", "**password**: ",
                "-----BEGIN PRIVATE KEY----- ", "-----BEGIN X PRIVATE KEY-----a: b ", "sk-aaaaaaaaaaaaaaaaaaaa-", "eyJaaaaaaaa-", "a.a/", "\u201cpassword\u201d: \u201cx ")) {
            String text = "x " + unit.repeat(size / unit.length());
            long start = System.nanoTime();
            Object out = export(text);
            long millis = (System.nanoTime() - start) / 1_000_000;
            if (millis > bound || out == null) failures.add(WireCore.dump(unit) + " took " + millis + " ms");
        }
        assertTrue(failures.isEmpty(), String.join("\n", failures));
    }
}
