package ai.traceai;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

class TracesUrlTest {
    private static String configured(Map<String, String> environment) {
        return TraceConfig.builder().build(environment::get).getBaseUrl();
    }

    @ParameterizedTest
    @ValueSource(strings = {"http://localhost:8100", "http://localhost:8100/", " http://localhost:8100 ",
        "http://localhost:8100/tracer/v1/traces", "http://localhost:8100/tracer/v1/traces/"})
    void namesTheCollectorWithOrWithoutTheTracesPath(String value) {
        assertThat(configured(Map.of("FI_TRACES_URL", value))).isEqualTo("http://localhost:8100");
        assertThat(configured(Map.of("FI_TRACES_URL", value, "FI_BASE_URL", "http://localhost:8000")))
            .isEqualTo("http://localhost:8100");
    }

    @Test
    void keepsAPathOfItsOwn() {
        assertThat(configured(Map.of("FI_TRACES_URL", "https://host/collector/"))).isEqualTo("https://host/collector");
    }

    @ParameterizedTest
    @ValueSource(strings = {"", "  "})
    void aBlankValueIsNotSet(String value) {
        assertThat(configured(Map.of("FI_TRACES_URL", value, "FI_BASE_URL", "http://localhost:8000/")))
            .isEqualTo("http://localhost:8000/");
        assertThat(configured(Map.of("FI_TRACES_URL", value))).isNull();
    }

    @Test
    void aBaseUrlInCodeComesFirst() {
        assertThat(TraceConfig.builder().baseUrl("http://code").build(Map.of("FI_TRACES_URL", "http://traces")::get).getBaseUrl())
            .isEqualTo("http://code");
    }
}
