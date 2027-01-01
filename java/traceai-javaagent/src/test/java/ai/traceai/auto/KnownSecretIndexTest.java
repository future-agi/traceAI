package ai.traceai.auto;

import org.junit.jupiter.api.Test;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;

/** A registry that is full costs an export one read of each text, and finds exactly what reading the text once per secret finds. */
class KnownSecretIndexTest {
    private static final String MARKER = "<redacted>";

    private static KnownSecrets.Snapshot snapshot(Collection<String> values) {
        var registry = new KnownSecrets();
        values.forEach(registry::register);
        return registry.snapshot();
    }
    /** The secrets that have read a text on their own: only that read makes a secret's table. */
    private static int readOnTheirOwn(KnownSecrets.Snapshot snapshot) throws Exception {
        int count = 0;
        for (Object secret : snapshot.secrets()) {
            var table = secret.getClass().getDeclaredField("prefix");
            table.setAccessible(true);
            if (table.get(secret) != null) count++;
        }
        return count;
    }
    private static String random(Random random, String alphabet, int length) {
        StringBuilder out = new StringBuilder();
        while (out.length() < length) out.append(alphabet.charAt(random.nextInt(alphabet.length())));
        return out.toString();
    }

    // ---- The plain way: every secret, longest first, compared at every position ----

    private static List<String> longestFirst(Collection<String> values) {
        List<String> sorted = new ArrayList<>(new TreeSet<>(values));
        sorted.sort(Comparator.comparingInt(String::length).reversed());
        sorted.remove(MARKER);
        return sorted;
    }
    /** An occurrence that holds no character of a placeholder. */
    private static boolean at(String text, String value, int start) {
        if (!text.startsWith(value, start)) return false;
        for (int i = Math.max(0, start - MARKER.length() + 1); i < start + value.length(); i++) if (text.startsWith(MARKER, i)) return false;
        return true;
    }
    private static String plainScrub(Collection<String> values, String text) {
        for (String value : longestFirst(values)) {
            StringBuilder out = new StringBuilder();
            for (int i = 0; i < text.length();) {
                boolean found = at(text, value, i);
                out.append(found ? MARKER : text.charAt(i));
                i += found ? value.length() : 1;
            }
            text = out.toString();
        }
        return text;
    }
    private static List<String> plainPlaces(Collection<String> values, String text) {
        List<String> places = new ArrayList<>();
        for (String value : longestFirst(values)) for (int i = 0; i < text.length(); i++) if (at(text, value, i)) places.add(i + "-" + (i + value.length()));
        return places;
    }
    private static void assertSameAsPlain(Collection<String> values, KnownSecrets.Snapshot snapshot, String text) {
        assertEquals(plainScrub(values, text), snapshot.scrub(text), () -> "values " + values + " text " + text);
        List<String> places = new ArrayList<>();
        snapshot.everyRawMatch(text, (start, end) -> places.add(start + "-" + end));
        assertEquals(plainPlaces(values, text), places, () -> "values " + values + " text " + text);
        // A whole URL value is replaced one secret after the other, on the text the one before it left.
        var framed = PrivacyCatalog.INSTANCE.framedUrl(text);
        String before = framed.text.toString();
        assertTrue(snapshot.scrub(framed));
        assertEquals(plainScrub(values, before), framed.text.toString(), () -> "values " + values + " text " + text);
    }

    @Test void overlappingNestedAndRepeatedValuesAreFoundAsOneSecretAtATimeFindsThem() throws Exception {
        Random random = new Random(20261231);
        int own = 0;
        for (int round = 0; round < 400; round++) {
            String alphabet = List.of("ab", "a", "ab\"\\", "<>redact", "abcdefghijklmnop", "\u00fc\u4f60\uD83D\uDE00x").get(round % 6);
            Set<String> values = new LinkedHashSet<>();
            for (int i = 0, count = 1 + random.nextInt(40); i < count; i++) values.add(random(random, alphabet, 8 + random.nextInt(12)));
            for (String value : List.copyOf(values)) {
                if (random.nextInt(4) == 0) values.add(value + random(random, alphabet, 1 + random.nextInt(4)));
                if (random.nextInt(4) == 0) values.add(random(random, alphabet, 8) + value.substring(value.length() / 2));
            }
            if (round % 7 == 0) values.add(MARKER);
            List<String> known = List.copyOf(values);
            var snapshot = snapshot(values);
            for (int text = 0; text < 5; text++) {
                StringBuilder out = new StringBuilder();
                for (int parts = random.nextInt(12); parts > 0; parts--) {
                    String value = known.get(random.nextInt(known.size()));
                    switch (random.nextInt(5)) {
                        case 0 -> out.append(value, 0, random.nextInt(value.length()));
                        case 1 -> out.append(value.substring(random.nextInt(value.length())));
                        case 2 -> out.append(random.nextBoolean() ? MARKER : "<redac");
                        case 3 -> out.append(random(random, alphabet, random.nextInt(30)));
                        default -> out.append(value);
                    }
                }
                assertSameAsPlain(values, snapshot, out.toString());
            }
            own += Math.min(1, readOnTheirOwn(snapshot));
        }
        assertTrue(own > 0, "some of these texts are read by each secret on its own, so both ways were compared");
    }

    @Test void aFullRegistryReadsEachExportedTextOnce() throws Exception {
        Random random = new Random(7);
        String letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        // As credentials are: the same start, the same end, both the same, or nothing in common.
        for (String[] frame : new String[][] {{"tok_", ""}, {"Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.", ""}, {"", "@shop.example.com:5432/orders"},
            {"sk-common-start-of-every-key-", "-common-end-of-every-key"}, {"p\"w\\d%2F\u00fc\u4f60-", "\"\\"}}) {
            List<String> values = new ArrayList<>();
            for (int i = 0; i < 1024; i++) values.add(frame[0] + random(random, letters, 16) + frame[1]);
            var snapshot = snapshot(values);
            assertEquals(1024, snapshot.secrets().size());
            StringBuilder prose = new StringBuilder(), all = new StringBuilder();
            while (prose.length() < 12_000) prose.append("The \"parcel\" is late, see C:\\temp\\").append(prose.length()).append(".pdf and https://shop.example.com/orders?page=2. ");
            for (String value : values) if (all.length() < 12_000) all.append(value).append(' ');
            for (String text : List.of(prose.toString(), all.toString(), WireCore.dump(Map.of("note", prose.toString(), "answer", all.toString().substring(0, 2_000))),
                "https://shop.example.com/orders?page=2&note=" + "x".repeat(12_000))) {
                var privacy = new WirePrivacy(snapshot, false);
                String clean = privacy.text(text);
                assertFalse(privacy.failed);
                for (String value : values.subList(0, 20)) assertFalse(clean.contains(value));
            }
            assertEquals(0, readOnTheirOwn(snapshot), "a secret read a text on its own: " + frame[0] + "..." + frame[1]);
        }
    }

    @Test void aSecretLearnedAfterASnapshotCountsInTheNextOne() {
        var registry = new KnownSecrets();
        for (int i = 0; i < 2000; i++) {
            String value = "SYNTHETIC_ROTATING_" + i + "_VALUE";
            registry.register(value);
            assertEquals("a <redacted> b", registry.snapshot().scrub("a " + value + " b"));
        }
        assertEquals("SYNTHETIC_ROTATING_1_VALUE", registry.snapshot().scrub("SYNTHETIC_ROTATING_1_VALUE"), "only the newest 1024 are kept");
    }
}
