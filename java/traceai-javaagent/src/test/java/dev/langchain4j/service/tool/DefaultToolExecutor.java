package dev.langchain4j.service.tool;

import dev.langchain4j.agent.tool.ToolExecutionRequest;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;

/** Test stand-in for LangChain4j's executor of {@code @Tool} methods: the message of the exception a tool throws becomes the tool's result. */
public class DefaultToolExecutor implements ToolExecutor {
    private final Object tools;
    private final Method method;
    public DefaultToolExecutor(Object tools, Method method) { this.tools = tools; this.method = method; }
    @Override public String execute(ToolExecutionRequest request, Object memoryId) {
        try { return execute(new Object[] {request.arguments()}); }
        catch (IllegalAccessException error) { throw new RuntimeException(error); }
        catch (InvocationTargetException error) { return error.getCause().getMessage(); }
    }
    private String execute(Object[] arguments) throws IllegalAccessException, InvocationTargetException {
        return (String)method.invoke(tools, arguments);
    }
}
