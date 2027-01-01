package ai.traceai.auto;

import java.lang.reflect.Method;
import java.util.*;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/**
 * The credential pair rule always runs on what an annotated method takes, returns and throws, and on the texts of tool spans: the
 * value is clean before the span holds it, and it stays as it is on the export.
 */
class CapturedValuePairsTest {
    private static final String R = "<redacted>";
    private static final AutoConfig CONFIG = AutoConfig.resolve(Map.of(), Map.of());
    record Login(String user, String passphrase, String note) { }
    static final class User { @Override public String toString() { return "User(name=alice, password=hunter2)"; } }

    /** The attribute an annotated method's span gets for the value, checked to leave the exporter unchanged. */
    private static String captured(String key, Object value) {
        String held = CredentialPairs.cleanCaptured(key, AnnotationTracing.render(value, 65_536), CONFIG);
        assertEquals(held, new WirePrivacy(new KnownSecrets().snapshot(), false).clean(key, held));
        return held;
    }

    @Test void aPrintedObjectLeavesWithoutItsPassword() {
        assertFalse(CredentialPairs.active());
        assertEquals("\"User(name=alice, password=" + R + "\"", captured("output.value", new User().toString()));
        assertEquals("[\"User(name=alice, password=" + R + "\"]", captured("output.value", List.of(new User().toString())));
    }

    @Test void recordsAndMapKeys() {
        assertEquals("{\"user\":\"ann\",\"passphrase\":\"" + R + "\",\"note\":\"pin: " + R + "\"}",
            captured("input.value", new Login("ann", "hunter2", "pin: 4711")));
        Map<String, Object> map = new LinkedHashMap<>();
        map.put("dbPass", "hunter2"); map.put("pwd", 4711); map.put("token=hunter2", "x"); map.put("city", "Pune");
        assertEquals("{\"dbPass\":\"" + R + "\",\"pwd\":\"" + R + "\",\"token=" + R + "\":\"" + R + "\",\"city\":\"Pune\"}", captured("input.value", map));
    }

    @Test void pairsInEverySpelling() {
        String bs = "\\";
        Map<String, String> texts = new LinkedHashMap<>();
        texts.put("DB_PASS=hunter2\nPORT=80", "DB_PASS=" + R + "\nPORT=80");
        texts.put("run --password hunter2 now", "run --password " + R + " now");
        texts.put("db is postgres://bob:hunter2@db/app", "db is postgres://" + R + "@db/app");
        texts.put("log password" + bs + "u003dhunter2", "log password" + bs + "u003d" + R);
        texts.forEach((text, expected) -> {
            assertEquals(expected, WireCore.parse(captured("output.value", text)));
            assertEquals(Map.of("a", expected), WireCore.parse(captured("input.value", Map.of("a", text))));
            assertEquals(expected, CredentialPairs.cleanCaptured("error.message", String.valueOf(CapturedValue.of(text, 4096)), CONFIG));
        });
        // JSON inside a string is read as JSON.
        String nested = captured("input.value", Map.of("body", "[\"first line" + bs + "npass: hunter2\"]"));
        assertFalse(nested.contains("hunter2"), nested);
        assertTrue(nested.contains("first line"), nested);
    }

    void login(String user, String passcode, int pin) { }
    @Test void argumentsByName() throws Exception {
        Method method = CapturedValuePairsTest.class.getDeclaredMethod("login", String.class, String.class, int.class);
        assertEquals("{\"user\":\"ann\",\"passcode\":\"" + R + "\",\"pin\":\"" + R + "\"}",
            captured("input.value", AnnotationTracing.inputValues(method, new Object[] {"ann", "hunter2", 4711})));
    }

    /** The context API's session id is the same on a tool span as on every other span; a missing text stays missing. */
    @Test void sessionIdsAndMissingTexts() {
        assertEquals("session-42", CredentialPairs.cleanCaptured("session.id", "session-42", CONFIG));
        assertNull(CredentialPairs.cleanCaptured("input.value", null, CONFIG));
    }

    /** The rule runs on the capturing thread for the captured value alone. */
    @Test void otherTextsOfTheThreadAreNotTouched() {
        String text = "reset_password: 2024";
        captured("output.value", text);
        assertFalse(CredentialPairs.active());
        assertEquals(text, new WirePrivacy(new KnownSecrets().snapshot(), false).clean("input.value", text));
    }
}
