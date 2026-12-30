package ai.traceai.auto;

import org.junit.jupiter.api.Test;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;

class PrivacyFixturesTest {
    @Test void privacyCatalogAndFixtureBundleMatchSpecByteForByte() throws Exception {
        for (String name : List.of("privacy.json", "privacy-fixtures.json")) try (var in = WirePrivacy.class.getResourceAsStream(name)) {
            assertArrayEquals(Files.readAllBytes(WireFixturesTest.SPEC.resolve(name)), Objects.requireNonNull(in).readAllBytes(), name);
        }
    }
    /** Every case of the shared bundle, in order. */
    static List<Object> cases() throws Exception {
        try (var in = WirePrivacy.class.getResourceAsStream("privacy-fixtures.json")) {
            return WireCore.list(WireCore.get(WireCore.parse(new String(Objects.requireNonNull(in).readAllBytes(), StandardCharsets.UTF_8)), "cases"));
        }
    }

    /** The shared cases of catalog version 4 state what its rule for pairs in a text did. Where the shared credential rule
     *  (credential-rule-fixtures.jsonl) decides otherwise, this file holds what this agent exports, by the name of the case. */
    private static final Map<String, Object> CHANGES = changes();
    private static Map<String, Object> changes() {
        try (var in = PrivacyFixturesTest.class.getResourceAsStream("/credential-rule-changes.json")) {
            return WireCore.map(WireCore.parse(new String(Objects.requireNonNull(in).readAllBytes(), StandardCharsets.UTF_8)));
        } catch (java.io.IOException error) { throw new IllegalStateException(error); }
    }

    /** The failures of one shared case: its export against the shared expected value, then the export of that export (idempotency). */
    static List<String> check(Object fixture) {
        List<String> failures = new ArrayList<>();
        String name = (String)WireCore.get(fixture, "name"); var input = WireCore.map(WireCore.get(fixture, "input"));
        var registry = new KnownSecrets();
        for (Object secret : WireCore.list(input.get("known_secrets"))) registry.register((String)secret);
        var privacy = new WirePrivacy(registry.snapshot(), false);
        var scope = privacy.scope(WireCore.map(input.get("siblings")), "", WirePrivacy.Scope.EMPTY);
        boolean framed = !"free_text_urls".equals(input.get("site"));
        Object actual = privacy.clean((String)input.get("path"), input.get("value"), scope, framed);
        Object expected = CHANGES.containsKey(name) ? CHANGES.get(name) : WireCore.get(fixture, "expected");
        if (!WireCore.JSON.toJsonTree(expected).equals(WireCore.JSON.toJsonTree(actual))) failures.add(name + " expected=" + WireCore.dump(expected) + " actual=" + WireCore.dump(actual));
        Object again = privacy.clean((String)input.get("path"), actual, scope, framed);
        if (!WireCore.JSON.toJsonTree(actual).equals(WireCore.JSON.toJsonTree(again))) failures.add(name + " is not idempotent: " + WireCore.dump(again));
        return failures;
    }

    /** No case of the shared bundle is skipped, and every entry of the changes is one of its cases with another value. */
    @Test void everySharedPrivacyFixtureAndIdempotency() throws Exception {
        Object bundle;
        try (var in = WirePrivacy.class.getResourceAsStream("privacy-fixtures.json")) {
            bundle = WireCore.parse(new String(Objects.requireNonNull(in).readAllBytes(), StandardCharsets.UTF_8));
        }
        List<Object> cases = WireCore.list(WireCore.get(bundle, "cases"));
        assertEquals(4L, WireCore.get(bundle, "catalog_version"));
        assertTrue(cases.size() >= 7887, "never silently skip fixtures");
        List<String> failures = new ArrayList<>(); Set<String> failing = new LinkedHashSet<>(), changed = new HashSet<>(CHANGES.keySet()); int checks = 0;
        for (Object fixture : cases) {
            String name = (String)WireCore.get(fixture, "name");
            if (changed.remove(name) && WireCore.dump(CHANGES.get(name)).equals(WireCore.dump(WireCore.get(fixture, "expected")))) failures.add(name + " is no change");
            List<String> found = check(fixture);
            if (!found.isEmpty()) failing.add((String)WireCore.get(fixture, "name"));
            failures.addAll(found);
            checks += 2;
        }
        assertEquals(Set.of(), changed, "every change names a shared case");
        System.out.println("S6 privacy fixtures: " + cases.size() + "; recognition/idempotency checks: " + checks + "; failing cases: " + failing.size() + "; failures: " + failures.size());
        assertTrue(failures.isEmpty(), () -> failures.size() + " privacy failures\n" + String.join("\n", failures.subList(0, Math.min(40, failures.size()))));
    }
}
