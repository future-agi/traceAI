package ai.traceai.auto;

import java.nio.file.Files;
import java.util.*;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/** Which environment variables the agent reads as secrets when it starts, from the cases all agents share. */
class EnvironmentVariablesTest {
    @Test void onlyTheValueOfASecretVariableIsReplaced() throws Exception {
        Object cases = WireCore.parse(Files.readString(WireFixturesTest.SPEC.resolve("environment-variables.json")));
        for (String kind : List.of("secret", "not_secret")) {
            int count = 0;
            for (Object row : WireCore.list(WireCore.get(cases, kind))) {
                // This agent does not read the vocabulary words (pwd, pass, pin, ...) in the name of a variable.
                if (Boolean.TRUE.equals(WireCore.get(row, "vocabulary"))) continue;
                String name = (String)WireCore.get(row, "name"), value = (String)WireCore.get(row, "value");
                var registry = new KnownSecrets(); registry.seed(null, Map.of(name, value));
                assertEquals("open " + (kind.equals("secret") ? "<redacted>" : value) + " now", registry.snapshot().scrub("open " + value + " now"), name + "=" + value);
                count++;
            }
            assertTrue(count > 0, kind);
        }
    }
}
