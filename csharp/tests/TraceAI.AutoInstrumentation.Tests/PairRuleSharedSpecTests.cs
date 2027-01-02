using System.Diagnostics;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using OpenTelemetry;
using OpenTelemetry.Resources;
using TraceAI.AutoInstrumentation.Wire;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

// The shared credential rule. Its examples are spec/auto-instrumentation/credential-rule-fixtures.jsonl: every language reads the same
// file and must give the same text. The other tests here show the rule at the places of this SDK. All keys and texts are made up.
public class PairRuleSharedSpecTests : InitIsolation
{
    private const string Free = "free_text_urls";
    private const string Framed = "whole_url_site";
    private const string R = "<redacted>";
    private const string Bs = "\\";

    private static void Check(string site, string path, string input, string expected) => Assert.Equal(expected, WirePrivacy.ExportScrubString(input, [], path, null, site != Free));
    private static string Export(string text, params string[] secrets) => WirePrivacy.ExportScrubString(text, secrets, "input.value");
    private static AutoConfig Config() => new(new AutoOptions { ApiKey = "explicit-api-key", SecretKey = "explicit-secret-key", ConfigFile = Path.Combine(WireFixtureTests.Repo, "csharp/absent.toml") });
    private static Activity Exported(IEnumerable<KeyValuePair<string, object?>> tags)
    {
        using var activity = new Activity("sample").Start();
        foreach (var tag in tags) activity.SetTag(tag.Key, tag.Value);
        activity.Stop();
        var batch = new Batch<Activity>([activity], 1);
        return Assert.Single(new AutoProcessor(Config()).PrepareExport(in batch, Resource.Empty).Spans);
    }
    private static readonly JsonSerializerOptions Relaxed = new() { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };
    private static object Value(JsonNode node) => node.GetValueKind() switch
    {
        JsonValueKind.String => node.GetValue<string>(),
        JsonValueKind.True => true,
        JsonValueKind.False => false,
        _ => node.AsValue().TryGetValue<long>(out long whole) ? whole : node.GetValue<double>(),
    };

    [Fact]
    public void EverySharedExampleGivesTheSharedText()
    {
        var failures = new List<string>();
        int count = 0, attributes = 0;
        foreach (string line in File.ReadLines(Path.Combine(WireFixtureTests.Repo, "spec/auto-instrumentation/credential-rule-fixtures.jsonl")))
        {
            var example = JsonNode.Parse(line)!;
            // A text with a long run of key characters is written as the list of its parts.
            foreach (string name in new[] { "value", "expected" })
                if (example[name + "_parts"] is JsonArray parts) example[name] = string.Concat(parts.Select(static part => part!.GetValue<string>()));
            string key = example["key"]!.GetValue<string>(), want = example["expected"]!.ToJsonString(Relaxed);
            object value = Value(example["value"]!);
            string actual = JsonSerializer.Serialize(WirePrivacy.ExportScrub(value, [], key), Relaxed);
            if (actual != want) failures.Add($"{example["id"]} {key}: {example["value"]!.ToJsonString(Relaxed)}\n  expected {want}\n  actual   {actual}");
            count++;
            if (key == "input.value") continue;
            // The same as an attribute of a real span. A name that hides every value is masked by its own marker there, and the session id
            // of a span groups traces: its name hides nothing.
            attributes++;
            if (key == AutoProcessor.SessionKey) want = JsonSerializer.Serialize(WirePrivacy.ExportScrub(value, []), Relaxed);
            actual = JsonSerializer.Serialize(Exported([new(key, value)]).GetTagItem(key), Relaxed);
            if (actual != want && !(WirePrivacy.CredentialKey(key) && actual == "\"__REDACTED__\"")) failures.Add($"{example["id"]} {key} on a span\n  expected {want}\n  actual   {actual}");
        }
        Assert.True(failures.Count == 0, $"{failures.Count} differences\n" + string.Join('\n', failures.Take(30)));
        Assert.True(count >= 7587, $"{count} examples");
        Assert.True(attributes >= 200, $"{attributes} attributes");
    }

    // Keys that are known by their form alone, in several places of a text. They are put together here.
    [Theory]
    [InlineData("my key {0} ok")]
    [InlineData("token={0}")]
    [InlineData("{{\"note\":\"{0}\"}}")]
    [InlineData("https://x.example.com/a/{0}/b")]
    [InlineData("\u7528{0}\u767b\u5f55")]
    public void KeysAreReplacedWhereverTheyStand(string text)
    {
        foreach (string key in new[] { "AKIA" + new string('Q', 8) + "7KLMNO42", "xoxb-" + new string('2', 12) + "-abcDEFghiJKLmnoPQRstuVWX", "ghp_" + new string('a', 30) + "B7c8D9" })
            Assert.Equal(string.Format(text, R), Export(string.Format(text, key)));
    }

    [Fact]
    public void ASignedAuthorizationHeaderIsReplacedWhole()
    {
        string value = "AWS4-HMAC-SHA256 Credential=AKIA" + new string('Q', 8) + "7KLMNO42/20261230/us-east-1/s3/aws4_request, Signature=9f3c71d08be24a56c1f7e0d9b8a3426f";
        Assert.Equal("Host: x\r\nAuthorization: " + R + "\r\nAccept: */*", Export("Host: x\r\nAuthorization: " + value + "\r\nAccept: */*"));
        Assert.Equal("curl -H 'Authorization: " + R + "' -d '{}' https://x.example.com", Export("curl -H 'Authorization: " + value + "' -d '{}' https://x.example.com"));
        Assert.Equal("//registry.example.com/:_authToken=" + R, Export("//registry.example.com/:_authToken=" + Guid.Empty.ToString().Replace("0000-0000", "a1b2-c3d4")));
    }

    // Ordinary words that look like a credential name arrive as they were written.
    [Theory]
    [InlineData("{\"pass\": true, \"score\": 0.9}")]
    [InlineData("Here is my grade: {\"pass\": false, \"score\": 1}")]
    [InlineData("{\"pass\": \"The answer is right.\", \"pin\": 13, \"passes\": 4}")]
    [InlineData("Token: the smallest unit a model reads")]
    [InlineData("Key: C major, tempo 120")]
    [InlineData("Tests that pass: 12 of 14, session: morning yoga at 9")]
    [InlineData("password: configured")]
    [InlineData("api_key = os.getenv(\"OPENAI_API_KEY\")")]
    [InlineData("{\"cmd\": \"ls -la\", \"pwd\": \"/srv/app\"}")]
    // A text that begins like JSON and is none.
    [InlineData("[INST] Summarize the report. [/INST]")]
    [InlineData("{name}, please answer in one sentence.")]
    [InlineData("[1] First source\n[2] Second source")]
    // Blanks, the spelling of numbers, escapes and repeated names of JSON stay.
    [InlineData("{ \"a\" : 1.00, \"b\": 1e2,\n \"c\": \"\\u00e9 \\/ x\", \"a\": 2 }")]
    public void OrdinaryTextsAreUnchanged(string text) => Assert.Equal(text, Export(text));

    [Theory]
    [InlineData("password=hunter2", "password=" + R)]
    [InlineData("DB_PASS=swordfish\nPORT=5432", "DB_PASS=" + R + "\nPORT=5432")]
    [InlineData("password=\"correct horse battery staple\", port=1", "password=\"" + R + "\", port=1")]
    // A value of two strings, the first one with its own quote inside.
    [InlineData("db_password='it's9Kq2' + 'Zt7Lm4x', port=1", "db_password='" + R + "' + '" + R + "', port=1")]
    [InlineData("password='it's9Kq2' and 'more words here'", "password='" + R + "' and 'more words here'")]
    [InlineData("Server=db;User Id=sa;Password=Sum;mer,1;Database=shop", "Server=db;User Id=sa;Password=" + R + ";Database=shop")]
    [InlineData("app:\n  password: swordfish\n  port: 80", "app:\n  password: " + R + "\n  port: 80")]
    [InlineData("run login --api-key q7Xk2LmP9vRt4WzB8nYc --verbose", "run login --api-key " + R + " --verbose")]
    [InlineData("{\"user\": \"bob\",  \"pass\": \"swordfish\", \"n\": 1.0}", "{\"user\": \"bob\",  \"pass\": \"" + R + "\", \"n\": 1.0}")]
    [InlineData("{\"token\": {\"a\": 1}, \"card\": {\"pin\": 6858}}", "{\"token\": \"" + R + "\", \"card\": {\"pin\": \"" + R + "\"}}")]
    [InlineData("Result: {\"client_secret\": \"hunter2\", \"pass\": true} done", "Result: {\"client_secret\": \"" + R + "\", \"pass\": true} done")]
    [InlineData("see https://bob:pw@h.example/a?token=abc&page=2#top and go on", "see https://" + R + "@h.example/a?token=" + R + "&page=2#top and go on")]
    // Escapes are undone up to four levels; the edit is made on the text as it was written.
    [InlineData("log password" + Bs + "u003dhunter2, then", "log password" + Bs + "u003d" + R + ", then")]
    [InlineData("{\"m\":\"cfg " + Bs + Bs + Bs + "\"password" + Bs + Bs + Bs + "\": " + Bs + Bs + Bs + "\"hunter2" + Bs + Bs + Bs + "\"\"}", "{\"m\":\"cfg " + Bs + Bs + Bs + "\"password" + Bs + Bs + Bs + "\": " + Bs + Bs + Bs + "\"" + R + Bs + Bs + Bs + "\"\"}")]
    // Cut JSON is read to its cut.
    [InlineData("{\"model\": \"m\", \"api_key\": \"q7Xk2Lm", "{\"model\": \"m\", \"api_key\": \"" + R + "\"")]
    // An unbalanced round bracket does not end a hidden value; one that stays open takes the rest of the text with it.
    [InlineData("{\"credentials\": [1) ab12cd34ef56, 2) gh78ij90kl12], \"x\"", "{\"credentials\": \"" + R + "\", \"x\"")]
    [InlineData("{\"credentials\": {a) ab12cd34ef56, b) [gh78ij90kl12]}, \"x\"", "{\"credentials\": \"" + R + "\", \"x\"")]
    [InlineData("{\"credentials\": [(a) ab12cd34ef56], \"x\"", "{\"credentials\": \"" + R + "\", \"x\"")]
    [InlineData("{\"credentials\": [(ab12cd34ef56], \"x\"", "{\"credentials\": \"" + R + "\"")]
    public void CredentialsAreReplacedAndTheRestOfTheTextStays(string text, string expected)
    {
        Assert.Equal(expected, Export(text));
        Assert.Equal(expected, Export(expected));
    }

    // Requests teach the agent which values to hide later. A verdict under "pass" is none of them, a password is.
    [Fact]
    public void OnlyAValueThatTheRuleHidesIsLearnedFromARequest()
    {
        const string sentence = "The answer is right.", password = "swordfishes";
        static RequestData Body(string json) => new() { Body = Encoding.UTF8.GetBytes(json) };
        KnownSecrets.Register(WirePrivacy.RequestSecrets(Body("{\"pass\": \"" + sentence + "\", \"pin\": \"steel pin, 4 mm\"}")));
        KnownSecrets.Register(WirePrivacy.RequestSecrets(Body("{\"login\": \"bob\", \"pass\": \"" + password + "\"}")));
        var span = Exported([new("output.value", sentence + " We used a steel pin, 4 mm."), new("note", "it was " + password)]);
        Assert.Equal(sentence + " We used a steel pin, 4 mm.", span.GetTagItem("output.value"));
        Assert.Equal("it was " + R, span.GetTagItem("note"));
        Assert.Empty(WirePrivacy.HeaderSecrets(new Dictionary<string, string> { ["X-Pass"] = "The answer is right." }));
        Assert.Equal(["hunter2hunter2"], WirePrivacy.HeaderSecrets(new Dictionary<string, string> { ["X-Passphrase"] = "hunter2hunter2" }));
        Assert.Empty(WirePrivacy.QuerySecrets("https://h.example/?pass=everything"));
        Assert.Equal(["everything"], WirePrivacy.QuerySecrets("https://h.example/?user=bob&pass=everything"));
    }

    // A message that starts like JSON and is none, repeats a name, holds half a surrogate pair or is very deep is a text of the request
    // like any other: the rest of the request is learned from and the content of the span stays.
    [Theory]
    [InlineData("[INST] Hello")]
    [InlineData("{\"a\": 1, \"a\": 2}")]
    [InlineData("{\"a\": \"\\ud83d\"}")]
    [InlineData("deep")]
    public void AMessageThatStartsLikeJsonDoesNotEndTheReadOfTheRequest(string message)
    {
        if (message == "deep") message = new string('[', 45) + "1" + new string(']', 45);
        string body = new JsonObject { ["messages"] = new JsonArray(new JsonObject { ["role"] = "user", ["content"] = message }), ["api_key"] = "made-up-key-123" }.ToJsonString();
        var request = new RequestData { Body = Encoding.UTF8.GetBytes(body) };
        Assert.Equal(["made-up-key-123"], WirePrivacy.RequestSecrets(request));
        Assert.False(request.CredentialDiscoveryIncomplete);
    }

    // The step before the known secrets are replaced leaves the two values of a name and value pair to the rule.
    [Fact]
    public void ANameAndItsValueInTwoMembersAreHiddenOnASpan()
    {
        var span = Exported([new("note", "{\"key\": \"password\", \"value\": \"fafefogog\"}")]);
        Assert.Equal("{\"key\": \"" + R + "\", \"value\": \"" + R + "\"}", span.GetTagItem("note"));
    }

    private static string Repeat(string prefix, string unit, int length)
    {
        var sb = new StringBuilder(prefix, length + unit.Length);
        while (sb.Length < length) sb.Append(unit);
        return sb.ToString(0, length);
    }

    // 1.6 million characters of hostile input end within 10 seconds and show no marker.
    [Theory]
    [InlineData("", "?")]
    [InlineData("http://h.invalid/p?", "a?b?c?d?e?f?g?h?i?j=")]
    [InlineData("http://h.invalid/p?", "a=b&token=TAILV&")]
    [InlineData("http://h.invalid/", "a=b/password=TAILV/")]
    [InlineData("", "a://b:c/")]
    [InlineData("", "key=")]
    [InlineData("", "password=TAILV ")]
    [InlineData("", "user=bob pass=TAILV ")]
    [InlineData("", "password=[")]
    [InlineData("", "password='a ")]
    [InlineData("", "password: a ")]
    [InlineData("", "--password abc ")]
    [InlineData("{", "\"key\": \"")]
    [InlineData("", "<password>")]
    [InlineData("", "eyJ-")]
    [InlineData("", "Bearer ")]
    [InlineData("", "-----BEGIN PRIVATE KEY ")]
    [InlineData("", "curl ")]
    [InlineData("", "\\")]
    [InlineData("", "%25")]
    [InlineData("password=", "a.")]
    [InlineData("password=", "a-")]
    [InlineData("", "password: |\n a\n")]
    public void HostileTextIsReadInLinearTime(string prefix, string unit)
    {
        string input = Repeat(prefix, unit, 1_600_000);
        var watch = Stopwatch.StartNew();
        string actual = Export(input);
        watch.Stop();
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(10), $"{unit} took {watch.Elapsed.TotalSeconds:F1}s");
        // Two of these texts are over a limit and withheld whole: more than 16,384 query pairs, and a hundred thousand brackets that are
        // opened after a credential name and never closed. Every other one is read.
        Assert.Equal(unit is "a=b&token=TAILV&" or "password=[", actual == R);
        // The last word may be cut in the middle.
        Assert.DoesNotContain("TAILV", actual[..^Math.Min(actual.Length, 8)], StringComparison.Ordinal);
    }

    // Values that open again and again inside one long line: read, or withheld whole when the work is over its limit.
    [Theory]
    [InlineData("", "Cookie:http://")]
    [InlineData("", "Cookie:value=")]
    [InlineData("Cookie: a=b;pin", "}=")]
    [InlineData("", "password=@==x://x://")]
    [InlineData("", "Authorization:{")]
    [InlineData("", " or \"password\": ")]
    [InlineData("", "\"password\":{")]
    [InlineData("", "key: A_PASSWORD=eyJabcdefgh.\"password\": or \"")]
    [InlineData("", ";name=\"password\"")]
    [InlineData("", "-----BEGIN PGP PRIVATE KEY BLOCK-----Authorization: Digest Cookie: a=b;{")]
    public void ALongLineOfOpenValuesEndsInBoundedTime(string prefix, string unit)
    {
        string input = Repeat(prefix, unit, 640_000) + ")";
        var watch = Stopwatch.StartNew();
        Export(input);
        watch.Stop();
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(10), $"{unit} took {watch.Elapsed.TotalSeconds:F1}s");
    }

    // Many header blocks in one line, their line breaks escaped: every ordinary word stays, and a credential on the next line is hidden.
    [Fact]
    public void ManyCookieHeadersInOneLineStay()
    {
        string log = Repeat("log: ", "GET /a HTTP/1.1 \\n Cookie: theme=dark; lang=en \\n Host: x.example \\n ", 400_000) + ".";
        Assert.Equal(log, Export(log));
        Assert.Equal(log + "\napi_key=" + R, Export(log + "\napi_key=q7Xk2LmP9vRt4WzB8nYc"));
    }

    // Long ordinary documents in one line, cut and inside a sentence: read like short ones.
    [Theory]
    [InlineData("{\"paths\":{", "\"/a\":{\"parameters\":[{\"name\":\"token\",\"in\":\"query\"}],\"description\":\"a or \\\"b\\\"\",\"properties\":{\"password\":{\"type\":\"string\",\"minLength\":8}}},", "")]
    [InlineData("The file: {\"paths\":{", "\"/a\":{\"parameters\":[{\"name\":\"token\",\"in\":\"query\"}],\"description\":\"a or \\\"b\\\"\",\"properties\":{\"password\":{\"type\":\"string\",\"minLength\":8}}},", "\"x\":{}}} is long.")]
    [InlineData("The file: \"", "client = OpenAI(api_key=os.environ[\\\"KEY\\\"] or \\\"none\\\")\\n", "\" is long.")]
    public void ALongDocumentInOneLineIsRead(string open, string unit, string close)
    {
        string text = open + Repeat("", unit, unit.Length * 4000) + close, credential = "\napi_key=q7Xk2LmP9vRt4WzB8nYc";
        string actual = Export(text + credential);
        Assert.EndsWith("\napi_key=" + R, actual);
        // What stays of one unit stays of all of them.
        string one = Export(open + unit + close + credential), two = Export(open + unit + unit + close + credential);
        Assert.Equal(one.Length + 3999 * (two.Length - one.Length), actual.Length);
        Assert.True(two.Length - one.Length > unit.Length / 2);
    }

    [Theory]
    [InlineData("name=\"password\"\r\n\r\nhunter2\r\n--b", "name=\"password\"\r\n\r\n" + R + "\r\n--b")]
    [InlineData("name=\"password\"; x=y\nContent-Type: text/plain\nA: b\n\nhunter2\n--b", "name=\"password\"; x=y\nContent-Type: text/plain\nA: b\n\n" + R + "\n--b")]
    [InlineData("name=\"password\"\n\nhunter2\nmore", "name=\"password\"\n\nhunter2\nmore")]
    [InlineData("name=\"password\"\nno header\n\nhunter2\n--b", "name=\"password\"\nno header\n\nhunter2\n--b")]
    [InlineData("name=\"password\"\n\n\nhunter2\n--b", "name=\"password\"\n\n\nhunter2\n--b")]
    public void AFieldOfAFormBodyIsRead(string text, string expected) => Assert.Equal(expected, Export("Content-Disposition: form-data; " + text)["Content-Disposition: form-data; ".Length..]);

    // User information, value shapes and magic bytes read as the reference reads them: whitespace includes U+001C-U+001F, the i
    // flag folds dotless i and long s, and padding already in a base64 prefix is accepted.
    [Theory]
    [InlineData(Framed, "x", "http://u:p@h/x", "http://<redacted>@h/x")]
    [InlineData(Framed, "x", "https://u:@h/x", "https://<redacted>@h/x")]
    [InlineData(Framed, "x", "https://:p@h/x", "https://<redacted>@h/x")]
    [InlineData(Framed, "x", "http://a:b:c@h", "http://<redacted>@h")]
    [InlineData(Free, "x", "HTTPS://u:p@h?x=1", "HTTPS://<redacted>@h?x=1")]
    [InlineData(Framed, "x", "http://a:@b@c", "http://<redacted>@c")]
    [InlineData(Framed, "x", "BEARER\u001cabcdefghTAILVTAILV", "<redacted>")]
    [InlineData(Free, "x", "Bearer abcdefgh\u0131TAILVTAIL99", "<redacted>\u0131TAILVTAIL99")]
    [InlineData(Framed, "x", "Ba\u017Fic abcdefgh12345678", "<redacted>")]
    [InlineData(Framed, "x", "/9j/QUE=", "<omitted: 8 base64 chars>")]
    [InlineData(Free, "x", "/9j/QQ==", "<omitted: 8 base64 chars>")]
    // The eleven bits of an MP3 frame, but too short for that signature (min_chars).
    [InlineData(Framed, "x", "//QQ=", "//QQ=")]
    [InlineData(Free, "x", "//AA==", "//AA==")]
    public void PairRuleGroup1_UserInformationShapesAndMagicBytesAsTheReferenceReadsThem(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData("x data:text/plain;base64,QUJD\npassword=hunter2, port=1", "x <omitted: 4 base64 chars>\npassword=<redacted>, port=1")]
    [InlineData("data:text/plain;base64,QUJD\nQUJD\npassword: hunter2", "<omitted: 9 base64 chars>\npassword: <redacted>")]
    [InlineData("x data:text/plain;base64,QUJD\n--password hunter2 end", "x <omitted: 4 base64 chars>\n--password <redacted> end")]
    [InlineData("https://h.invalid/p?image=data:image/png;base64,QUJD&token=abc", "https://h.invalid/p?image=<omitted: 4 base64 chars>&token=<redacted>")]
    public void MediaAndCredentialsInOneText(string input, string expected) => Check(Free, "x", input, expected);

    // An access key that ends at an escape of a JSON string, next to a credential in another member.
    [Fact]
    public void AnAwsKeyNextToABackslashInAJsonStringIsHidden()
    {
        string value = "{\"a\": \"AKIAIOSFODNN7EXAMPLE" + Bs + "u00e9\", \"b\": \"log password" + Bs + Bs + "u003dhunter2\"}";
        string actual = Export(value);
        Assert.Equal("{\"a\": \"" + R + Bs + "u00e9\", \"b\": \"log password" + Bs + Bs + "u003d" + R + "\"}", actual);
        Assert.Equal(actual, Export(actual));
    }

    // A registered secret that runs across two members is matched on the text as it is written.
    [Fact]
    public void ARegisteredSecretAcrossMembersIsHidden()
    {
        const string secret = "SEC12345\", \"y\": \"RET67890";
        string actual = Export("{\"b\": \"plain\", \"x\": \"SEC12345\", \"y\": \"RET67890\"}", secret);
        Assert.Equal("{\"b\": \"plain\", \"x\": \"" + R + "\"}", actual);
        Assert.Equal(actual, Export(actual, secret));
    }

    // A registered secret that is written as a number: the JSON stays JSON.
    [Fact]
    public void ARegisteredSecretInAJsonNumberIsHidden()
        => Assert.Equal("{\"n\": \"" + R + "\", \"m\": 1.50}", Export("{\"n\": 4821993377, \"m\": 1.50}", "4821993377"));

    [Fact]
    public void FinalTagKeyCollisionWithholdsBothValues()
    {
        var tags = new Dictionary<string, object?> { ["a FABLE" + Bs + "/123"] = 1L, ["a F" + Bs + "u0041BLE" + Bs + "/123"] = 2L };
        var pair = Assert.Single(WirePrivacy.EmitTags(tags, ["FABLE/123"]));
        Assert.Equal("a " + R, pair.Key);
        Assert.Equal(R, pair.Value);
    }

    // A pass that runs before the known secrets are replaced leaves the text alone: a cut could split a known secret in two.
    [Fact]
    public void OnlyTheFullPassAppliesTheRule()
    {
        const string text = "log password=hunter2 then more";
        Assert.Equal(text, WirePrivacy.ScrubString(text, [], "", null, false, shapes: false));
        Assert.Equal("log password=" + R + " then more", WirePrivacy.ScrubString(text, [], "", null, false));
    }
}
