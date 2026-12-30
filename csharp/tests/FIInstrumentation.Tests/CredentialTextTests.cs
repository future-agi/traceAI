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
            CredentialText.Replace($"Incorrect API key provided: {prefix}{Tail}. Check it.", []));
        Assert.Equal("{\"key\":\"<redacted>\"}", CredentialText.Replace($"{{\"key\":\"{prefix}{Tail}\"}}", []));
        Assert.Equal("line\\n<redacted>", CredentialText.Replace($"line\\n{prefix}{Tail}", []));
    }

    [Fact]
    public void ReplacesCloudKeysTokensAndPrivateKeys()
    {
        Assert.Equal("key <redacted> bad", CredentialText.Replace("key AIza" + new string('A', 40) + " bad", []));
        Assert.Equal("id <redacted>", CredentialText.Replace("id AKIA" + new string('A', 16), []));
        Assert.Equal("Authorization: Bearer <redacted>", CredentialText.Replace("Authorization: Bearer " + Tail, []));
        var token = "eyJ" + new string('a', 2_000) + "." + new string('b', 9_000) + "." + new string('c', 1_000);
        Assert.Equal("token <redacted> expired", CredentialText.Replace($"token {token} expired", []));
        Assert.Equal("Bearer <redacted> expired", CredentialText.Replace($"Bearer {token} expired", []));
        Assert.Equal("<redacted>",
            CredentialText.Replace($"-----BEGIN PRIVATE KEY-----\n{Tail}\n-----END PRIVATE KEY-----", []));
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
    public void KeepsOrdinaryText(string? text) => Assert.Same(text, CredentialText.Replace(text, []));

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
    [InlineData("sk-")]
    [InlineData("eyJ")]
    [InlineData("eyJ-")]
    [InlineData("eyJaaaaaaaaaaaa.")]
    [InlineData("Bearer ")]
    [InlineData("-----BEGIN PRIVATE KEY-----")]
    public async Task ReadsLongTextInBoundedTime(string part)
    {
        var text = string.Concat(Enumerable.Repeat(part, 200_000 / part.Length));
        await Task.Run(() => CredentialText.Replace(text, [])).WaitAsync(TimeSpan.FromSeconds(5));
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
