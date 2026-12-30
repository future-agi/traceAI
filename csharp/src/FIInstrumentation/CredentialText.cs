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

    // A local model server takes any value, so the key variables also hold words, zeros, URLs and file names.
    // Only a value that looks like a key is replaced.
    private const int MinKeyLength = 16;
    private const int MinDifferentCharacters = 8;
    private static readonly Regex AddressOrPath = new(
        @"\A(?:[\w.+-]+://|~?/[\w.-]+/|\.{1,2}/|[A-Za-z]:[\\/])", RegexOptions.CultureInvariant);

    // A key ends where no letter or digit touches it. An escape such as \n or %20 in front is not part of a word.
    private const string KeyStart =
        @"(?:(?<![A-Za-z0-9])|(?<=\\[bfnrt])|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4})|(?<=%[0-9A-Fa-f]{2}))";
    private const string KeyEnd = "(?![A-Za-z0-9])";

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
    private static readonly Lazy<Regex?> ConfiguredKeys =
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

    internal static string? Replace(string? text, Regex? configuredKeys)
    {
        if (string.IsNullOrEmpty(text)) return text;

        text = configuredKeys?.Replace(text, Replacement) ?? text;
        text = PrivateKey.Replace(text, Replacement);
        text = ReplaceTokens(text);
        text = Key.Replace(text, Replacement);
        return Bearer.Replace(text, "$1" + Replacement);
    }

    /// <summary>
    /// A pattern for the configured keys, longest first, so a key that contains another one is replaced whole;
    /// null when there is none.
    /// </summary>
    internal static Regex? KeysOf(Func<string, string?> environment)
    {
        try
        {
            var keys = KeyVariables
                .Select(name => environment(name)?.Trim() ?? string.Empty)
                .Where(LooksLikeAKey)
                .Distinct(StringComparer.Ordinal)
                .OrderByDescending(value => value.Length)
                .Select(Regex.Escape)
                .ToArray();
            return keys.Length == 0
                ? null
                : new Regex($"{KeyStart}(?:{string.Join('|', keys)}){KeyEnd}", RegexOptions.CultureInvariant);
        }
        catch (System.Security.SecurityException)
        {
            return null;
        }
    }

    private static bool LooksLikeAKey(string value) =>
        value.Length >= MinKeyLength
        && value.Distinct().Count() >= MinDifferentCharacters
        && value.Any(char.IsAsciiLetter)
        && value.Any(char.IsAsciiDigit)
        && !value.Any(char.IsWhiteSpace)
        && !AddressOrPath.IsMatch(value);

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
