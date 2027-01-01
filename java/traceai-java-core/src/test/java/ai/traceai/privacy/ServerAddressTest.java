package ai.traceai.privacy;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

/** The cases of the TypeScript package. */
class ServerAddressTest {
    /** Made-up values that look like keys. */
    private static final String KEY = "a8F3kd92Ls0qPz81XvTn", HEX = "3f9a1bc77de204f86a5c";

    @ParameterizedTest
    @ValueSource(strings = {
        "https://mcp.example.com", "https://mcp.example.com/", "http://localhost:3000/mcp", "localhost:3000/sse", "stdio:///opt/tools/server",
        "https://mcp.example.com/api/v2/github", "https://mcp.example.com/v1.12.3/sse", "https://mcp.example.com/v2.1.0-beta.20261231/sse",
        "https://mcp.example.com/2026-12-31/mcp", "https://mcp.example.com/2026-12-31T22:00:00Z/mcp", "https://mcp.example.com/20261231T220000Z/mcp",
        "https://mcp.example.com/release-2026-12-31/mcp", "https://mcp.example.com/workspace-1234567890/mcp",
        "https://mcp.example.com/workspaces/3f2504e0-4f89-41d3-9a0c-0305e82c3301/mcp", "https://mcp.example.com/3F2504E0-4F89-41D3-9A0C-0305E82C3301",
        "https://mcp.example.com/internationalization-and-localization/mcp", "https://mcp.example.com/Donaudampfschifffahrtsgesellschaft/mcp",
        "https://mcp.example.com/my-company-mcp-server-v2/sse", "https://mcp.example.com/myCompanyServer2024/sse", "https://mcp.example.com/customer_support_eu1_prod/sse",
        "https://mcp.example.com/gpt-4o-mini-2024-07-18/mcp", "https://mcp.example.com/ACME-support-2024-01/mcp", "https://mcp.example.com/team%20alpha%20workspace%2012/mcp",
        "https://mcp.example.com/12345678901234567890/mcp", "https://mcp.example.com/@modelcontextprotocol/server-everything2/mcp",
        "https://mcp.example.com/mcp?stream", "https://mcp.example.com/docs#part-2", "https://mcp.example.com/%zz/mcp", ""})
    void anOrdinaryAddressStays(String address) {
        assertThat(ServerAddress.withoutCredentials(address)).isEqualTo(address);
    }

    /** KEY and HEX stand for the values above, * for the marker. */
    @ParameterizedTest
    @CsvSource(delimiter = '|', value = {
        "https://mcp.example.com/s/KEY/mcp|https://mcp.example.com/s/*/mcp",
        "https://mcp.example.com/s/HEX|https://mcp.example.com/s/*",
        "https://mcp.example.com/tenant-HEX/mcp|https://mcp.example.com/*/mcp",
        "https://mcp.example.com/production-customer-support-team-KEY/mcp|https://mcp.example.com/*/mcp",
        "https://mcp.example.com/Xk3-9fLq2mZpR7tB_w/mcp|https://mcp.example.com/*/mcp",
        "https://mcp.example.com/ABCD-1234-EF56-7890/mcp|https://mcp.example.com/*/mcp",
        "https://mcp.example.com/ab12-cd34-ef56-ab78/mcp|https://mcp.example.com/*/mcp",
        "https://mcp.example.com/a8F3kd92%2DLs0qPz81/mcp|https://mcp.example.com/*/mcp",
        "https://mcp.example.com/sk-proj-abcdefghijklmnopqrstuvwxyz/mcp|https://mcp.example.com/*/mcp",
        "https://key@mcp.example.com/mcp|https://*@mcp.example.com/mcp",
        "https://me:pw@mcp.example.com:8443/mcp|https://*@mcp.example.com:8443/mcp",
        "https://mcp.example.com/mcp?a=1&b=&c=x=y&stream#t=1|https://mcp.example.com/mcp?a=*&b=&c=*&stream#t=*",
        "https://mcp.example.com/mcp?KEY|https://mcp.example.com/mcp?*",
        "localhost:3000/s/KEY/mcp|localhost:3000/s/*/mcp",
        "/KEY/mcp|/*/mcp",
        "https://me:pw@mcp.example.com:not-a-port/mcp?k=1|https://*@mcp.example.com:not-a-port/mcp?k=*"})
    void whatCanBeAKeyIsReplaced(String address, String expected) {
        String result = ServerAddress.withoutCredentials(address.replace("KEY", KEY).replace("HEX", HEX));
        assertThat(result).isEqualTo(expected.replace("*", "<redacted>"));
        assertThat(ServerAddress.withoutCredentials(result)).isEqualTo(result);
    }

    @Test
    void aLongAddressIsReadInBoundedTime() {
        String address = "https://mcp.example.com/" + "a-".repeat(50_000) + "/" + "Ab1".repeat(30_000) + "/" + "Ab".repeat(50_000) + "1?" + "x&".repeat(50_000);
        assertTimeoutPreemptively(Duration.ofSeconds(10), () -> assertThat(ServerAddress.withoutCredentials(address)).startsWith("https://mcp.example.com/"));
    }
}
