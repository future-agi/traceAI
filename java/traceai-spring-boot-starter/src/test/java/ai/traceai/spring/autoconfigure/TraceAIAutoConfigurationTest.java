package ai.traceai.spring.autoconfigure;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import ai.traceai.TraceAI;
import ai.traceai.TraceConfig;
import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.OpenTelemetry;
import io.opentelemetry.sdk.OpenTelemetrySdk;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.beans.factory.config.BeanPostProcessor;
import org.springframework.beans.factory.support.AbstractBeanDefinition;
import org.springframework.boot.autoconfigure.AutoConfigurations;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;

import java.util.List;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;

@ExtendWith(OutputCaptureExtension.class)
class TraceAIAutoConfigurationTest {
    private final ApplicationContextRunner runner = new ApplicationContextRunner()
        .withConfiguration(AutoConfigurations.of(TraceAIAutoConfiguration.class));
    private final ApplicationContextRunner borrowing = runner.withPropertyValues("traceai.use-application-opentelemetry=true");

    @AfterEach
    void reset() {
        TraceAI.shutdown();
        GlobalOpenTelemetry.resetForTest();
    }

    @Test
    void applicationOpenTelemetryGetsNothingUnlessAskedFor(CapturedOutput output) {
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        try (SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            OpenTelemetry sdk = OpenTelemetrySdk.builder().setTracerProvider(provider).build();
            runner.withBean(OpenTelemetry.class, () -> sdk).withBean("two", OpenTelemetry.class, OpenTelemetry::noop)
                .run(context -> {
                    assertThat(context).hasNotFailed();
                    context.getBean(FITracer.class).startSpan("private", FISpanKind.LLM).end();
                });
            assertThat(exporter.getFinishedSpanItems()).isEmpty();
        }
        assertThat(output.getOut().lines().filter(line -> line.contains("TraceAI sends no traces"))).singleElement().asString()
            .contains("or traceai.use-application-opentelemetry=true to send them");
    }

    /** An aspect of the application can put a proxy in front of the properties bean: its getters answer, its own fields are empty. */
    @Test
    void theHidePropertiesCountBehindAProxy() {
        runner.withBean(BeanPostProcessor.class, () -> replacingProperties(properties -> {
            ProxyFactory proxy = new ProxyFactory(properties);
            proxy.setProxyTargetClass(true);
            return (TraceAIProperties) proxy.getProxy();
        })).withPropertyValues("traceai.hide-inputs=true", "traceai.hide-outputs=true", "traceai.hide-input-messages=true", "traceai.hide-output-messages=true")
            .run(context -> {
                assertThat(context.getBean(TraceAIProperties.class).getClass()).isNotEqualTo(TraceAIProperties.class);
                assertEverythingIsHidden(context.getBean(FITracer.class).getConfig());
            });
    }

    @Test
    void theGettersOfASubclassOfThePropertiesCount() {
        runner.withBean(BeanPostProcessor.class, () -> replacingProperties(properties -> new TraceAIProperties() {
            @Override public boolean isHideInputs() { return true; }
            @Override public boolean isHideOutputs() { return true; }
            @Override public boolean isHideInputMessages() { return true; }
            @Override public boolean isHideOutputMessages() { return true; }
        })).run(context -> assertEverythingIsHidden(context.getBean(FITracer.class).getConfig()));
    }

    private static BeanPostProcessor replacingProperties(UnaryOperator<TraceAIProperties> replacement) {
        return new BeanPostProcessor() {
            @Override public Object postProcessAfterInitialization(Object bean, String name) {
                return bean instanceof TraceAIProperties properties ? replacement.apply(properties) : bean;
            }
        };
    }

    private static void assertEverythingIsHidden(TraceConfig config) {
        assertThat(List.of(config.isHideInputs(), config.isHideOutputs(), config.isHideInputMessages(), config.isHideOutputMessages()))
            .containsOnly(true);
    }

    @Test
    void theWarningSaysThatTheApplicationHasNoOpenTelemetryBean(CapturedOutput output) {
        borrowing.run(context -> assertThat(context).hasNotFailed().hasSingleBean(FITracer.class));
        assertThat(output.getOut().lines().filter(line -> line.contains("TraceAI sends no traces"))).singleElement().asString()
            .contains("the application has no OpenTelemetry bean", "traceai.base-url, traceai.api-key and traceai.secret-key")
            .doesNotContain("or traceai.use-application-opentelemetry=true");
    }

    @Test
    void aContextThatClosesItsOwnOpenTelemetryStopsTheBorrowedTracer() {
        borrowing.withBean(OpenTelemetry.class, OpenTelemetry::noop).run(owner -> {
            FITracer shared = owner.getBean(FITracer.class);
            runner.run(other -> assertThat(other.getBean(FITracer.class)).isSameAs(shared));
            assertThat(TraceAI.getTracer()).isSameAs(shared);
        });
        assertThat(TraceAI.isInitialized()).isFalse();
    }

    @Test
    void borrowsApplicationOpenTelemetryWithoutDuplicatePipeline() {
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        try (SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            OpenTelemetry sdk = OpenTelemetrySdk.builder().setTracerProvider(provider).build();
            borrowing.withBean(OpenTelemetry.class, () -> sdk,
                    definition -> ((AbstractBeanDefinition) definition).setDestroyMethodName(""))
                .run(context -> {
                    assertThat(context).hasNotFailed().hasSingleBean(FITracer.class);
                    FITracer tracer = context.getBean(FITracer.class);
                    assertThat(tracer).isSameAs(TraceAI.getTracer());
                    tracer.startSpan("borrowed", FISpanKind.CHAIN).end();
                    assertThat(exporter.getFinishedSpanItems()).hasSize(1);
                    assertThat(exporter.getFinishedSpanItems().get(0).getName()).isEqualTo("borrowed");
                });
            sdk.getTracer("application").spanBuilder("after-context").startSpan().end();
            assertThat(exporter.getFinishedSpanItems()).hasSize(2);
        }
    }

    @Test
    void existingGlobalAndApplicationBeanDoNotCollide() {
        try (SdkTracerProvider provider = SdkTracerProvider.builder().build()) {
            OpenTelemetry sdk = OpenTelemetrySdk.builder().setTracerProvider(provider).buildAndRegisterGlobal();
            borrowing.withBean(OpenTelemetry.class, () -> sdk,
                    definition -> ((AbstractBeanDefinition) definition).setDestroyMethodName(""))
                .run(context -> assertThat(context).hasNotFailed().hasSingleBean(FITracer.class));
        }
    }

    @Test
    void providerOnlyBeanIsBorrowed() {
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        try (SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            borrowing.withBean(SdkTracerProvider.class, () -> provider,
                    definition -> ((AbstractBeanDefinition) definition).setDestroyMethodName(""))
                .run(context -> {
                    assertThat(context).hasNotFailed();
                    context.getBean(FITracer.class).startSpan("provider-only", FISpanKind.CHAIN).end();
                    assertThat(exporter.getFinishedSpanItems()).hasSize(1);
                });
            provider.get("application").spanBuilder("still-running").startSpan().end();
            assertThat(exporter.getFinishedSpanItems()).hasSize(2);
        }
        assertThat(TraceAI.isInitialized()).isFalse();
    }

    @Test
    void disabledStarterDoesNotInitializeAnything() {
        runner.withPropertyValues("traceai.enabled=false").run(context -> {
            assertThat(context).hasNotFailed().doesNotHaveBean(FITracer.class);
            assertThat(TraceAI.isInitialized()).isFalse();
        });
    }

    @Test
    void customTracerIsNotReplaced() {
        FITracer custom = new FITracer(OpenTelemetry.noop().getTracer("custom"));
        runner.withBean(FITracer.class, () -> custom).run(context -> {
            assertThat(context).hasNotFailed().hasSingleBean(FITracer.class);
            assertThat(context.getBean(FITracer.class)).isSameAs(custom);
            assertThat(TraceAI.isInitialized()).isFalse();
        });
    }

    @Test
    void alreadyInitializedTracerRemainsApplicationOwned() {
        TraceAI.init(ai.traceai.TraceConfig.builder().build(), OpenTelemetry.noop());
        FITracer applicationTracer = TraceAI.getTracer();
        runner.run(context -> assertThat(context.getBean(FITracer.class)).isSameAs(applicationTracer));
        assertThat(TraceAI.isInitialized()).isTrue();
        assertThat(TraceAI.getTracer()).isSameAs(applicationTracer);
    }

    @Test
    void standaloneContextsCanRestartWithoutTouchingGlobal() {
        GlobalOpenTelemetry.set(OpenTelemetry.noop());
        OpenTelemetry global = GlobalOpenTelemetry.get();
        for (int i = 0; i < 2; i++) {
            runner.run(context -> {
                assertThat(context).hasNotFailed().hasSingleBean(FITracer.class);
                assertThat(context.getBean(FITracer.class)).isSameAs(TraceAI.getTracer());
            });
            assertThat(TraceAI.isInitialized()).isFalse();
            assertThat(GlobalOpenTelemetry.get()).isSameAs(global);
        }
    }

    @Test
    void ambiguousApplicationSdksFailInsteadOfSilentlyCreatingAnotherProvider() {
        borrowing.withBean("one", OpenTelemetry.class, OpenTelemetry::noop)
            .withBean("two", OpenTelemetry.class, OpenTelemetry::noop)
            .run(context -> {
                assertThat(context).hasFailed();
                assertThat(TraceAI.isInitialized()).isFalse();
            });
    }

    @Test
    void primaryApplicationSdkResolvesAmbiguity() {
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        try (SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            OpenTelemetry sdk = OpenTelemetrySdk.builder().setTracerProvider(provider).build();
            borrowing.withBean("unused", OpenTelemetry.class, OpenTelemetry::noop)
                .withBean("primary", OpenTelemetry.class, () -> sdk, definition -> {
                    definition.setPrimary(true);
                    ((AbstractBeanDefinition) definition).setDestroyMethodName("");
                }).run(context -> {
                    assertThat(context).hasNotFailed();
                    context.getBean(FITracer.class).startSpan("primary", FISpanKind.CHAIN).end();
                    assertThat(exporter.getFinishedSpanItems()).hasSize(1);
                });
        }
    }

    @Test
    void consoleExporterKeepsTheStarterOwnedProvider() {
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        try (SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            OpenTelemetry sdk = OpenTelemetrySdk.builder().setTracerProvider(provider).build();
            borrowing.withPropertyValues("traceai.enable-console-exporter=true")
                .withBean(OpenTelemetry.class, () -> sdk,
                    definition -> ((AbstractBeanDefinition) definition).setDestroyMethodName(""))
                .run(context -> context.getBean(FITracer.class).startSpan("console", FISpanKind.CHAIN).end());
            assertThat(exporter.getFinishedSpanItems()).isEmpty();
        }
    }

    @Test
    void bringsTheSpringAiWrappersButNotSpringAi() {
        assertThat(getClass().getClassLoader().getResource("ai/traceai/spring/TracedChatModel.class"))
            .isNotNull();
        assertThat(getClass().getClassLoader().getResource("org/springframework/ai/chat/model/ChatModel.class"))
            .isNull();
    }
}
