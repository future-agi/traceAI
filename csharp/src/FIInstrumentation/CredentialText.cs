using System.Text;
using System.Text.RegularExpressions;

namespace FIInstrumentation;

/// <summary>
/// Replaces credentials in free text, such as the message of a provider error: the values of the
/// usual provider key variables of this process, and every word that has the form of a credential.
/// The forms are those the Python SDK replaces. A match takes the whole word, however long it is, and
/// the time grows with the length of the text only.
/// </summary>
internal static class CredentialText
{
    internal const string Replacement = "<redacted>";

    // Shorter values are test values or could be ordinary words.
    private const int MinKeyLength = 16;

    // The variables the Python SDK reads, and the other usual names of the Azure and Cohere keys.
    internal static readonly string[] KeyVariables =
    [
        "FI_API_KEY", "FI_SECRET_KEY",
        "AA_TOKEN", "AI_GATEWAY_API_KEY", "ALEPH_ALPHA_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
        "AZURE_API_KEY", "AZURE_OPENAI_AD_TOKEN", "AZURE_OPENAI_API_KEY",
        "CEREBRAS_API_KEY", "COHERE_API_KEY", "CO_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY",
        "FIREWORKS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY",
        "HF_TOKEN", "HUGGINGFACEHUB_API_TOKEN", "HUGGING_FACE_HUB_TOKEN",
        "LITELLM_API_KEY", "LITELLM_MASTER_KEY", "MINIMAX_API_KEY", "MISTRAL_API_KEY", "OLLAMA_API_KEY",
        "OPENAI_API_KEY", "OPENROUTER_API_KEY", "PERPLEXITY_API_KEY", "PORTKEY_API_KEY",
        "REPLICATE_API_TOKEN", "TOGETHER_API_KEY", "VLLM_API_KEY", "VOYAGE_API_KEY",
        "WATSONX_API_KEY", "WATSONX_APIKEY", "WRITER_API_KEY", "XAI_API_KEY",
        "AZURE_OPENAI_KEY", "AZURE_SEARCH_API_KEY", "AZURE_SEARCH_KEY", "AZURE_SEARCH_ADMIN_KEY", "AZURE_SEARCH_QUERY_KEY",
    ];

    // Read once, kept in memory only: never logged, never exported.
    private static readonly Lazy<string[]> ConfiguredKeys =
        new(() => KeysOf(Environment.GetEnvironmentVariable));

    private const string Start = @"(?:(?<![A-Za-z0-9_])|(?<=\\[ntr]))";

    private static readonly Regex PrivateKey = new(
        @"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\s\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----",
        RegexOptions.CultureInvariant);

    private static readonly Regex Key = new(Start + "(?:"
        + "(?>(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,})"
        + "|(?>sk-or-v[0-9]{1,3}-[A-Za-z0-9_-]{16,})"
        + "|sk-[A-Za-z0-9_-]{2,16}-(?>[A-Za-z0-9_-]{20,})"
        + "|(?>sk-[A-Za-z0-9]{20,})"
        + "|(?>gh[pousr]_[A-Za-z0-9]{36,})"
        + "|(?>github_pat_[A-Za-z0-9_]{20,})"
        + "|(?>xox[abprs]-[A-Za-z0-9-]{10,})"
        + "|(?>(?:gsk_|xai-|hf_|r8_|csk-|fw_|pplx-)[A-Za-z0-9]{20,})"
        + "|(?>tgp_v1_[A-Za-z0-9_-]{20,})"
        + "|(?>pa-[A-Za-z0-9_-]{40,})"
        + "|(?>AIza[0-9A-Za-z_-]{35,})"
        + "|(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9_])"
        + ")", RegexOptions.CultureInvariant);

    private static readonly Regex Bearer = new(
        Start + @"([Bb][Ee][Aa][Rr][Ee][Rr](?>[ \t]+))(?>[A-Za-z0-9._~+/=-]{16,})",
        RegexOptions.CultureInvariant);

    private const string TokenStart = "eyJ";
    private const int TokenPart = 10;

    /// <summary>The text with every credential replaced; the same instance when there is none.</summary>
    internal static string? Replace(string? text) => Replace(text, ConfiguredKeys.Value);

    internal static string? Replace(string? text, string[] configuredKeys)
    {
        if (string.IsNullOrEmpty(text)) return text;

        foreach (var key in configuredKeys)
            text = text.Replace(key, Replacement, StringComparison.Ordinal);
        text = PrivateKey.Replace(text, Replacement);
        text = ReplaceTokens(text);
        text = Key.Replace(text, Replacement);
        return Bearer.Replace(text, "$1" + Replacement);
    }

    /// <summary>The configured keys, longest first, so a key that contains another one is replaced whole.</summary>
    internal static string[] KeysOf(Func<string, string?> environment)
    {
        try
        {
            return KeyVariables
                .Select(name => environment(name)?.Trim() ?? string.Empty)
                .Where(value => value.Length >= MinKeyLength)
                .Distinct(StringComparer.Ordinal)
                .OrderByDescending(value => value.Length)
                .ToArray();
        }
        catch (System.Security.SecurityException)
        {
            return [];
        }
    }

    // JSON web tokens: three parts of token characters with a dot between them. Every other start inside a
    // first part would end at the same place, so none of them is read again.
    private static string ReplaceTokens(string text)
    {
        StringBuilder? result = null;
        var copied = 0;
        var at = text.IndexOf(TokenStart, StringComparison.Ordinal);
        while (at >= 0)
        {
            if (!StartsWord(text, at))
            {
                at = text.IndexOf(TokenStart, at + TokenStart.Length, StringComparison.Ordinal);
                continue;
            }
            var first = PartEnd(text, at);
            var second = first < text.Length && text[first] == '.' ? PartEnd(text, first + 1) : first;
            var third = second > first && second < text.Length && text[second] == '.' ? PartEnd(text, second + 1) : second;
            var token = first - at >= TokenStart.Length + TokenPart
                && second - first > TokenPart && third - second > TokenPart;
            if (token)
            {
                result ??= new StringBuilder(text.Length);
                result.Append(text, copied, at - copied).Append(Replacement);
                copied = third;
            }
            at = text.IndexOf(TokenStart, token ? third : first, StringComparison.Ordinal);
        }
        return result == null ? text : result.Append(text, copied, text.Length - copied).ToString();
    }

    private static bool StartsWord(string text, int at)
    {
        if (at == 0 || !IsWord(text[at - 1])) return true;
        return at > 1 && text[at - 2] == '\\' && text[at - 1] is ('n' or 't' or 'r');
    }

    private static int PartEnd(string text, int from)
    {
        while (from < text.Length && (IsWord(text[from]) || text[from] == '-')) from++;
        return from;
    }

    private static bool IsWord(char c) => char.IsAsciiLetterOrDigit(c) || c == '_';
}
