import { withoutMcpCredentials } from "..";

// Made-up values that look like keys.
const KEY = "a8F3kd92Ls0qPz81XvTn";
const HEX = "3f9a1bc77de204f86a5c";
const recorded = (url: unknown) => (withoutMcpCredentials({ mcp_servers: [{ url }] }) as any).mcp_servers[0].url;

describe("withoutMcpCredentials", () => {
  it("replaces the values that can be a credential and leaves the request as it was", () => {
    const request = {
      model: "m",
      mcp_servers: [{ type: "url", name: "crm", url: `https://me:pw@mcp.example.com:8443/s/${KEY}/sse?token=abc`, authorization_token: "made-up", headers: { "X-Team": "made-up", "X-Empty": 1 }, tool_configuration: { enabled: true } }],
      tools: [
        { type: "mcp", server_label: "docs", server_url: "https://docs.example.com/api/v2/github", authorization: "made-up", headers: { "X-Team": "made-up" }, require_approval: "never" },
        { type: "function", name: "open", url: `https://example.com/${KEY}`, headers: { a: "b" } },
      ],
    };
    const before = JSON.stringify(request);
    expect(withoutMcpCredentials(request)).toEqual({
      model: "m",
      mcp_servers: [{ type: "url", name: "crm", url: "https://<redacted>@mcp.example.com:8443/s/<redacted>/sse?token=<redacted>", authorization_token: "<redacted>", headers: { "X-Team": "<redacted>", "X-Empty": "<redacted>" }, tool_configuration: { enabled: true } }],
      tools: [
        { type: "mcp", server_label: "docs", server_url: "https://docs.example.com/api/v2/github", authorization: "<redacted>", headers: { "X-Team": "<redacted>" }, require_approval: "never" },
        request.tools[1],
      ],
    });
    expect(JSON.stringify(request)).toBe(before);
  });

  it.each([
    "https://mcp.example.com", "https://mcp.example.com/", "http://localhost:3000/mcp", "localhost:3000/sse", "stdio:///opt/tools/server",
    "https://mcp.example.com/api/v2/github", "https://mcp.example.com/v1.12.3/sse", "https://mcp.example.com/v2.1.0-beta.20261231/sse",
    "https://mcp.example.com/2026-12-31/mcp", "https://mcp.example.com/2026-12-31T22:00:00Z/mcp", "https://mcp.example.com/20261231T220000Z/mcp",
    "https://mcp.example.com/release-2026-12-31/mcp", "https://mcp.example.com/workspace-1234567890/mcp",
    "https://mcp.example.com/workspaces/3f2504e0-4f89-41d3-9a0c-0305e82c3301/mcp", "https://mcp.example.com/3F2504E0-4F89-41D3-9A0C-0305E82C3301",
    "https://mcp.example.com/internationalization-and-localization/mcp", "https://mcp.example.com/Donaudampfschifffahrtsgesellschaft/mcp",
    "https://mcp.example.com/my-company-mcp-server-v2/sse", "https://mcp.example.com/myCompanyServer2024/sse", "https://mcp.example.com/customer_support_eu1_prod/sse",
    "https://mcp.example.com/gpt-4o-mini-2024-07-18/mcp", "https://mcp.example.com/ACME-support-2024-01/mcp", "https://mcp.example.com/team%20alpha%20workspace%2012/mcp",
    "https://mcp.example.com/12345678901234567890/mcp", "https://mcp.example.com/@modelcontextprotocol/server-everything2/mcp", "https://mcp.example.com/mcp?stream", "https://mcp.example.com/docs#part-2",
  ])("keeps %s", url => {
    expect(recorded(url)).toBe(url);
  });

  it.each([
    [`https://mcp.example.com/s/${KEY}/mcp`, "https://mcp.example.com/s/<redacted>/mcp"],
    [`https://mcp.example.com/s/${HEX}`, "https://mcp.example.com/s/<redacted>"],
    [`https://mcp.example.com/tenant-${HEX}/mcp`, "https://mcp.example.com/<redacted>/mcp"],
    [`https://mcp.example.com/production-customer-support-team-${KEY}/mcp`, "https://mcp.example.com/<redacted>/mcp"],
    ["https://mcp.example.com/Xk3-9fLq2mZpR7tB_w/mcp", "https://mcp.example.com/<redacted>/mcp"],
    ["https://mcp.example.com/ABCD-1234-EF56-7890/mcp", "https://mcp.example.com/<redacted>/mcp"],
    ["https://mcp.example.com/ab12-cd34-ef56-ab78/mcp", "https://mcp.example.com/<redacted>/mcp"],
    ["https://mcp.example.com/a8F3kd92%2DLs0qPz81/mcp", "https://mcp.example.com/<redacted>/mcp"],
    ["https://mcp.example.com/sk-proj-abcdefghijklmnopqrstuvwxyz/mcp", "https://mcp.example.com/<redacted>/mcp"],
    ["https://key@mcp.example.com/mcp", "https://<redacted>@mcp.example.com/mcp"],
    ["https://mcp.example.com/mcp?a=1&b=&c=x=y&stream#t=1", "https://mcp.example.com/mcp?a=<redacted>&b=&c=<redacted>&stream#t=<redacted>"],
    [`https://mcp.example.com/mcp?${KEY}`, "https://mcp.example.com/mcp?<redacted>"],
    [`localhost:3000/s/${KEY}/mcp`, "localhost:3000/s/<redacted>/mcp"],
    [`/${KEY}/mcp`, "/<redacted>/mcp"],
  ])("replaces what can be a key in %s", (url, expected) => {
    expect(recorded(url)).toBe(expected);
    // What is recorded once is not changed when it is read again.
    expect(recorded(expected)).toBe(expected);
  });

  it("reads the settings of a tool of the AI SDK", () => {
    const args = { serverLabel: "docs", serverUrl: `https://mcp.example.com/${KEY}/mcp`, authorization: "made-up", headers: { "X-Team": "made-up" } };
    const other = { type: "provider", id: "openai.web_search", args: { url: `https://example.com/${KEY}` } };
    expect(withoutMcpCredentials({ tools: [{ type: "provider", id: "openai.mcp", args }, other] }).tools).toEqual([
      { type: "provider", id: "openai.mcp", args: { serverLabel: "docs", serverUrl: "https://mcp.example.com/<redacted>/mcp", authorization: "<redacted>", headers: { "X-Team": "<redacted>" } } },
      other,
    ]);
    expect(withoutMcpCredentials({ mcp_servers: [{ url: "https://mcp.example.com", authorizationToken: "made-up" }] }).mcp_servers[0].authorizationToken).toBe("<redacted>");
  });

  it.each([
    // An address that is no URL: a password with a character that has a meaning in an address.
    ["https://me:p/w@mcp.example.com/mcp", "https://<redacted>@mcp.example.com/mcp"],
    ["https://me:p#w@mcp.example.com/mcp", "https://<redacted>@mcp.example.com/mcp"],
    ["https://me:p?w@mcp.example.com/mcp?a=1", "https://<redacted>@mcp.example.com/mcp?a=<redacted>"],
    ["https://me:p/w@x@mcp.example.com/mcp", "https://<redacted>@mcp.example.com/mcp"],
    // Blanks around it.
    [" https://me:pw@mcp.example.com/mcp", "https://<redacted>@mcp.example.com/mcp"],
    [`\n\thttps://mcp.example.com/${KEY}/mcp \n`, "https://mcp.example.com/<redacted>/mcp"],
    ["  https://me:p/w@mcp.example.com/mcp", "https://<redacted>@mcp.example.com/mcp"],
    // An @ in a path is ordinary.
    ["https://mcp.example.com/@scope/server", "https://mcp.example.com/@scope/server"],
  ])("reads %j", (url, expected) => {
    expect(recorded(url)).toBe(expected);
    expect(recorded(expected)).toBe(expected);
  });

  it("reads MCP servers in a tool of Gemini, in the Interactions API and in a tool of the AI SDK for Google", () => {
    const url = `https://me:pw@mcp.example.com/${KEY}/mcp`, headers = { "X-Team": "made-up" };
    const read = { url: "https://<redacted>@mcp.example.com/<redacted>/mcp", headers: { "X-Team": "<redacted>" } };
    const declared = { functionDeclarations: [{ name: "open", parametersJsonSchema: { properties: { url: { default: url } } } }] };
    expect(withoutMcpCredentials({
      tools: [
        declared, { mcpServers: [{ name: "crm", streamableHttpTransport: { url, headers, timeout: "30s" } }] },
        { mcp_servers: [{ name: "crm", streamable_http_transport: { url, headers } }] },
        { type: "mcp_server", name: "crm", url, headers }, { type: "provider", id: "google.mcp_server", args: { name: "crm", url, headers } },
      ],
    }).tools).toEqual([
      declared, { mcpServers: [{ name: "crm", streamableHttpTransport: { ...read, timeout: "30s" } }] },
      { mcp_servers: [{ name: "crm", streamable_http_transport: read }] },
      { type: "mcp_server", name: "crm", ...read }, { type: "provider", id: "google.mcp_server", args: { name: "crm", ...read } },
    ]);
  });

  it("reads tools inside another tool and in the input", () => {
    const mcp = { type: "mcp", server_url: `https://mcp.example.com/${KEY}`, authorization: "made-up" };
    const read = { type: "mcp", server_url: "https://mcp.example.com/<redacted>", authorization: "<redacted>" };
    const message = { role: "user", content: `https://example.com/${KEY}` };
    const request = { input: [message, { type: "tool_search_output", call_id: "x", tools: [mcp] }], tools: [{ type: "namespace", name: "ns", tools: [{ type: "function", name: "f" }, mcp] }] };
    const before = JSON.stringify(request);
    expect(withoutMcpCredentials(request)).toEqual({
      input: [message, { type: "tool_search_output", call_id: "x", tools: [read] }], tools: [{ type: "namespace", name: "ns", tools: [{ type: "function", name: "f" }, read] }],
    });
    expect(JSON.stringify(request)).toBe(before);
    const reference = { reference: { type: "mcp", server_label: "crm" } };
    for (const list of ["add", "replace"]) {
      const items = [{ type: "additional_tools", role: "developer", tools: [mcp] }, { type: "configuration_update", tools: { [list]: [reference, null, { definition: mcp }], remove: [reference.reference] } }];
      expect(withoutMcpCredentials({ input: items })).toEqual({
        input: [{ type: "additional_tools", role: "developer", tools: [read] }, { type: "configuration_update", tools: { [list]: [reference, null, { definition: read }], remove: [reference.reference] } }],
      });
      expect(items[1].tools).toEqual({ [list]: [reference, null, { definition: mcp }], remove: [reference.reference] });
    }
    const circular: any = { type: "namespace" };
    circular.tools = [circular];
    expect(withoutMcpCredentials({ tools: [circular] }).tools[0]).toBe(circular);
  });

  it("returns a request as it is when nothing in it can be a credential", () => {
    const request = { input: [{ role: "user", content: "hi" }, null, "x", { type: "configuration_update", reasoning: { effort: "low" }, tools: { add: [{ definition: { type: "function", name: "f" } }], replace: null } }], mcp_servers: [{ url: "https://mcp.example.com/api/v2/github", name: "crm" }], tools: [{ type: "mcp", server_url: "https://docs.example.com/mcp" }, { type: "namespace", tools: [{ type: "function" }] }] };
    expect(withoutMcpCredentials(request)).toBe(request);
  });

  it("reads a URL object and leaves other values alone", () => {
    expect(recorded(new URL("https://me:pw@mcp.example.com/api"))).toBe("https://<redacted>@mcp.example.com/api");
    for (const url of [undefined, null, "", 1]) expect(recorded(url)).toBe(url);
    expect(withoutMcpCredentials({ mcp_servers: [null, "x", { headers: ["made-up"], authorization: "" }] })).toEqual({ mcp_servers: [null, "x", { headers: "<redacted>", authorization: "" }] });
  });

  it.each([
    [undefined], [null], ["text"], [[1]], [{}],
    [{ tools: null, mcp_servers: null }], [{ tools: [], mcp_servers: [] }],
    [{ url: "https://me:pw@example.com", tools: [null, "x", { type: "function", name: "f" }] }],
  ])("returns %j as it is", request => {
    expect(withoutMcpCredentials(request)).toBe(request);
  });

  it("reads a long address in linear time", () => {
    const start = performance.now();
    recorded(`https://mcp.example.com/${"a-".repeat(50_000)}/${"Ab1".repeat(30_000)}?${"x&".repeat(50_000)}`);
    expect(performance.now() - start).toBeLessThan(5_000);
  });
});
