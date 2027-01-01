using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using TraceAI.AutoInstrumentation.Wire;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

// RED tests for the credential pair rule and the URL catalog extensions of the shared spec.
// Every expected value below was computed by the Python Reference (spec/auto-instrumentation/generate_privacy_fixtures.py)
// with Reference(catalog).scrub(value, path, None, (), framed=site != "free_text_urls"). Inputs are synthetic markers.
public class PairRuleSharedSpecTests : InitIsolation
{
    private const string Free = "free_text_urls";
    private const string Framed = "whole_url_site";
    private const string JsonPrefix = "@json:";

    // Same evaluation as PrivacyCatalogTests.Actual: objects and arrays through WirePrivacy.ExportScrub then JSON-parse, strings through ScrubString.
    private static void Check(string site, string path, string input, string expected)
    {
        bool framed = site != Free;
        if (input.StartsWith(JsonPrefix, StringComparison.Ordinal))
        {
            var node = JsonNode.Parse(input.Substring(JsonPrefix.Length))!;
            string clean = (string)WirePrivacy.ExportScrub(node, [], path, null, framed);
            JsonNode? actual = clean.StartsWith('<') ? JsonValue.Create(clean) : JsonNode.Parse(clean);
            JsonNode? want = expected.StartsWith(JsonPrefix, StringComparison.Ordinal) ? JsonNode.Parse(expected.Substring(JsonPrefix.Length)) : JsonValue.Create(expected);
            Assert.True(JsonNode.DeepEquals(want, actual), "expected " + want?.ToJsonString() + " actual " + actual?.ToJsonString());
            return;
        }
        Assert.Equal(expected, WirePrivacy.ExportScrubString(input, [], path, null, framed));
    }


    [Theory]
    [InlineData(Framed, "out.text", "note password=TAILV rest of the line here", "note password=<redacted>")]
    [InlineData(Free, "out.text", "run --password TAILV more words after", "run --password <redacted> more words after")]
    [InlineData(Framed, "out.text", "call -password TAILV and then TAILX", "call -password <redacted> and then TAILX")]
    [InlineData(Free, "out.text", "say \"password\": TAILV tail words", "say \"password\": \"<redacted>\"")]
    [InlineData(Framed, "out.text", "login: user pass: TAILV, then TAILX; ok", "login: user pass: <redacted>")]
    [InlineData(Free, "out.text", "secret=TAILV and TAILX; other=1", "secret=<redacted>; other=1")]
    [InlineData(Framed, "out.text", "{\"n\":\"x password=TAILV tail\",\"m\":\"{\\\"k\\\":1,\\\"token\\\":\\\"TAILV\\\"}\"}", "{\"n\":\"x password=<redacted>\",\"m\":\"{\\\"k\\\":1,\\\"token\\\":\\\"<redacted>\\\"}\"}")]
    [InlineData(Framed, "out.text", "api_key: TAILV two words, three", "api_key: <redacted>")]
    [InlineData(Framed, "out", "@json:{\"a\": \"x password=TAILV tail\", \"b\": \"{\\\"n\\\": 1, \\\"token\\\": \\\"TAILV\\\"}\", \"c\": \"plain\"}", "@json:{\"a\": \"x password=<redacted>\", \"b\": \"{\\\"n\\\":1,\\\"token\\\":\\\"<redacted>\\\"}\", \"c\": \"plain\"}")]
    [InlineData(Free, "out", "@json:{\"msg\": \"api_key: TAILV z\", \"keep\": [\"one password=TAILX end\", 2]}", "@json:{\"msg\": \"api_key: <redacted>\", \"keep\": [\"one password=<redacted>\", 2]}")]
    public void PairRuleGroup1_CredentialPairValueRunsToTrueEnd(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "http.url", "https://h.invalid/a/note password=TAILV more/b?x=1", "https://h.invalid/a/note password=<redacted>")]
    [InlineData(Framed, "http.url", "https://h.invalid/p#the password=TAILV tail words", "https://h.invalid/p#the password=<redacted>")]
    [InlineData(Framed, "http.url", "https://h.invalid/?token=TAILV#password=TAILX tail", "https://h.invalid/?token=<redacted>")]
    [InlineData(Framed, "http.url", "https://h.invalid/p q?x=1#note token=TAILV more", "https://h.invalid/p q?x=1#note token=<redacted>")]
    [InlineData(Framed, "http.url", "http://h.invalid/a b password=TAILV c/d", "http://h.invalid/a b password=<redacted>")]
    [InlineData(Framed, "http.url", "https://h.invalid/?q=see password=TAILV here&n=1", "https://h.invalid/?q=see password=<redacted>")]
    [InlineData(Framed, "http.url", "/rel/path note secret=TAILV rest?x=1", "/rel/path note secret=<redacted>")]
    public void PairRuleGroup2_WholeUrlSkipsOnlyCatalogSpans(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "http.url", "https://h.invalid/p?a=1#token=TAILV&b=2", "https://h.invalid/p?a=1#token=<redacted>&b=2")]
    [InlineData(Framed, "http.url", "https://h.invalid/p?a=1?token=TAILV&b=2", "https://h.invalid/p?a=1?token=<redacted>&b=2")]
    [InlineData(Framed, "http.url", "https://h.invalid/password=TAILV/x", "https://h.invalid/password=<redacted>/x")]
    [InlineData(Framed, "http.url", "https://h.invalid/a/token%3DTAILV/x", "https://h.invalid/a/token%3D<redacted>/x")]
    [InlineData(Free, "http.url", "see https://h.invalid/p#password=TAILV now", "see https://h.invalid/p#password=<redacted>")]
    [InlineData(Free, "http.url", "see https://h.invalid/p?a=1?secret=TAILV&b=2 now", "see https://h.invalid/p?a=1?secret=<redacted>")]
    [InlineData(Free, "http.url", "visit https://h.invalid/a/password=TAILV/b ok", "visit https://h.invalid/a/password=<redacted>")]
    [InlineData(Framed, "http.url", "https://h.invalid/p?a=1#x=2&password=TAILV", "https://h.invalid/p?a=1#x=2&password=<redacted>")]
    public void PairRuleGroup3_UrlFragmentSecondQuestionAndPathPairs(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "http.url", "https://h.invalid/?dbPass=TAILV&a=1", "https://h.invalid/?dbPass=<redacted>&a=1")]
    [InlineData(Framed, "http.url", "https://h.invalid/p#db.pwd=TAILV&a=1", "https://h.invalid/p#db.pwd=<redacted>&a=1")]
    [InlineData(Framed, "http.url", "https://h.invalid/user-pin=TAILV/x", "https://h.invalid/user-pin=<redacted>/x")]
    [InlineData(Framed, "headers.X-Pin", "TAILV", "<redacted>")]
    [InlineData(Free, "out.text", "x passcode=TAILV y", "x passcode=<redacted>")]
    [InlineData(Free, "out.text", "a dbPass=TAILV b", "a dbPass=<redacted>")]
    [InlineData(Framed, "out", "@json:{\"dbPass\": \"TAILV\", \"user-pin\": \"TAILX\", \"keep\": \"k\"}", "@json:{\"dbPass\": \"<redacted>\", \"user-pin\": \"<redacted>\", \"keep\": \"k\"}")]
    [InlineData(Framed, "out.text", "note passphrase=TAILV more", "note passphrase=<redacted>")]
    [InlineData(Framed, "out.text", "x passwd: TAILV z", "x passwd: <redacted>")]
    [InlineData(Free, "out.text", "use X-Pin=TAILV now", "use X-Pin=<redacted>")]
    public void PairRuleGroup4_VocabularyWordsAtEverySite(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "say \"password\": \"TAILV x\" rest", "say \"password\": \"<redacted>\" rest")]
    [InlineData(Framed, "out.text", "say password: 'TAILV x' rest here", "say password: <redacted>")]
    [InlineData(Free, "out.text", "say \\\"password\\\": \\\"TAILV x\\\" rest", "say \\\"password\\\": \\\"<redacted>\\\" rest")]
    [InlineData(Free, "out.text", "say &quot;password&quot;: &quot;TAILV x&quot; rest", "say &quot;password&quot;: &quot;<redacted>&quot; rest")]
    [InlineData(Framed, "out.text", "x \"token\": 12345, y", "x \"token\": \"<redacted>\", y")]
    [InlineData(Framed, "out.text", "x \"token\": true} y", "x \"token\": \"<redacted>\"} y")]
    [InlineData(Framed, "out.text", "x \"token\": null] y", "x \"token\": \"<redacted>\"] y")]
    [InlineData(Framed, "out.text", "x \"token\": {\"a\":1, \"b\":2} tail words", "x \"token\": \"<redacted>\"")]
    [InlineData(Framed, "out.text", "x \"token\": [1, 2] tail words", "x \"token\": \"<redacted>\"")]
    public void PairRuleGroup5_JsonQuotedNameValueEnds(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out", "@json:{\"p secret: TAILV z\": \"1\", \"q\": \"2\"}", "@json:{\"p secret: <redacted>\": \"<redacted>\", \"q\": \"2\"}")]
    [InlineData(Framed, "out", "@json:{\"x password=TAILV\": \"v\", \"keep\": \"k\"}", "@json:{\"x password=<redacted>\": \"<redacted>\", \"keep\": \"k\"}")]
    [InlineData(Framed, "out", "@json:{\"a password=TAILV\": \"1\", \"a password=TAILX\": \"2\", \"b\": \"3\"}", "@json:{\"a password=<redacted>\": \"<redacted>\", \"b\": \"3\"}")]
    [InlineData(Framed, "out", "@json:{\"k https://h.invalid/?secret=TAILV#f\": \"1\", \"k https://h.invalid/?secret=TAILX#f\": \"2\"}", "@json:{\"k https://h.invalid/?secret=<redacted>\": \"<redacted>\"}")]
    [InlineData(Free, "out", "@json:{\"n token=TAILV\": {\"in\": \"x\"}, \"n token=TAILX\": \"y\"}", "@json:{\"n token=<redacted>\": \"<redacted>\"}")]
    public void PairRuleGroup6_MapKeysAndCollisions(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "x a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.password=TAILV tail", "<redacted>")]
    [InlineData(Free, "out.text", "x a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.token=TAILV tail", "<redacted>")]
    [InlineData(Framed, "a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.note", "TAILV", "<redacted>")]
    [InlineData(Framed, "a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.note", "plain TAILV text", "<redacted>")]
    [InlineData(Free, "a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.x", "password=TAILV", "<redacted>")]
    public void PairRuleGroup7_DepthBudgetExportsPlaceholder(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "x nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn=TAILV tail", "x nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn=<redacted>")]
    [InlineData(Free, "out.text", "x nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn=TAILV tail words", "x nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn=<redacted>")]
    [InlineData(Framed, "out.text", "x wwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwww=TAILV z", "x wwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwww=<redacted>")]
    [InlineData(Framed, "out.text", "https://h.invalid/p?a?b?c?d?e?f?g?h?i?j=TAILV&k=1", "https://h.invalid/p?a?b?c?d?e?f?g?h?i?j=<redacted>&k=1")]
    [InlineData(Free, "out.text", "see https://h.invalid/p?a?b?c?d?e?f?g?h?i?j=TAILV&k=1 now", "see https://h.invalid/p?a?b?c?d?e?f?g?h?i?j=<redacted>&k=1 now")]
    [InlineData(Framed, "out.text", "https://h.invalid/p??????????x=TAILV&k=1", "https://h.invalid/p??????????x=<redacted>&k=1")]
    public void PairRuleGroup8_BoundedNamesFailClosed(string site, string path, string input, string expected) => Check(site, path, input, expected);

    private static string Repeat(string prefix, string unit, int length)
    {
        var sb = new StringBuilder(prefix, length + unit.Length);
        while (sb.Length < length) sb.Append(unit);
        return sb.ToString(0, length);
    }
    private static string Adversarial(string kind) => kind switch
    {
        "question_marks" => Repeat("", "?", 1_600_000),
        "url_question_chain" => Repeat("http://h.invalid/p?", "a?b?c?d?e?f?g?h?i?j=", 1_600_000),
        "long_names" => Repeat("x ", new string('n', 200) + "=", 1_600_000),
        "many_pairs" => Repeat("x ", "password=TAILV ", 1_600_000),
        "query_pairs" => Repeat("http://h.invalid/p?", "a=b&token=TAILV&", 1_600_000),
        "long_query_pairs" => Repeat("http://h.invalid/p?", "a=" + new string('v', 185) + "&token=TAILV&", 1_600_000),
        _ => throw new ArgumentException(kind),
    };

    // 1.6M characters of adversarial input must finish within 10 seconds and equal the Python reference output (SHA-256 prefix, 16 hex).
    [Theory]
    [InlineData("question_marks", Free, "9e6fbc86f1fb4d00")]
    [InlineData("question_marks", Framed, "9e6fbc86f1fb4d00")]
    [InlineData("url_question_chain", Free, "23dcc224e6ef9997")]
    [InlineData("url_question_chain", Framed, "23dcc224e6ef9997")]
    [InlineData("long_names", Free, "2f4768b5b1796b11")]
    [InlineData("long_names", Framed, "2f4768b5b1796b11")]
    [InlineData("many_pairs", Free, "092a1df4341050a7")]
    [InlineData("many_pairs", Framed, "092a1df4341050a7")]
    // 100,000 query pairs: more than limits.max_nodes (16,384), the query hint index budget of this SDK, so the whole value is the
    // placeholder (fail closed; the reference has no such budget for query pairs). Under the budget the output is the reference's.
    [InlineData("query_pairs", Free, "3a2d1afa44d10120")]
    [InlineData("query_pairs", Framed, "3a2d1afa44d10120")]
    [InlineData("long_query_pairs", Free, "491bba268a61d04e")]
    [InlineData("long_query_pairs", Framed, "b493501e4c31f83b")]
    public void PairRuleGroup9_LinearTimeOnAdversarialInput(string kind, string site, string sha256Prefix)
    {
        string input = Adversarial(kind);
        Assert.Equal(1_600_000, input.Length);
        var watch = Stopwatch.StartNew();
        string actual = WirePrivacy.ExportScrubString(input, [], "out.text", null, site != Free);
        watch.Stop();
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(10), $"{kind} took {watch.Elapsed.TotalSeconds:F1}s");
        string digest = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(actual))).ToLowerInvariant().Substring(0, 16);
        Assert.Equal(sha256Prefix, digest);
    }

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
    [InlineData(Free, "x", "Bearer abcdefgh\u0131TAILVTAIL99", "<redacted>")]
    [InlineData(Framed, "x", "Ba\u017Fic abcdefgh12345678", "<redacted>")]
    [InlineData(Framed, "x", "/9j/QUE=", "<omitted: 8 base64 chars>")]
    [InlineData(Free, "x", "/9j/QQ==", "<omitted: 8 base64 chars>")]
    // The eleven bits of an MP3 frame, but too short for that signature (min_chars).
    [InlineData(Framed, "x", "//QQ=", "//QQ=")]
    [InlineData(Free, "x", "//AA==", "//AA==")]
    public void PairRuleGroup1_UserInformationShapesAndMagicBytesAsTheReferenceReadsThem(string site, string path, string input, string expected) => Check(site, path, input, expected);

    // A run of ':' after a scheme is read in linear time (no user information, the text is kept), and names after a '?' are each
    // read once per URL: a 1.6M-character chain of '?' names equals the reference output.
    [Fact]
    public void PairRuleGroup9_ColonRunsAndQuestionNameChainsStayLinear()
    {
        string colons = "http://" + new string(':', 400_000);
        var watch = Stopwatch.StartNew();
        Assert.Equal(colons, WirePrivacy.ExportScrubString(colons, [], "x", null, true));
        Assert.Equal("see " + colons, WirePrivacy.ExportScrubString("see " + colons, [], "x", null, false));
        string chain = Repeat("http://a/?x=", "????????a=", 1_600_012);
        string actual = WirePrivacy.ExportScrubString(chain, [], "x", null, true);
        watch.Stop();
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(10), $"took {watch.Elapsed.TotalSeconds:F1}s");
        Assert.Equal("c2eb75fbbf9d5277", Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(actual))).ToLowerInvariant().Substring(0, 16));
    }

    [Theory]
    [InlineData(Framed, "out.text", "x password   =TAILV rest", "x password   =<redacted>")]
    [InlineData(Free, "out.text", "x password : TAILV rest", "x password : <redacted>")]
    [InlineData(Framed, "out.text", "x token \t= TAILV rest here", "x token \t= <redacted>")]
    [InlineData(Free, "out.text", "x secret        : TAILV rest", "x secret        : <redacted>")]
    [InlineData(Framed, "out.text", "x password        =TAILV rest", "x password        =<redacted>")]
    public void PairRuleGroup10_GapsBetweenNameAndSeparator(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "http.url", "https://h.invalid/a/password%3DTAILV/b", "https://h.invalid/a/password%3D<redacted>/b")]
    [InlineData(Free, "http.url", "see https://h.invalid/a/token%3dTAILV/b ok", "see https://h.invalid/a/token%3d<redacted>")]
    [InlineData(Framed, "http.url", "https://h.invalid/a/x;password%3DTAILV;y=1/b", "https://h.invalid/a/x;password%3D<redacted>;y=1/b")]
    [InlineData(Framed, "http.url", "https://h.invalid/a/secret%3DTAILV", "https://h.invalid/a/secret%3D<redacted>")]
    public void PairRuleGroup11_PathSegmentEncodedEquals(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "x user%5Bpassword%5D=TAILV&n=1", "x user%5Bpassword%5D=<redacted>")]
    [InlineData(Free, "out.text", "x user[password]=TAILV tail", "x user[password]=<redacted>")]
    [InlineData(Free, "out.text", "x user%5Bsecret%5D=TAILV&n=1 tail", "x user%5Bsecret%5D=<redacted>")]
    [InlineData(Free, "out.text", "x user%5btoken%5d=TAILV tail", "x user%5btoken%5d=<redacted>")]
    [InlineData(Framed, "out.text", "x account%5Bcred%5D%5Bsecret%5D=TAILV tail", "x account%5Bcred%5D%5Bsecret%5D=<redacted>")]
    public void PairRuleGroup12_NameReadBackOfFormEncodedBracketNames(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "run --password\nTAILV more", "run --password\n<redacted> more")]
    [InlineData(Free, "out.text", "run --password    TAILV x", "run --password    <redacted> x")]
    [InlineData(Framed, "out.text", "run -password TAILV more", "run -password <redacted> more")]
    [InlineData(Free, "out.text", "run -secret\t TAILV words\nnext line", "run -secret\t <redacted> words\nnext line")]
    [InlineData(Framed, "out.text", "run --secret \t TAILV rest", "run --secret \t <redacted> rest")]
    [InlineData(Free, "out.text", "run -token TAILV more words", "run -token <redacted> more words")]
    public void PairRuleGroup13_DashNameGapsLineBreaksAndSingleDashFlags(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "x \"password\"=TAILV tail", "x \"password\"=<redacted>")]
    [InlineData(Free, "out.text", "x \"password\"%3DTAILV rest", "x \"password\"%3D<redacted>")]
    [InlineData(Framed, "out.text", "x 'token'=TAILV x", "x 'token'=<redacted>")]
    [InlineData(Free, "out.text", "x \"secret\" = TAILV rest", "x \"secret\" = <redacted>")]
    [InlineData(Framed, "out.text", "x \\\"password\\\"=TAILV tail", "x \\\"password\\\"=<redacted>")]
    public void PairRuleGroup14_QuotedNamesWithEqualsOrEncodedEquals(string site, string path, string input, string expected) => Check(site, path, input, expected);

    [Theory]
    [InlineData(Framed, "out.text", "x data:text/plain;base64,QUJD\npassword=TAILV rest", "x <omitted: 4 base64 chars>\npassword=<redacted>")]
    [InlineData(Free, "out.text", "data:text/plain;base64,QUJD\nQUJD\npassword: TAILV x", "<omitted: 9 base64 chars>\npassword: <redacted>")]
    [InlineData(Framed, "out.text", "x data:text/plain,abc\ntoken%3DTAILV y", "x <omitted: data URI>\ntoken%3D<redacted>")]
    [InlineData(Free, "out.text", "x data:text/plain;base64,QUJD\nsecret = TAILV end", "x <omitted: 4 base64 chars>\nsecret = <redacted>")]
    [InlineData(Framed, "out.text", "x data:text/plain;base64,QUJD\n--password TAILV end", "x <omitted: 4 base64 chars>\n--password <redacted> end")]
    public void PairRuleGroup15_DataUriContinuationLines(string site, string path, string input, string expected) => Check(site, path, input, expected);

    // a JSON-escaped '=' or ':' in prose (a backslash run, at any depth, then u003d, u003D, u003a or u003A) is a pair
    // separator, so ONE export pass hides the value. These are the shared rows pair-rule-escaped-sep-* of the reference
    // (generate_privacy_fixtures.py, prose_pair: a -prose row at free_text_urls and a -json row {"message": ...} at response_body,
    // path ""). The texts are built from a backslash constant and plain text; no escape sequence for u003d is typed anywhere.
    private const string Bs = "\\";
    private const string EscQ = Bs + "\"";
    private const string Eq = Bs + "u003d";
    private const string EqUpper = Bs + "u003D";
    private const string Co = Bs + "u003a";
    private const string CoUpper = Bs + "u003A";
    private const string R = "<redacted>";

    public static IEnumerable<object[]> EscapedSepRows() => new[]
    {
        new object[] { "quoted-equals", "cfg " + EscQ + "password" + Eq + "\" TAILV", "cfg " + EscQ + "password" + Eq + R },
        new object[] { "quoted-equals-upper", "cfg " + EscQ + "password" + EqUpper + "\" TAILV", "cfg " + EscQ + "password" + EqUpper + R },
        new object[] { "quoted-colon", "log " + EscQ + "note token" + Co + "\" TAILV", "log " + EscQ + "note token" + Co + R },
        new object[] { "quoted-colon-upper", "log " + EscQ + "note token" + CoUpper + "\" TAILV", "log " + EscQ + "note token" + CoUpper + R },
        new object[] { "bare-equals", "log password" + Eq + "TAILV then more", "log password" + Eq + R },
        new object[] { "bare-colon", "log api_key" + Co + " TAILV then more", "log api_key" + Co + " " + R },
        new object[] { "double-backslash", "log password" + Bs + Eq + "TAILV then more", "log password" + Bs + Eq + R },
        new object[] { "value-end", "log token" + Eq + "TAILV, model=keep", "log token" + Eq + R + ", model=keep" },
        new object[] { "list-header", "log cookie" + Co + " a=1; b=TAILX\nthen more", "log cookie" + Co + " " + R + "\nthen more" },
        new object[] { "quoted-name", "log " + EscQ + "password" + EscQ + Eq + "TAILV then more", "log " + EscQ + "password" + EscQ + Eq + R },
        new object[] { "json-in-json", "{\"m\":\"cfg " + Bs + Bs + Bs + "\"password" + Bs + Bs + "u003d" + Bs + "\" TAILV\"}",
            "{\"m\":\"cfg " + Bs + Bs + Bs + "\"password" + Bs + Bs + "u003d" + R + "\"}" },
        new object[] { "fragment", "x " + EscQ + "pre " + EscQ + " token" + Bs + Eq + EscQ + "TAILV end", "x " + EscQ + "pre " + EscQ + " token" + Bs + Eq + R },
        new object[] { "control-name", "log model" + Eq + "keep then more", "log model" + Eq + "keep then more" },
        new object[] { "control-other-escape", "log password" + Bs + "u003bTAILV then more", "log password" + Bs + "u003bTAILV then more" },
        new object[] { "control-quoted-model", "cfg " + EscQ + "model" + Eq + "\" keep", "cfg " + EscQ + "model" + Eq + "\" keep" },
    };

    private static JsonNode? ScrubMessage(string text)
    {
        string clean = (string)WirePrivacy.ExportScrub(new JsonObject { ["message"] = text }, [], "", null, true);
        return clean.StartsWith('<') ? JsonValue.Create(clean) : JsonNode.Parse(clean);
    }

    // The -prose row (free_text_urls: unframed) and the -json row (response_body: framed): one pass gives the reference's text, a
    // second pass changes nothing, and no TAIL marker of a credential row is left.
    [Theory]
    [MemberData(nameof(EscapedSepRows))]
    public void PairRuleEscapedSep_EscapedJsonSeparatorHidesTheValueInOnePass(string label, string text, string clean)
    {
        string prose = WirePrivacy.ExportScrubString(text, [], "", null, false);
        Assert.Equal(clean, prose);
        Assert.Equal(prose, WirePrivacy.ExportScrubString(prose, [], "", null, false));

        JsonNode? json = ScrubMessage(text);
        JsonNode want = new JsonObject { ["message"] = clean };
        Assert.True(JsonNode.DeepEquals(want, json), label + ": expected " + want.ToJsonString() + " actual " + json?.ToJsonString());
        Assert.True(JsonNode.DeepEquals(json, ScrubMessage(clean)), label + ": non-idempotent " + json?.ToJsonString());

        if (label.StartsWith("control-", StringComparison.Ordinal)) Assert.Equal(text, clean);
        else
        {
            Assert.DoesNotContain("TAIL", prose, StringComparison.Ordinal);
            Assert.DoesNotContain("TAIL", json!.ToJsonString(), StringComparison.Ordinal);
        }
    }

    // the escaped-separator sweep with overlapping known secrets: an earlier secret leaves part of a later one visible to the raw pass,
    // and the overlap union then writes the run of both occurrences as one placeholder (PrivacyCatalog.Text). The sweep runs once on
    // the final string, after the union.
    // Row 1: the run "AAAABBBBCCCCSECRET" is apart from the pair (reference: R + " log password" + Eq + R): the value is hidden in one
    // pass, and a second pass changes nothing.
    [Fact]
    public void PairRuleEscapedSep_OverlappingSecretsApartFromThePairStillRunTheSweep()
    {
        string text = "AAAABBBBCCCCSECRET log password" + Eq + "TAILV then more";
        string[] secrets = ["BBBBCCCCSECRET", "AAAABBBBCCCC"];
        foreach (var (path, framed) in new[] { ("", false), ("input.value", true) })
        {
            string actual = WirePrivacy.ExportScrubString(text, secrets, path, null, framed);
            Assert.Equal(R + " log password" + Eq + R, actual);
            Assert.DoesNotContain("TAIL", actual, StringComparison.Ordinal);
            Assert.Equal(actual, WirePrivacy.ExportScrubString(actual, secrets, path, null, framed));
        }
    }

    // Row 2: the run "D1XDZ11Bau" holds the start of the name "auth". The overlap union writes it as one placeholder before the
    // sweep reads the final string, so the sweep reads the name "th" (no credential name) and the export equals the export without
    // the sweep (BASE: R + "th" + Eq + "TAILV6", which is also the reference's export: its union runs in text(), before the sweep
    // in export_text). The export hides at least what BASE hides (BASE's text, or that text with the value after the separator
    // hidden), never shows a character of either secret, and a second pass changes nothing.
    [Fact]
    public void PairRuleEscapedSep_OverlappingSecretsInTheNameHideAtLeastTheBase()
    {
        string text = "D1XDZ11Bauth" + Eq + "TAILV6";
        string[] secrets = ["XDZ11Bau", "D1XDZ11B"];
        string baseText = R + "th" + Eq + "TAILV6";
        foreach (var (path, framed) in new[] { ("", false), ("input.value", true) })
        {
            string actual = WirePrivacy.ExportScrubString(text, secrets, path, null, framed);
            Assert.Contains(actual, new[] { baseText, R + "th" + Eq + R });
            Assert.DoesNotContain("D1X", actual, StringComparison.Ordinal);
            Assert.DoesNotContain("au", actual, StringComparison.Ordinal);
            Assert.Equal(actual, WirePrivacy.ExportScrubString(actual, secrets, path, null, framed));
        }
    }

    // The escaped-separator sweep runs once on each final exported string, after every other step (PrivacyCatalog.Sweep).

    // The sweep changes only leaf b, and that change must not make the value shapes read a re-dumped text. The
    // AKIA shape matches on the raw text, where the backslash after EXAMPLE gives the word boundary; the sweep then hides b's value.
    [Fact]
    public void PairRuleEscapedSep_AnAwsKeyNextToABackslashInAJsonStringStaysHidden()
    {
        string value = "{\"a\": \"AKIAIOSFODNN7EXAMPLE" + Bs + "u00e9\", \"b\": \"log password" + Bs + Eq + "TAILV\"}";
        string actual = WirePrivacy.ExportScrubString(value, [], "note", null, true);
        Assert.DoesNotContain("AKIAIOSFODNN7EXAMPLE", actual, StringComparison.Ordinal);
        Assert.DoesNotContain("TAILV", actual, StringComparison.Ordinal);
        Assert.Equal("{\"a\": \"" + R + Bs + "u00e9\", \"b\": \"log password" + Bs + Eq + R + "\"}", actual);
        var parsed = Assert.IsType<JsonObject>(JsonNode.Parse(actual));
        Assert.Equal(new[] { "a", "b" }, parsed.Select(p => p.Key).ToArray());
        Assert.Equal(actual, WirePrivacy.ExportScrubString(actual, [], "note", null, true));
    }

    // A registered secret that runs across two members is matched on the raw text; the sweep then writes in b only.
    [Fact]
    public void PairRuleEscapedSep_ARegisteredSecretAcrossMembersStaysHidden()
    {
        string[] secrets = ["SEC12345\", \"y\": \"RET67890"];
        string value = "{\"b\": \"log password" + Bs + Eq + "X\", \"x\": \"SEC12345\", \"y\": \"RET67890\"}";
        string actual = WirePrivacy.ExportScrubString(value, secrets, "note", null, true);
        Assert.DoesNotContain("SEC12345", actual, StringComparison.Ordinal);
        Assert.DoesNotContain("RET67890", actual, StringComparison.Ordinal);
        Assert.Equal("{\"b\": \"log password" + Bs + Eq + R + "\", \"x\": \"" + R + "\"}", actual);
        Assert.IsType<JsonObject>(JsonNode.Parse(actual));
        Assert.Equal(actual, WirePrivacy.ExportScrubString(actual, secrets, "note", null, true));
    }

    // a value that starts with or runs into a placeholder is replaced, the placeholder with it; a value never
    // touches an omission marker (one at the value start writes nothing; one after it ends the value).
    [Fact]
    public void PairRuleEscapedSep_APlaceholderInTheValueIsNoStopAndAMarkerIsNeverWritten()
    {
        Assert.Equal("log password" + Eq + R, PrivacyCatalog.Sweep("log password" + Eq + R + " tail"));
        Assert.Equal("password" + Eq + " " + R + "<omitted: 12 base64 chars> tail",
            PrivacyCatalog.Sweep("password" + Eq + " abc <omitted: 12 base64 chars> tail"));
        string marker = "password" + Eq + "<omitted: media> tail";
        Assert.Equal(marker, PrivacyCatalog.Sweep(marker));
        // Reached through an export: the sk- value shape writes the placeholder first, and the tail after it is still hidden.
        string actual = WirePrivacy.ExportScrubString("log password" + Eq + " sk-" + new string('a', 24) + " SECRETTAIL more", [], "", null, false);
        Assert.DoesNotContain("SECRETTAIL", actual, StringComparison.Ordinal);
        Assert.Equal("log password" + Eq + " " + R, actual);
        Assert.Equal(actual, WirePrivacy.ExportScrubString(actual, [], "", null, false));
    }

    // Document mode: a value stops at the close of its JSON string, a separator in an object key writes nothing, and the result is
    // still valid JSON with the same keys.
    [Fact]
    public void PairRuleEscapedSep_ADocumentKeepsItsKeysAndStaysValidJson()
    {
        string document = "{\"m\":\"password" + Bs + Eq + "K\",\"password" + Bs + Eq + "Z\":1}";
        string swept = PrivacyCatalog.Sweep(document, true);
        Assert.Equal("{\"m\":\"password" + Bs + Eq + R + "\",\"password" + Bs + Eq + "Z\":1}", swept);
        Assert.True(Assert.IsType<JsonObject>(JsonNode.Parse(swept)).ContainsKey("password" + Eq + "Z"));
        Assert.Equal(swept, PrivacyCatalog.Sweep(swept, true));

        string actual = WirePrivacy.ExportScrubString("{\"a\":\"x\",\"password" + Bs + Eq + "K\":1}", [], "", null, true);
        Assert.True(Assert.IsType<JsonObject>(JsonNode.Parse(actual)).ContainsKey("password" + Eq + "K"), actual);
        Assert.Equal(actual, WirePrivacy.ExportScrubString(actual, [], "", null, true));
    }

    [Fact]
    public void EscapedValueReaderHonorsItsLimitAndSkipsMarkerStarts()
    {
        string unit="token"+Eq+"<omitted ";
        string text=string.Concat(Enumerable.Repeat(unit,10000));
        Assert.Equal(1,PrivacyCatalog.PairValueEnd(text,0,1));
        void NoRead(int _) => throw new InvalidOperationException("marker-start read");
        Assert.Equal(text,PrivacyCatalog.Sweep(text,false,NoRead));
        string markerDoc=WireCore.J(new[] { text });
        Assert.Equal(markerDoc,PrivacyCatalog.Sweep(markerDoc,true,NoRead));
        int reads=0;
        void One(int size) { Assert.Equal(1,size); reads++; }
        string cut=text.Replace("<omitted","X<omitted");
        Assert.Equal(text.Replace("<omitted",R+"<omitted"),PrivacyCatalog.Sweep(cut,false,One));
        string doc=WireCore.J(Enumerable.Repeat("token"+Eq+"X",10000).ToArray());
        Assert.Equal(doc.Replace("X",R),PrivacyCatalog.Sweep(doc,true,One));
        Assert.Equal(20000,reads);
    }

    // The sweep's work as its work seam counts it (main-loop steps, backslash runs read, new scans for a document string's close,
    // new searches for an omission marker, and the length of each value read) grows linearly: on n and 4n escaped-separator regions
    // the count at 4n is at most four times the count at n plus a small constant. Each shape leans on one memo or skip: the long key
    // on the reused close scan, the distant and absent markers on the forward marker search, the backslash run on the whole-run skip.
    // The seam does not count the helpers' reads (the name read before a separator, and the scans inside a value read such as
    // PairValueEnd, NextPair and ConsumedEnd), so this test does not show that those stay linear.
    [Fact]
    public void PairRuleEscapedSep_SweepWorkGrowsLinearly()
    {
        var shapes = new (string Label, Func<int, string> Build, bool Document)[]
        {
            ("prose-marker-start", n => string.Concat(Enumerable.Repeat("token" + Eq + "<omitted ", n)), false),
            ("prose-cut", n => string.Concat(Enumerable.Repeat("token" + Eq + "X<omitted ", n)), false),
            ("prose-short-values", n => string.Concat(Enumerable.Repeat("token" + Eq + "X, a=1 ", n)), false),
            ("document-values", n => "[" + string.Join(",", Enumerable.Repeat("\"token" + Eq + "X\"", n)) + "]", true),
            ("document-distant-marker", n => "[" + string.Join(",", Enumerable.Repeat("\"token" + Eq + "X\"", n)) + ",\"<omitted: media>\"]", true),
            ("document-long-key", n => "{\"" + string.Concat(Enumerable.Repeat("token" + Eq + "X ", n)) + "\":1}", true),
            ("backslash-run", n => new string('\\', 8 * n) + "token" + Eq + "X", false),
        };
        const int regions = 500;
        foreach (var (label, build, document) in shapes)
        {
            long Count(string text)
            {
                long steps = 0;
                string swept = PrivacyCatalog.Sweep(text, document, null, size => steps += size);
                Assert.Equal(PrivacyCatalog.Sweep(text, document), swept);
                return steps;
            }
            long one = Count(build(regions)), four = Count(build(4 * regions));
            Assert.True(one >= regions, label + ": count " + one + " below the region count");
            Assert.True(four <= 4 * one + 64, label + ": count " + four + " at 4n, " + one + " at n");
            Assert.True(four >= 2 * one, label + ": count " + four + " at 4n does not grow with " + one + " at n");
        }
    }

    [Fact]
    public void FinalTagKeyCollisionWithholdsBothValues()
    {
        string prefix=new string('z',140)+Eq;
        var tags=new Dictionary<string,object?> { [prefix+"first"]=1L,[prefix+"second"]=2L };
        var pair=Assert.Single(WirePrivacy.EmitTags(tags));
        Assert.Equal(prefix+R,pair.Key);
        Assert.Equal(R,pair.Value);
    }

    // Full scrubs and shapes:false pre-passes both leave the SDK its original length; only export sweeps.
    [Fact]
    public void PairRuleEscapedSep_OnlyTheFullPassSweeps()
    {
        string text = "log password" + Eq + "TAILV then more";
        Assert.Equal(text, WirePrivacy.ScrubString(text, [], "", null, false, shapes: false));
        Assert.Equal(text, WirePrivacy.ScrubString(text, [], "", null, false));
        Assert.Equal("log password" + Eq + R, WirePrivacy.ExportScrubString(text, [], "", null, false));
    }
}
