package ai.traceai.spring.autoconfigure;

import ai.traceai.FITracer;
import ai.traceai.KeyTransport;
import ai.traceai.TraceAI;
import ai.traceai.TraceConfig;
import io.opentelemetry.api.OpenTelemetry;
import io.opentelemetry.api.trace.TracerProvider;
import io.opentelemetry.context.propagation.ContextPropagators;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.DisposableBean;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.AutoConfiguration;
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;

import java.util.ArrayList;
import java.util.List;
import java.util.function.Consumer;

/**
 * Spring Boot configuration for {@link FITracer}.
 *
 * <p>This configures TraceAI; it does not instrument Spring AI or any other framework.
 * Add the integration for the library you call, or use that framework's native
 * observability.</p>
 *
 * <p>Provider selection:</p>
 * <ul>
 *   <li>When {@code traceai.base-url} and {@code traceai.api-key} (or {@code FI_BASE_URL}
 *   and {@code FI_API_KEY}) are set, or the console exporter is enabled, TraceAI owns a
 *   provider with that export configuration, as in earlier releases. It never registers
 *   that provider globally.</li>
 *   <li>Otherwise, with {@code traceai.use-application-opentelemetry=true} and an
 *   {@link OpenTelemetry} or {@link TracerProvider} bean in the application (for example
 *   Spring Boot's native tracing), FITracer spans, with prompts and answers, use that
 *   application-owned pipeline. The starter adds no provider, exporter or processor and
 *   never flushes or closes the application's SDK.</li>
 *   <li>Otherwise nothing is sent, and one warning says so.</li>
 * </ul>
 *
 * <p>Disable the starter with {@code traceai.enabled=false}.</p>
 * <pre>
 * traceai:
 *   base-url: https://api.futureagi.com
 *   api-key: ${FI_API_KEY}
 *   project-name: my-spring-app
 * </pre>
 */
@AutoConfiguration(afterName = {
    "org.springframework.boot.actuate.autoconfigure.opentelemetry.OpenTelemetryAutoConfiguration",
    "org.springframework.boot.actuate.autoconfigure.tracing.OpenTelemetryAutoConfiguration",
    "org.springframework.boot.actuate.autoconfigure.tracing.OpenTelemetryTracingAutoConfiguration",
    "org.springframework.boot.opentelemetry.autoconfigure.OpenTelemetryAutoConfiguration",
    "org.springframework.boot.micrometer.tracing.opentelemetry.autoconfigure.OpenTelemetryTracingAutoConfiguration"
})
@EnableConfigurationProperties(TraceAIProperties.class)
@ConditionalOnProperty(prefix = "traceai", name = "enabled", havingValue = "true", matchIfMissing = true)
public class TraceAIAutoConfiguration implements DisposableBean {

    private static final Logger logger = LoggerFactory.getLogger(TraceAIAutoConfiguration.class);

    @Value("${spring.application.name:spring-app}")
    private String applicationName;

    // Field injection keeps the existing public no-argument constructor.
    @Autowired
    private ObjectProvider<OpenTelemetry> openTelemetryBeans;

    @Autowired
    private ObjectProvider<TracerProvider> tracerProviderBeans;

    // The tracer the starter created in this JVM and the number of open contexts that use it, guarded by this class.
    private static FITracer starterTracer;
    private static int openContexts;

    // The starter's tracer that this context uses, and whether it sends to this context's own OpenTelemetry.
    private FITracer initializedTracer;
    private boolean usesApplicationSdk;

    /**
     * Creates the FITracer bean with configuration from properties.
     *
     * @param properties the TraceAI configuration properties
     * @return the configured FITracer
     */
    @Bean
    @ConditionalOnMissingBean
    public FITracer fiTracer(TraceAIProperties properties) {
        synchronized (TraceAIAutoConfiguration.class) {
            if (!TraceAI.isInitialized()) {
                start(properties);
                starterTracer = TraceAI.getTracer();
                openContexts = 0;
            }
            FITracer tracer = TraceAI.getTracer();
            // An application that initialized the public singleton retains its lifecycle.
            if (tracer == starterTracer) {
                initializedTracer = tracer;
                openContexts++;
            }
            return tracer;
        }
    }

    private void start(TraceAIProperties properties) {
        String serviceName = properties.getServiceName() != null
            ? properties.getServiceName()
            : applicationName;

        TraceConfig config = configuration(properties, serviceName, true);

        boolean starterExports = (config.getBaseUrl() != null && config.getApiKey() != null)
            || config.isEnableConsoleExporter();
        OpenTelemetry applicationSdk = starterExports || !properties.isUseApplicationOpentelemetry() ? null : applicationOpenTelemetry();
        if (applicationSdk != null) {
            warnAboutIgnoredExportSettings(properties, config);
            TraceAI.init(config, applicationSdk);
            usesApplicationSdk = true;
            logger.info("TraceAI uses the application's OpenTelemetry; export and resources come from that SDK");
        } else {
            if (!starterExports) {
                String connection = "traceai.base-url, traceai.api-key and traceai.secret-key (or FI_BASE_URL, FI_API_KEY and FI_SECRET_KEY)";
                if (properties.isUseApplicationOpentelemetry()) {
                    logger.warn("TraceAI sends no traces: traceai.use-application-opentelemetry=true is set, but the application has no "
                        + "OpenTelemetry bean. Add one, for example with Spring Boot's tracing, or set " + connection);
                } else {
                    logger.warn("TraceAI sends no traces: set " + connection + ", or traceai.use-application-opentelemetry=true to send "
                        + "them, with prompts and answers, to the application's own OpenTelemetry");
                }
            }
            logger.info("Initializing TraceAI with project: {}", properties.getProjectName());
            // Initialize TraceAI. A refused key transport throws KeyTransport.Refused, whose message names no value;
            // the failure-mode property only chooses whether that fails startup or disables export.
            try {
                TraceAI.init(config);
            } catch (KeyTransport.Refused refused) {
                if (properties.isFailOnRefusedTransport()) {
                    throw refused;
                }
                logger.warn("TraceAI export is disabled: {}", refused.getMessage());
                TraceAI.init(configuration(properties, serviceName, false));
            }
            logger.info("TraceAI initialized successfully (version {})", TraceAI.getVersion());
        }
    }

    private static TraceConfig configuration(TraceAIProperties properties, String serviceName, boolean export) {
        TraceConfig.Builder builder = TraceConfig.builder()
            .exportEnabled(export)
            .baseUrl(export ? properties.getBaseUrl() : null)
            .apiKey(export ? properties.getApiKey() : null)
            .secretKey(export ? properties.getSecretKey() : null)
            .allowInsecureHttp(properties.isAllowInsecureHttp())
            .projectName(properties.getProjectName())
            .serviceName(serviceName)
            .enableConsoleExporter(properties.isEnableConsoleExporter())
            .batchSize(properties.getBatchSize())
            .exportIntervalMs(properties.getExportIntervalMs());
        // Only what the application sets: a value given to the builder, false included, wins over the FI_HIDE_* variables.
        hide(properties.isHideInputs(), properties.hideInputs, builder::hideInputs);
        hide(properties.isHideOutputs(), properties.hideOutputs, builder::hideOutputs);
        hide(properties.isHideInputMessages(), properties.hideInputMessages, builder::hideInputMessages);
        hide(properties.isHideOutputMessages(), properties.hideOutputMessages, builder::hideOutputMessages);
        return builder.build();
    }

    /** The getter decides: the fields of a proxy are empty, and a subclass can answer for itself. The field only tells an explicit false from none. */
    private static void hide(boolean getter, Boolean field, Consumer<Boolean> setting) {
        if (getter || field != null) setting.accept(getter);
    }

    private OpenTelemetry applicationOpenTelemetry() {
        OpenTelemetry sdk = openTelemetryBeans != null ? openTelemetryBeans.getIfAvailable() : null;
        if (sdk != null) {
            return sdk;
        }
        TracerProvider provider = tracerProviderBeans != null ? tracerProviderBeans.getIfAvailable() : null;
        if (provider == null) {
            return null;
        }
        // Adapt the API only: never create or assume ownership of another SDK/provider.
        return new OpenTelemetry() {
            @Override
            public TracerProvider getTracerProvider() {
                return provider;
            }

            @Override
            public ContextPropagators getPropagators() {
                return ContextPropagators.noop();
            }
        };
    }

    private void warnAboutIgnoredExportSettings(TraceAIProperties properties, TraceConfig config) {
        TraceAIProperties defaults = new TraceAIProperties();
        List<String> ignored = new ArrayList<>();
        if (config.getBaseUrl() != null) ignored.add("base-url");
        if (config.getApiKey() != null) ignored.add("api-key");
        if (config.getSecretKey() != null) ignored.add("secret-key");
        if (config.getProjectName() != null) ignored.add("project-name");
        if (properties.getServiceName() != null) ignored.add("service-name");
        if (properties.getBatchSize() != defaults.getBatchSize()) ignored.add("batch-size");
        if (properties.getExportIntervalMs() != defaults.getExportIntervalMs()) ignored.add("export-interval-ms");
        if (!ignored.isEmpty()) {
            logger.warn("TraceAI is using the application's OpenTelemetry because traceai.base-url and "
                + "traceai.api-key are not both set; ignoring traceai {}. Configure export and resource "
                + "attributes on the application's OpenTelemetry SDK, or set both connection properties.",
                String.join(", ", ignored));
        }
    }

    /**
     * Sends what is waiting when this context closes. TraceAI stops with the last open context that uses it, or with the
     * context whose OpenTelemetry it uses.
     */
    @Override
    public void destroy() {
        synchronized (TraceAIAutoConfiguration.class) {
            if (initializedTracer == null || initializedTracer != starterTracer) {
                return;
            }
            if (--openContexts == 0 || usesApplicationSdk) {
                starterTracer = null;
                if (TraceAI.isInitialized() && TraceAI.getTracer() == initializedTracer) {
                    TraceAI.shutdown();
                }
                return;
            }
        }
        TraceAI.flush();
    }
}
