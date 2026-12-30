package ai.traceai.privacy;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/**
 * The provider keys this process is configured with: the values of the usual key variables, such as
 * {@code OPENAI_API_KEY}, {@code AZURE_OPENAI_API_KEY}, {@code AZURE_SEARCH_API_KEY} or {@code CO_API_KEY}.
 * Not every key has a form that {@link CredentialText} knows, and a provider can repeat the key in an error.
 *
 * <p>Read once, when the SDK is first used. A local model server takes any value, so these variables also hold
 * words, zeros, URLs and file names; only a value that looks like a key is used. The values stay in this
 * object: they are not logged and not exported. They are kept apart from {@link KnownSecrets}, whose length
 * caps and work bound depend on the number and the length of the registered values.</p>
 */
final class EnvironmentSecrets {
    static final int MIN_LENGTH = 16;
    static final int MIN_DIFFERENT_CHARACTERS = 8;
    /** The variables the Python SDK reads, then those of the services only the Java wrappers cover. */
    static final List<String> VARIABLES = List.of(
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
        "CHROMA_API_KEY", "ELASTIC_API_KEY", "ELASTICSEARCH_API_KEY", "MILVUS_TOKEN", "PINECONE_API_KEY",
        "QDRANT_API_KEY", "WEAVIATE_API_KEY");

    private static final Pattern ADDRESS_OR_PATH =
        Pattern.compile("[\\w.+-]+://|~?/[\\w.-]+/|\\.{1,2}/|[A-Za-z]:[\\\\/]");
    // A key ends where no letter or digit touches it. An escape such as \n or %20 in front is not part of a word.
    private static final String START = "(?:(?<![A-Za-z0-9])|(?<=\\\\[bfnrt])|(?<=\\\\x[0-9A-Fa-f]{2})"
        + "|(?<=\\\\u[0-9A-Fa-f]{4})|(?<=%[0-9A-Fa-f]{2}))";
    private static final String END = "(?![A-Za-z0-9])";

    private static volatile EnvironmentSecrets process = ofProcess();

    private final List<String> values;
    private final Pattern pattern;

    private EnvironmentSecrets(List<String> values) {
        this.values = values;
        this.pattern = Pattern.compile(
            START + values.stream().map(Pattern::quote).collect(Collectors.joining("|", "(?:", ")")) + END);
    }

    /** @return the keys in the environment of this process */
    static EnvironmentSecrets process() {
        return process;
    }

    /** Test hook: uses these variables in place of the environment of the process; null restores it. */
    static void setProcessForTest(Map<String, String> environment) {
        process = environment == null ? ofProcess() : from(environment);
    }

    private static EnvironmentSecrets ofProcess() {
        try {
            return from(System.getenv());
        } catch (RuntimeException notReadable) {
            return new EnvironmentSecrets(List.of());
        }
    }

    static EnvironmentSecrets from(Map<String, String> environment) {
        Set<String> found = new LinkedHashSet<>();
        for (String name : VARIABLES) {
            String value = environment.get(name);
            if (value != null && looksLikeAKey(value.trim())) found.add(value.trim());
        }
        // Longest first, so a key that contains another one is replaced whole.
        List<String> sorted = new ArrayList<>(found);
        sorted.sort((a, b) -> Integer.compare(b.length(), a.length()));
        return new EnvironmentSecrets(sorted);
    }

    private static boolean looksLikeAKey(String value) {
        return value.length() >= MIN_LENGTH
            && value.chars().distinct().count() >= MIN_DIFFERENT_CHARACTERS
            && value.chars().anyMatch(c -> (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'))
            && value.chars().anyMatch(c -> c >= '0' && c <= '9')
            && value.chars().noneMatch(c -> Character.isWhitespace(c) || Character.isSpaceChar(c))
            && !ADDRESS_OR_PATH.matcher(value).lookingAt();
    }

    /** @return true when there is no key to replace */
    boolean isEmpty() {
        return values.isEmpty();
    }

    /**
     * @param text any text, may be null
     * @return the text with every key that stands on its own replaced by {@link KnownSecrets#PLACEHOLDER}, or the
     *         same instance
     */
    String replace(String text) {
        if (text == null || values.stream().noneMatch(text::contains)) return text;
        return pattern.matcher(text).replaceAll(KnownSecrets.PLACEHOLDER);
    }
}
