import { withoutMcpServerDetails } from "../mcpServers";

describe("withoutMcpServerDetails", () => {
  it("keeps type, name and origin of MCP servers and leaves the request as it was", () => {
    const request = {
      model: "m",
      mcp_servers: [{ type: "url", name: "crm", url: "https://user:pw@mcp.example.com:8443/s/made-up-path/sse?k=made-up-query#f", authorization_token: "made-up-token", headers: { "X-Team": "made-up-header" }, tool_configuration: { enabled: true } }],
      tools: [
        { type: "mcp", server_label: "docs", server_url: "https://docs.example.com/made-up-path", authorization: "made-up-token", headers: { "X-Team": "made-up-header" }, require_approval: "never" },
        { type: "function", name: "open", url: "https://example.com/page" },
      ],
    };
    const before = JSON.stringify(request);
    expect(withoutMcpServerDetails(request)).toEqual({
      model: "m",
      mcp_servers: [{ type: "url", name: "crm", url: "https://mcp.example.com:8443", tool_configuration: { enabled: true } }],
      tools: [
        { type: "mcp", server_label: "docs", server_url: "https://docs.example.com", require_approval: "never" },
        { type: "function", name: "open", url: "https://example.com/page" },
      ],
    });
    expect(JSON.stringify(request)).toBe(before);
  });

  it.each([
    [undefined], [null], ["text"], [[1]], [{}],
    [{ tools: null, mcp_servers: null }], [{ tools: [], mcp_servers: [] }],
    [{ url: "https://example.com/page", tools: [null, "x", { type: "function", name: "f" }] }],
  ])("returns %j as it is", request => {
    expect(withoutMcpServerDetails(request)).toBe(request);
  });

  it.each([["not an address"], ["stdio:///opt/made-up-path"], [null], [Object.create(null)]])("accepts an unusual address", url => {
    expect(withoutMcpServerDetails({ mcp_servers: [null, "x", { name: "crm", url }] })).toEqual({
      mcp_servers: [null, "x", { name: "crm", url: "[REDACTED]" }],
    });
  });
});
