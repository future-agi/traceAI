package ai.traceai.apptest;

import java.lang.reflect.InvocationTargetException;

/**
 * A child-JVM application that runs the google-adk module's AdkApp (reached reflectively because ADK is not on the compile class path of
 * this module) with a model whose call fails: its endpoint is no address, and the exception's message quotes it.
 *
 * <p>Arguments: AdkApp's own. The message the application catches is printed as {@code FAILED=}.
 */
public final class FailingAdkApp {
    /** What follows the model endpoint: the space makes it an invalid address. */
    public static final String LOGIN = "/ login with password=SeedAdk55Qx";

    public static void main(String[] args) throws Exception {
        args[1] += LOGIN;
        try {
            Class.forName("ai.traceai.googleadk.AdkApp").getMethod("main", String[].class).invoke(null, (Object)args);
            System.out.println("NO_FAILURE");
        } catch (InvocationTargetException failed) { System.out.println("FAILED=" + failed.getCause().getMessage()); }
        ClassLoader.getSystemClassLoader().loadClass("ai.traceai.auto.TraceAIAuto").getMethod("shutdown").invoke(null);
        System.out.println("DONE");
        System.exit(0);
    }
}
