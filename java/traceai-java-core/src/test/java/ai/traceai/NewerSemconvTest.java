package ai.traceai;

import org.junit.jupiter.api.Test;

import java.io.File;
import java.net.URL;
import java.net.URLClassLoader;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/** An application may bring a newer opentelemetry-semconv, which has no ResourceAttributes class. TraceAI starts there too. */
class NewerSemconvTest {

    @Test
    void startsWithoutTheClassesThatNewerVersionsLeftOut() throws Exception {
        List<URL> path = new ArrayList<>();
        for (String entry : System.getProperty("java.class.path").split(File.pathSeparator)) {
            path.add(new File(entry).toURI().toURL());
        }
        try (URLClassLoader application = new URLClassLoader(path.toArray(new URL[0]), ClassLoader.getPlatformClassLoader()) {
            @Override
            protected Class<?> findClass(String name) throws ClassNotFoundException {
                if (name.equals("io.opentelemetry.semconv.ResourceAttributes")) {
                    throw new ClassNotFoundException(name);
                }
                return super.findClass(name);
            }
        }) {
            Class<?> traceAI = application.loadClass("ai.traceai.TraceAI");
            Class<?> config = application.loadClass("ai.traceai.TraceConfig");
            Object builder = config.getMethod("builder").invoke(null);
            Object built = builder.getClass().getMethod("build").invoke(builder);
            traceAI.getMethod("init", config).invoke(null, built);
            try {
                assertThat(traceAI.getMethod("isInitialized").invoke(null)).isEqualTo(true);
            } finally {
                traceAI.getMethod("shutdown").invoke(null);
            }
        }
    }
}
