package ai.traceai.privacy;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.sdk.testing.junit5.OpenTelemetryExtension;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.RegisterExtension;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Duration;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

class RequestFieldsTest {
    @RegisterExtension
    static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();

    /** In both columns ' stands for a quotation mark, in the second one # for the marker. */
    @ParameterizedTest
    @CsvSource(delimiter = '|', quoteCharacter = '~', value = {
        "{'model':'m','api_key':'tok'}|{'model':'m','api_key':'#'}",
        "{'apiKey':'tok','X-Api-Key':'tok','extra_headers':{'X-Team':'tok','X-Count':1,'X-Empty':''},'extra_query':{'k':'tok'}}"
            + "|{'apiKey':'#','X-Api-Key':'#','extra_headers':{'X-Team':'#','X-Count':'#','X-Empty':''},'extra_query':{'k':'#'}}",
        "{'http_options':{'headers':['tok']},'seed':1.0}|{'http_options':{'headers':'#'},'seed':1.0}",
        "{'mcp_servers':[{'type':'url','url':'https://u:tok@mcp.example/sse?k=tok','authorization_token':'tok','tool_configuration':{'enabled':true}}]}"
            + "|{'mcp_servers':[{'type':'url','url':'https://#@mcp.example/sse?k=#','authorization_token':'#','tool_configuration':{'enabled':true}}]}",
        "{'tools':[{'type':'mcp','server_url':'https://mcp.example/sse?k=tok','headers':{'X':'tok'},'authorization':{'scheme':'tok'}}]}"
            + "|{'tools':[{'type':'mcp','server_url':'https://mcp.example/sse?k=#','headers':{'X':'#'},'authorization':'#'}]}",
        "{'data_sources':[{'parameters':{'index':'i','authentication':{'type':'api_key','key':'tok'}}}]}"
            + "|{'data_sources':[{'parameters':{'index':'i','authentication':{'type':'api_key','key':'#'}}}]}",
        "{'connectors':[{'id':'web','user_access_token':'tok','options':{'api_key':'tok','site':'x'}}]}"
            + "|{'connectors':[{'id':'web','user_access_token':'#','options':{'api_key':'#','site':'x'}}]}"})
    void valuesThatCanBeACredentialAreReplaced(String recorded, String expected) {
        String result = RequestFields.withoutCredentials(recorded.replace('\'', '"'));
        assertThat(result).isEqualTo(expected.replace('\'', '"').replace("#", "<redacted>"));
        assertThat(RequestFields.withoutCredentials(result)).isEqualTo(result);
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "{'model':'m','max_tokens':5,'messages':[{'role':'user','content':'my api_key: is'}]}",
        // Content of the call: messages, inputs and the arguments of tool calls.
        "{'messages':[{'role':'assistant','content':[{'type':'tool_use','input':{'headers':{'a':'b'},'password':'p'}}]}]}",
        "{'input':{'api_key':'x'},'output':[{'headers':{'a':'b'}}]}",
        "{'text':'','tool_calls':[{'name':'call','parameters':{'url':'https://x.example','headers':{'Accept':'text/html'},'password':'p','api_key':'k'}}]}",
        // Tools, their examples and schemas: names, not values.
        "{'tools':[{'name':'call','input_schema':{'type':'object','properties':{'api_key':{'type':'string'},'headers':{'description':'d'}}},'input_examples':[{'headers':{'Accept':'text/html'},'password':'p'}]}]}",
        "{'tools':[{'type':'function','function':{'name':'f','parameters':{'properties':{'headers':{'anyOf':[]}}}},'headers':{'a':'b'},'server_url':'https://x.example/?k=1'}]}",
        "{'output_config':{'format':{'type':'json_schema','schema':{'properties':{'headers':{'type':'object'},'password':{'type':'string'}}}}}}",
        "{'response_format':{'type':'json_schema','json_schema':{'name':'n','schema':{'headers':{'type':'object'}}}}}",
        // Empty values.
        "{'api_key':null,'authorization':'','headers':{},'extra_query':[],'mcp_servers':[{'url':'https://mcp.example/api/v2/github','authorization_token':null}]}",
        "{'logprobs':[{'token':'a'}]}", "plain text with 'api_key'", "{'api_key':'cut of", ""})
    void everythingElseIsRecordedAsItIs(String text) {
        String recorded = text.replace('\'', '"');
        assertThat(RequestFields.withoutCredentials(recorded)).isSameAs(recorded);
        assertThat(RequestFields.withoutCredentials(null)).isNull();
    }

    /** Only the wrappers of provider SDKs use it: what an application records itself is its own content. */
    @Test
    void whatAnApplicationRecordsItselfStays() {
        FITracer tracer = new FITracer(otel.getOpenTelemetry().getTracer("t"));
        var span = tracer.startSpan("s", FISpanKind.LLM);
        tracer.setRawInput(span, Map.of("password", "typed"));
        tracer.setRawOutput(span, Map.of("headers", Map.of("a", "b")));
        span.end();
        var attributes = otel.getSpans().get(0).getAttributes();
        assertThat(attributes.get(AttributeKey.stringKey("fi.raw_input"))).isEqualTo("{\"password\":\"typed\"}");
        assertThat(attributes.get(AttributeKey.stringKey("fi.raw_output"))).isEqualTo("{\"headers\":{\"a\":\"b\"}}");
    }

    @Test
    void longRequestsAreReadInBoundedTime() {
        String text = "{\"api_key\":\"tok\",\"x\":\"" + "\\\"headers ".repeat(300_000) + "\"}";
        assertTimeoutPreemptively(Duration.ofSeconds(10), () ->
            assertThat(RequestFields.withoutCredentials(text)).doesNotContain("tok").contains("headers"));
    }
}
