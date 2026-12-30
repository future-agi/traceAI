package ai.traceai.privacy;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The provider keys this process is configured with: the values of the usual key variables, such as
 * {@code OPENAI_API_KEY}, {@code AZURE_OPENAI_API_KEY}, {@code AZURE_SEARCH_API_KEY} or {@code CO_API_KEY}.
 * Not every key has a form that {@link CredentialText} knows, and a provider can repeat the key in an error.
 *
 * <p>Read once, when the SDK is first used. Values shorter than 16 characters are ignored: they are test
 * values or could be ordinary words. The values stay in this object: they are not logged and not exported.
 * They are kept apart from {@link KnownSecrets}, whose length caps and work bound depend on the number and
 * the length of the registered values.</p>
 */
final class EnvironmentSecrets {
    static final int MIN_LENGTH = 16;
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

    private static volatile EnvironmentSecrets process = ofProcess();

    private final List<String> values;

    private EnvironmentSecrets(List<String> values) {
        this.values = values;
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
            if (value != null && value.trim().length() >= MIN_LENGTH) found.add(value.trim());
        }
        // Longest first, so a key that contains another one is replaced whole.
        List<String> sorted = new ArrayList<>(found);
        sorted.sort((a, b) -> Integer.compare(b.length(), a.length()));
        return new EnvironmentSecrets(sorted);
    }

    /** @return true when there is no key to replace */
    boolean isEmpty() {
        return values.isEmpty();
    }

    /**
     * @param text any text, may be null
     * @return the text with every key replaced by {@link KnownSecrets#PLACEHOLDER}, or the same instance
     */
    String replace(String text) {
        if (text == null) return null;
        String result = text;
        for (String value : values) {
            if (result.contains(value)) result = result.replace(value, KnownSecrets.PLACEHOLDER);
        }
        return result;
    }
}
