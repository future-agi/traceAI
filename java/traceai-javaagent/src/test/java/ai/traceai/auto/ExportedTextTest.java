package ai.traceai.auto;

import java.util.*;
import org.junit.jupiter.api.DynamicTest;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestFactory;
import static org.junit.jupiter.api.Assertions.*;

/**
 * Texts as the agent exports them, each with its exact output, on the capture pass and on the exporter's pass after it: ordinary text
 * stays whole, credentials become the placeholder.
 */
class ExportedTextTest {
    private static final String R = "<redacted>";

    private static final List<String> ORDINARY = List.of(
        // code
        "const token = await getToken({ req, secret: process.env.NEXTAUTH_SECRET });\nif (!token) return res.status(401).end();",
        "max(scores, key=scores.get)", "session = requests.Session()", "client = OpenAI(api_key=api_key_value)",
        "def check(self, password: str, *, key: bytes | None = None) -> bool:\n    return hmac.compare_digest(self.key, key)",
        "class Login(BaseModel):\n    user: str\n    password: SecretStr\n    api_key: str | None = None",
        "password = payload.password", "password: string | null;", "ApiKey: c.key,", "setUser({ ...user, password: e.target.value })",
        // settings
        "cache_key: products-v3", "foreign_key: users.id", "secretKey: tls.key", "key_bindings: emacs", "has_password: true",
        "api_key_env: OPENAI_API_KEY", "ansible_ssh_private_key: ~/.ssh/deploy", "export PWD=packages/core", "PWD=C:/Users/ann/project",
        // logs and tool output
        "session: user=42, started=10:15, pages=7", "{\"ts\": \"2026-12-30T10:15:02Z\", \"msg\": \"session: closed after 12 s\"}",
        "{\"ts\": \"2026-12-30T10:15:09Z\", \"msg\": \"signature: does not match\"}", "db check: pass (12 ms), smtp check: pass (40 ms)",
        "checks: pass=41 fail=0 skip=2", "password: 0 errors, 2 warnings", "map[Accept:[*/*] Cookie:[theme=dark; lang=en]] status=200",
        "HTTP/1.1 200 OK\r\nAccept-Language: de-DE,de;q=0.9\r\n\r\n{}", "{\"route\": \"users/password:reset\"}",
        "curl -H 'X-Request-Id: 550e8400-e29b-41d4-a716-446655440000' https://api.example.com/v1/a", "/home/ann/src",
        "{\"query\": \"SELECT name FROM t WHERE pass = 1 ORDER BY id\"}", "{\"id\":1,\"a\":\"x\"}",
        // scores
        "{\"user_pass_rate\": 0.93, \"db_pass_rate\": 1.0}", "Verdict:\n{\n  \"pass\": 1,\n  \"why\": \"short and correct\"\n}",
        "Tests that pass: 12 of 14", "login_pass=partly", "{\"http_pass\": 120, \"http_fail\": 3}", "pass : oui, note : 8/10",
        "Rubric: pass = names both causes, fail = names none", "intent scores: reset_password=0.91 track_order=0.04 refund=0.05",
        "Score card\n- service_pass: 1450\n- service_fail: 12\n- email_pass=88\n- user_pass=partly",
        // sentences
        "Auth: works on staging, fails in production", "The answer is right.", "All three steps were done.", "Remove the --password switch",
        "Bitte --password verwenden!", "Password: berhasil diubah", "Contrase\u00f1a: cambiada correctamente",
        "\u041f\u0430\u0440\u043e\u043b\u044c: \u0443\u0441\u043f\u0435\u0448\u043d\u043e \u0438\u0437\u043c\u0435\u043d\u0451\u043d",
        "Passwords: 10000 were tested", "Cookie: temp=180C, time=12min", "Cookie: flour=200g, sugar=90g, butter=120g",
        "Knitting key: k2tog, p2, yo", "Key: collect it at the front desk, room 204", "Mountain pass: 2,469 m, open June to October",
        "Pin code of Pune: 411001", "Signature: Dr. A. Moreau, 30 Dec 2026", "we want to negotiate conditions before the digest of the report",
        "In RSA the public_key=(17, 3233) and private_key=(2753, 3233)", "Token contract: 0xdAC17F958D2ee523a2206206994597C13D831ec7",
        "  --api-key string   key of the service",
        // files
        "/data/session_date=2026-01-01/part-0.parquet", "wrote /data/session_date=2026-01-01/part-0.parquet in 4 s", "s3://lake/session_date=2026-01-01/x",
        "{\"path\": \"/warehouse/token_type=a/key=5/f.csv\", \"rows\": 12}",
        // tool calls and addresses
        "{\"type\": \"function\", \"function\": {\"name\": \"move_servo\", \"arguments\": \"{\\\"pin\\\": 9, \\\"angle\\\": 45}\"}}",
        "{\"service\": {\"pass\": 14, \"fault\": 3}, \"smash\": {\"pass\": 9, \"fault\": 1}}", "https://example.com/p?lang=de&sort=price",
        "https://example.com/docs/auth/overview#passwords", "https://maps.example.com/?pin=52.5163,13.3777&access=free");

    /** Credentials by their form, joined from parts. */
    private static final Map<String, String> KEYS = new LinkedHashMap<>();
    static {
        KEYS.put("provider key", "sk-" + "proj-Zx81kQm4Lr7Tb2Vw9Yc3Hd6Nf5Gs0Jp");
        KEYS.put("access key", "AKIA" + "Q3EXAMPLE7KLMNO4");
        KEYS.put("token", "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiI0MjE3In0.Qm9ndXNTaWduYXR1cmVWYWx1ZTEyMw");
        KEYS.put("bearer value", "Bearer " + "q8W2e4R6t1Y3u5I7");
        KEYS.put("private key", "-----BEGIN " + "PRIVATE KEY-----\\nMIIEvQSynthetic0123\\n-----END " + "PRIVATE KEY-----");
    }
    /** Each frame holds {@code @}, where the credential stands; the expected output is the frame with the placeholder there. */
    private static final List<String> FRAMES = List.of("@", "use @ now", "401 for @, see the log", "```\n@\n```", "{\"note\":\"@\",\"ok\":true}",
        "it said {\"note\":\"@\"} twice", "\u7528@\u767b\u5f55", "\u041a\u043b\u044e\u0447@ \u0433\u043e\u0442\u043e\u0432", "\u30ad\u30fc@\u3067\u3059", "caf\u00e9@ ok");

    /** Text and exact output. */
    private static final String[][] NAMED = {
        {"{\"id\":1,\"user\":\"ann\",\"token\":\"kestrel7713\",\"ok\":true}", "{\"id\":1,\"user\":\"ann\",\"token\":\"<redacted>\",\"ok\":true}"},
        {"{\"config\":\"{\\\"password\\\":\\\"kestrel77\\\"}\"}", "{\"config\":\"{\\\"password\\\":\\\"<redacted>\\\"}\"}"},
        {"[{\"api_key\":\"kestrel7713\"},{\"id\":2,\"user\":\"ben\"}]", "[{\"api_key\":\"<redacted>\"},{\"id\":2,\"user\":\"ben\"}]"},
        {"Result:\n{\"id\":1,\"token\":\"kestrel7713\"}\n{\"id\":2,\"user\":\"ben\"}", "Result:\n{\"id\":1,\"token\":\"<redacted>\"}\n{\"id\":2,\"user\":\"ben\"}"},
        {"```json\n{\"token\":\"kestrel7713\",\"ok\":true}\n{\"id\":2}\n```", "```json\n{\"token\":\"<redacted>\",\"ok\":true}\n{\"id\":2}\n```"},
        {"got {\"client_secret\":\"kestrel7713\"} back", "got {\"client_secret\":\"<redacted>\"} back"},
        {"said {\"password\": \"kestrel7713\", \"note\": \"cut he", "said {\"password\": \"<redacted>\", \"note\": \"cut he"},
        {"https://x.example.com/a?token=kestrel7713&page=2", "https://x.example.com/a?token=<redacted>&page=2"},
        {"open https://x.example.com/a?page=2&api_key=kestrel7713#top now", "open https://x.example.com/a?page=2&api_key=<redacted>#top now"},
        {"url = 'https://x.example.com/a?key=kestrel7713&page=2'", "url = 'https://x.example.com/a?key=<redacted>&page=2'"},
        {"see /callback?access_token=kestrel7713&state=ok then", "see /callback?access_token=<redacted>&state=ok then"},
        {"https://bob:kestrel7713@x.example.com/a?page=2", "https://<redacted>@x.example.com/a?page=2"},
        {"clone https://kestrel7713:@x.example.com/r.git now", "clone https://<redacted>@x.example.com/r.git now"},
        {"clone https://:kestrel7713@x.example.com/r.git now", "clone https://<redacted>@x.example.com/r.git now"},
        {"{\"url\":\"https://x.example.com/a?sig=kestrel7713&page=2\",\"ok\":true}", "{\"url\":\"https://x.example.com/a?sig=<redacted>&page=2\",\"ok\":true}"},
        // the value of a query runs to the end of the address, which is an ASCII blank
        {"https://x.example.com/a?token=kestrel\u00a07713 next", "https://x.example.com/a?token=<redacted> next"},
        // pairs behind '#', in a path segment and after a second '?'
        {"https://x.example.com/cb#access_token=kestrel7713&state=ok", "https://x.example.com/cb#access_token=<redacted>&state=ok"},
        {"go to https://x.example.com/cb#id_token=kestrel7713 now", "go to https://x.example.com/cb#id_token=<redacted> now"},
        {"https://x.example.com/password=kestrel7713/b", "https://x.example.com/password=<redacted>/b"},
        {"https://x.example.com/?next=https://y.example.com/?sig=kestrel7713&page=2", "https://x.example.com/?next=https://y.example.com/?sig=<redacted>&page=2"},
        // the user information of an address inside another address
        {"{\"content\":\"/token=;https://bob:kestrel77@x.example.com/\"}", "{\"content\":\"/token=;https://<redacted>@x.example.com/\"}"},
        {"https://a.example.com/token=;https://bob:kestrel77@x.example.com/", "https://a.example.com/token=<redacted>//<redacted>@x.example.com/"},
        {"/r/https://bob:kestrel77@x.example.com/a", "/r/https://<redacted>@x.example.com/a"},
        {"https://x.example.com/cb#token=https://bob:a&kestrel77@y.example.com/ ok", "https://x.example.com/cb#token=<redacted> ok"},
        {"https://x.example.com/?a=b?token=https://bob:a&kestrel77@y.example.com/ ok", "https://x.example.com/?a=b?token=<redacted> ok"},
        {"pic data:image/png;base64,iVBORw0KGgo=https://bob:kestrel77@x.example.com/?token=kestrel7713 ok", "pic <omitted: data URI> ok"},
        {"/r?https://token=ab:kestrel77@x.example.com/", "/r?https://<redacted>"},
        {"see https://x.example.com/a;https://bob:kestrel77@y.example.com/ now", "see https://x.example.com/a;https://<redacted>@y.example.com/ now"},
        // a credential that begins in an address and runs on past its end is replaced whole
        {"https://x.example.com/cb#token=Bearer q8W2e4R6t1Y3u5I7 done", "https://x.example.com/cb#token=<redacted> done"},
        {"https://x.example.com/token=Bearer q8W2e4R6t1Y3u5I7 done", "https://x.example.com/token=<redacted> done"},
        {"https://x.example.com/?a=b?token=Bearer q8W2e4R6t1Y3u5I7 done", "https://x.example.com/?a=b?token=<redacted> done"},
    };

    private static void check(String text, String expected, KnownSecrets.Snapshot secrets) {
        for (boolean framed : List.of(true, false)) {
            Object exported = new WirePrivacy(secrets, false).clean("input.value", text, WirePrivacy.Scope.EMPTY, framed);
            assertEquals(expected, exported);
            assertEquals(expected, new WirePrivacy(secrets, false).clean("input.value", exported, WirePrivacy.Scope.EMPTY, framed), "exported again");
        }
    }
    private static void check(String text, String expected) { check(text, expected, new KnownSecrets().snapshot()); }

    @TestFactory Collection<DynamicTest> ordinaryTextStaysWhole() {
        return ORDINARY.stream().map(text -> DynamicTest.dynamicTest(WireCore.dump(text), () -> check(text, text))).toList();
    }

    @TestFactory Collection<DynamicTest> aCredentialIsReplacedByItsForm() {
        List<DynamicTest> tests = new ArrayList<>();
        KEYS.forEach((label, key) -> { for (String frame : FRAMES) tests.add(DynamicTest.dynamicTest(label + " in " + WireCore.dump(frame), () -> check(frame.replace("@", key), frame.replace("@", R)))); });
        return tests;
    }

    @TestFactory Collection<DynamicTest> aCredentialIsReplacedByItsName() {
        return Arrays.stream(NAMED).map(row -> DynamicTest.dynamicTest(WireCore.dump(row[0]), () -> check(row[0], row[1]))).toList();
    }

    /** A registered secret is replaced whole wherever it stands, also where a credential name or an address holds only a part of it. */
    @Test void aRegisteredSecretIsReplacedWhole() {
        var registry = new KnownSecrets();
        registry.register("correct horse battery"); registry.register("pa1,ss2}wo3"); registry.register("aa11&token=bb22");
        var secrets = registry.snapshot();
        String[][] rows = {
            {"the word is correct horse battery today", "the word is <redacted> today"},
            {"{\"note\":\"correct horse battery\"}", "{\"note\":\"<redacted>\"}"},
            {"https://x.example.com/cb#token=correct horse battery done", "https://x.example.com/cb#token=<redacted> done"},
            {"https://x.example.com/token=correct horse battery done", "https://x.example.com/token=<redacted> done"},
            {"https://x.example.com/cb#x=aa11&token=bb22", "https://x.example.com/cb#x=<redacted>"},
            {"said \"token\": pa1,ss2}wo3, \"b\": 1", "said \"token\": \"<redacted>\", \"b\": 1"},
        };
        for (String[] row : rows) check(row[0], row[1], secrets);
    }

    /** The pair rule is read at each call: a text is exported the same before the rule was on and after it. */
    @Test void turningThePairRuleOnAndOffLeavesNoTrace() {
        String text = "log in with password=kestrel7713 now", mixed = "\u7528" + KEYS.get("provider key");
        check(mixed, "\u7528" + R);
        CredentialPairs.setEnabledForTests(true);
        try { check(text, "log in with password=" + R); }
        finally { CredentialPairs.setEnabledForTests(false); }
        check(mixed, "\u7528" + R);
    }
}
