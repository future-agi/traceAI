using System.Diagnostics;

namespace FIInstrumentation.Tests;

public class CredentialTextTests
{
    private const string Tail = "Synthetic0123456789Synthetic0123456789";
    private const string PlainKey = "0123456789abcdef0123456789abcdef";

    [Theory]
    [InlineData("sk-")]
    [InlineData("sk-proj-")]
    [InlineData("sk-ant-api03-")]
    [InlineData("sk-or-v1-")]
    [InlineData("sk_live_")]
    [InlineData("ghp_")]
    [InlineData("github_pat_")]
    [InlineData("xoxb-")]
    [InlineData("gsk_")]
    [InlineData("xai-")]
    [InlineData("hf_")]
    [InlineData("r8_")]
    [InlineData("csk-")]
    [InlineData("fw_")]
    [InlineData("pplx-")]
    [InlineData("tgp_v1_")]
    [InlineData("pa-Synthetic")]
    public void ReplacesKeyForms(string prefix)
    {
        Assert.Equal("Incorrect API key provided: <redacted>. Check it.",
            CredentialText.Replace($"Incorrect API key provided: {prefix}{Tail}. Check it.", null));
        Assert.Equal("{\"key\":\"<redacted>\"}", CredentialText.Replace($"{{\"key\":\"{prefix}{Tail}\"}}", null));
        Assert.Equal("line\\n<redacted>", CredentialText.Replace($"line\\n{prefix}{Tail}", null));
    }

    [Fact]
    public void ReplacesCloudKeysTokensAndPrivateKeys()
    {
        Assert.Equal("key <redacted> bad", CredentialText.Replace("key AIza" + new string('A', 40) + " bad", null));
        Assert.Equal("id <redacted>", CredentialText.Replace("id AKIA" + new string('A', 16), null));
        Assert.Equal("Authorization: Bearer <redacted>", CredentialText.Replace("Authorization: Bearer " + Tail, null));
        var token = "eyJ" + new string('a', 2_000) + "." + new string('b', 9_000) + "." + new string('c', 1_000);
        Assert.Equal("token <redacted> expired", CredentialText.Replace($"token {token} expired", null));
        Assert.Equal("Bearer <redacted> expired", CredentialText.Replace($"Bearer {token} expired", null));
        Assert.Equal("<redacted>",
            CredentialText.Replace($"-----BEGIN PRIVATE KEY-----\n{Tail}\n-----END PRIVATE KEY-----", null));
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("model gpt-4o-mini not found")]
    [InlineData("task-force-assembled-for-the-meeting")]
    [InlineData("ask-me-anything-please-now")]
    [InlineData("Rate limit reached for req_0123456789abcdef")]
    [InlineData("bearer of bad news")]
    [InlineData("sk-****abcd")]
    [InlineData("No module named sk-learn-contrib-extensions")]
    [InlineData("see eyJ.a.b")]
    public void KeepsOrdinaryText(string? text) => Assert.Same(text, CredentialText.Replace(text, null));

    [Theory]
    [InlineData("AZURE_OPENAI_API_KEY")]
    [InlineData("AZURE_SEARCH_API_KEY")]
    [InlineData("CO_API_KEY")]
    [InlineData("COHERE_API_KEY")]
    [InlineData("OPENAI_API_KEY")]
    public void ReplacesTheValueOfAKeyVariable(string variable)
    {
        var keys = CredentialText.KeysOf(name => name == variable ? $" {PlainKey}\n" : null);
        Assert.Equal("key <redacted> rejected", CredentialText.Replace($"key {PlainKey} rejected", keys));
    }

    [Fact]
    public void KeepsShortValuesAndReplacesTheLongerKeyWhole()
    {
        var keys = CredentialText.KeysOf(name => name switch
        {
            "OPENAI_API_KEY" => "not-needed",
            "COHERE_API_KEY" => PlainKey,
            "GROQ_API_KEY" => PlainKey + "tail",
            _ => null,
        });
        Assert.Equal("<redacted> <redacted> is not-needed",
            CredentialText.Replace($"{PlainKey}tail {PlainKey} is not-needed", keys));
    }

    [Theory]
    [InlineData("0000000000000000", "{\"order_id\": \"0000000000000000007\", \"trace\": \"00000000000000000000000000000007\"}")]
    [InlineData("0000000000000000", "order 0000000000000000")]
    [InlineData("AAAAAAAAAAAAAAAA", "iVBORw0KGgoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAB")]
    [InlineData("1234567890123456", "card 1234567890123456")]
    [InlineData("abc1abc1abc1abc1abc1", "abc1abc1abc1abc1abc1")]
    [InlineData("your-api-key-here", "MISTRAL_API_KEY=\"your-api-key-here\"")]
    [InlineData("sk-no-key-required", "start the server with sk-no-key-required")]
    [InlineData("acme-internal-llm-gateway", "acme-internal-llm-gateway.example.com is up")]
    [InlineData("http://localhost:11434", "GET http://localhost:11434/api/tags")]
    [InlineData("/run/secrets/openai_api_key_2", "cannot read /run/secrets/openai_api_key_2")]
    [InlineData("~/keys/openai-2026.txt", "cannot read ~/keys/openai-2026.txt")]
    [InlineData("../keys/openai-2026.txt", "cannot read ../keys/openai-2026.txt")]
    [InlineData("C:\\keys\\openai2026.txt", "cannot read C:\\keys\\openai2026.txt")]
    [InlineData("set me 1 before use please", "set me 1 before use please")]
    public void AValueThatIsNoKeyIsNotReplaced(string value, string text)
    {
        var keys = CredentialText.KeysOf(name => name == "OPENAI_API_KEY" ? value : null);
        Assert.Equal(text, CredentialText.Replace(text, keys));
    }

    [Theory]
    [InlineData("({0})")]
    [InlineData("\"{0}\"")]
    [InlineData("key={0}&x=1")]
    [InlineData("\\n{0}\\n")]
    [InlineData("%20{0}%20")]
    [InlineData("\\u201c{0}\\u201d")]
    [InlineData("\\x1b{0}.")]
    [InlineData("_{0}_")]
    [InlineData("\u4e2d{0}\u4e2d")]
    [InlineData("Bearer {0}")]
    [InlineData("{0}")]
    public void AKeyIsReplacedWhereItStandsOnItsOwn(string around)
    {
        const string aws = "/Zq7mPlain+Key/WithoutAShape91xAbCdEfGh3";
        var keys = CredentialText.KeysOf(name => name switch
        {
            "OPENAI_API_KEY" => PlainKey,
            "AWS_SECRET_ACCESS_KEY" => aws,
            _ => null,
        });
        var expected = string.Format(around, "<redacted>");
        Assert.Equal(expected, CredentialText.Replace(string.Format(around, PlainKey), keys));
        Assert.Equal(expected, CredentialText.Replace(string.Format(around, aws), keys));
    }

    [Theory]
    [InlineData("a" + PlainKey)]
    [InlineData(PlainKey + "7")]
    public void ALongerWordThatContainsAKeyIsNotReplaced(string word)
    {
        var keys = CredentialText.KeysOf(name => name == "OPENAI_API_KEY" ? PlainKey : null);
        Assert.Equal(word, CredentialText.Replace(word, keys));
    }

    [Theory]
    [InlineData("sk-")]
    [InlineData("eyJ")]
    [InlineData("eyJ-")]
    [InlineData("eyJaaaaaaaaaaaa.")]
    [InlineData("Bearer ")]
    [InlineData("-----BEGIN PRIVATE KEY-----")]
    public async Task ReadsLongTextInBoundedTime(string part)
    {
        var text = string.Concat(Enumerable.Repeat(part, 200_000 / part.Length));
        await Task.Run(() => CredentialText.Replace(text, null)).WaitAsync(TimeSpan.FromSeconds(5));
    }

    [Fact]
    public void ErrorDetailsHoldNoKeyAndTheExceptionIsUnchanged()
    {
        using var source = new ActivitySource("credential-text", "1");
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s.Name == "credential-text",
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        var error = new InvalidOperationException($"401: sk-{Tail}");
        using var span = new FISpan(source.StartActivity("chat")!, TraceConfig.Builder().Build());
        span.SetError(error);

        Assert.Equal("401: <redacted>", span.Activity.StatusDescription);
        Assert.Equal("401: <redacted>", span.Activity.GetTagItem(SemanticConventions.ErrorMessage));
        var tags = Assert.Single(span.Activity.Events).Tags.ToDictionary(tag => tag.Key, tag => tag.Value);
        Assert.Equal("401: <redacted>", tags["exception.message"]);
        Assert.Equal("System.InvalidOperationException", tags["exception.type"]);
        Assert.Equal($"401: sk-{Tail}", error.Message);
    }
}
