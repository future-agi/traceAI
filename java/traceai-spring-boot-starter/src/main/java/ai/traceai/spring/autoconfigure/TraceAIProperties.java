package ai.traceai.spring.autoconfigure;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * Configuration properties for TraceAI Spring Boot integration.
 *
 * <p>Example application.yml:</p>
 * <pre>
 * traceai:
 *   enabled: true
 *   base-url: https://api.futureagi.com
 *   api-key: ${TRACEAI_API_KEY}
 *   project-name: my-spring-app
 *   hide-inputs: false
 *   hide-outputs: false
 *   allow-insecure-http: false
 *   fail-on-refused-transport: false
 *   use-application-opentelemetry: false
 * </pre>
 */
@ConfigurationProperties(prefix = "traceai")
public class TraceAIProperties {

    /**
     * Enable or disable TraceAI instrumentation.
     */
    private boolean enabled = true;

    /**
     * The base URL for the TraceAI backend.
     */
    private String baseUrl;

    /**
     * Says that plaintext http:// export to a self-hosted collector is intended. The explicit form of
     * FI_ALLOW_INSECURE_HTTP=1: it leaves out the warning. Future AGI hosts are always sent to over https.
     */
    private boolean allowInsecureHttp = false;

    /**
     * What a refused key transport (a target that may not receive the keys) does while the context starts:
     * false (the default) logs one value-free warning and disables export, true fails the startup with a value-free error. Either way
     * nothing is sent to a refused target.
     */
    private boolean failOnRefusedTransport = false;

    /**
     * Whether traces, with prompts and answers, go to the application's own OpenTelemetry when the base URL and the API key
     * are not both set. Off by default: then nothing is sent.
     */
    private boolean useApplicationOpentelemetry = false;

    /**
     * The API key for authentication.
     */
    private String apiKey;

    /**
     * The secret key for authentication.
     */
    private String secretKey;

    /**
     * The project name for trace attribution.
     */
    private String projectName;

    /**
     * The service name for trace attribution.
     * If not set, uses the Spring application name.
     */
    private String serviceName;

    /**
     * Whether to hide input values in traces.
     * If not set, FI_HIDE_INPUTS decides.
     */
    Boolean hideInputs;

    /**
     * Whether to hide output values in traces.
     * If not set, FI_HIDE_OUTPUTS decides.
     */
    Boolean hideOutputs;

    /**
     * Whether to hide input messages in traces.
     * If not set, FI_HIDE_INPUT_MESSAGES decides.
     */
    Boolean hideInputMessages;

    /**
     * Whether to hide output messages in traces.
     * If not set, FI_HIDE_OUTPUT_MESSAGES decides.
     */
    Boolean hideOutputMessages;

    /**
     * Enable console span exporter for debugging.
     */
    private boolean enableConsoleExporter = false;

    /**
     * Batch size for span export.
     */
    private int batchSize = 512;

    /**
     * Export interval in milliseconds.
     */
    private long exportIntervalMs = 5000;

    // Getters and Setters

    public boolean isEnabled() {
        return enabled;
    }

    public void setEnabled(boolean enabled) {
        this.enabled = enabled;
    }

    public String getBaseUrl() {
        return baseUrl;
    }

    public void setBaseUrl(String baseUrl) {
        this.baseUrl = baseUrl;
    }

    public String getApiKey() {
        return apiKey;
    }

    public void setApiKey(String apiKey) {
        this.apiKey = apiKey;
    }

    public String getSecretKey() {
        return secretKey;
    }

    public void setSecretKey(String secretKey) {
        this.secretKey = secretKey;
    }

    public String getProjectName() {
        return projectName;
    }

    public void setProjectName(String projectName) {
        this.projectName = projectName;
    }

    public String getServiceName() {
        return serviceName;
    }

    public void setServiceName(String serviceName) {
        this.serviceName = serviceName;
    }

    public boolean isHideInputs() {
        return Boolean.TRUE.equals(hideInputs);
    }

    public void setHideInputs(boolean hideInputs) {
        this.hideInputs = hideInputs;
    }

    public boolean isHideOutputs() {
        return Boolean.TRUE.equals(hideOutputs);
    }

    public void setHideOutputs(boolean hideOutputs) {
        this.hideOutputs = hideOutputs;
    }

    public boolean isHideInputMessages() {
        return Boolean.TRUE.equals(hideInputMessages);
    }

    public void setHideInputMessages(boolean hideInputMessages) {
        this.hideInputMessages = hideInputMessages;
    }

    public boolean isHideOutputMessages() {
        return Boolean.TRUE.equals(hideOutputMessages);
    }

    public void setHideOutputMessages(boolean hideOutputMessages) {
        this.hideOutputMessages = hideOutputMessages;
    }

    public boolean isEnableConsoleExporter() {
        return enableConsoleExporter;
    }

    public void setEnableConsoleExporter(boolean enableConsoleExporter) {
        this.enableConsoleExporter = enableConsoleExporter;
    }

    public int getBatchSize() {
        return batchSize;
    }

    public void setBatchSize(int batchSize) {
        this.batchSize = batchSize;
    }

    public long getExportIntervalMs() {
        return exportIntervalMs;
    }

    public void setExportIntervalMs(long exportIntervalMs) {
        this.exportIntervalMs = exportIntervalMs;
    }

    public boolean isAllowInsecureHttp() { return allowInsecureHttp; }
    public void setAllowInsecureHttp(boolean allowInsecureHttp) { this.allowInsecureHttp = allowInsecureHttp; }
    public boolean isFailOnRefusedTransport() { return failOnRefusedTransport; }
    public void setFailOnRefusedTransport(boolean failOnRefusedTransport) { this.failOnRefusedTransport = failOnRefusedTransport; }
    public boolean isUseApplicationOpentelemetry() { return useApplicationOpentelemetry; }
    public void setUseApplicationOpentelemetry(boolean useApplicationOpentelemetry) { this.useApplicationOpentelemetry = useApplicationOpentelemetry; }
}
