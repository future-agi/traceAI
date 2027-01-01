package traceaianthropic

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

// Made-up values that look like keys.
const (
	mixedKey = "a8F3kd92Ls0qPz81XvTn"
	hexKey   = "3f9a1bc77de204f86a5c"
)

func TestAddressOfAnMCPServer(t *testing.T) {
	for _, address := range []string{
		"https://mcp.example.com", "https://mcp.example.com/", "http://localhost:3000/mcp", "localhost:3000/sse", "stdio:///opt/tools/server",
		"https://mcp.example.com/api/v2/github", "https://mcp.example.com/v1.12.3/sse", "https://mcp.example.com/v2.1.0-beta.20261231/sse",
		"https://mcp.example.com/2026-12-31/mcp", "https://mcp.example.com/2026-12-31T22:00:00Z/mcp", "https://mcp.example.com/20261231T220000Z/mcp",
		"https://mcp.example.com/release-2026-12-31/mcp", "https://mcp.example.com/workspace-1234567890/mcp",
		"https://mcp.example.com/workspaces/3f2504e0-4f89-41d3-9a0c-0305e82c3301/mcp", "https://mcp.example.com/3F2504E0-4F89-41D3-9A0C-0305E82C3301",
		"https://mcp.example.com/internationalization-and-localization/mcp", "https://mcp.example.com/Donaudampfschifffahrtsgesellschaft/mcp",
		"https://mcp.example.com/my-company-mcp-server-v2/sse", "https://mcp.example.com/myCompanyServer2024/sse", "https://mcp.example.com/customer_support_eu1_prod/sse",
		"https://mcp.example.com/gpt-4o-mini-2024-07-18/mcp", "https://mcp.example.com/ACME-support-2024-01/mcp", "https://mcp.example.com/team%20alpha%20workspace%2012/mcp",
		"https://mcp.example.com/12345678901234567890/mcp", "https://mcp.example.com/@modelcontextprotocol/server-everything2/mcp",
		"https://mcp.example.com/mcp?stream", "https://mcp.example.com/docs#part-2", "",
	} {
		if got := redactAddress(address); got != address {
			t.Errorf("%s was changed to %s", address, got)
		}
	}
	for _, tc := range [][2]string{
		{"https://mcp.example.com/s/" + mixedKey + "/mcp", "https://mcp.example.com/s/#/mcp"},
		{"https://mcp.example.com/s/" + hexKey, "https://mcp.example.com/s/#"},
		{"https://mcp.example.com/tenant-" + hexKey + "/mcp", "https://mcp.example.com/#/mcp"},
		{"https://mcp.example.com/production-customer-support-team-" + mixedKey + "/mcp", "https://mcp.example.com/#/mcp"},
		{"https://mcp.example.com/Xk3-9fLq2mZpR7tB_w/mcp", "https://mcp.example.com/#/mcp"},
		{"https://mcp.example.com/ABCD-1234-EF56-7890/mcp", "https://mcp.example.com/#/mcp"},
		{"https://mcp.example.com/ab12-cd34-ef56-ab78/mcp", "https://mcp.example.com/#/mcp"},
		{"https://mcp.example.com/a8F3kd92%2DLs0qPz81/mcp", "https://mcp.example.com/#/mcp"},
		{"https://mcp.example.com/sk-proj-abcdefghijklmnopqrstuvwxyz/mcp", "https://mcp.example.com/#/mcp"},
		{"https://key@mcp.example.com/mcp", "https://#@mcp.example.com/mcp"},
		{"https://me:pw@mcp.example.com:8443/mcp", "https://#@mcp.example.com:8443/mcp"},
		{"https://mcp.example.com/mcp?a=1&b=&c=x=y&stream#t=1", "https://mcp.example.com/mcp?a=#&b=&c=#&stream" + "#t=#"},
		{"https://mcp.example.com/mcp?" + mixedKey, "https://mcp.example.com/mcp?#"},
		{"localhost:3000/s/" + mixedKey + "/mcp", "localhost:3000/s/#/mcp"},
		{"/" + mixedKey + "/mcp", "/#/mcp"},
		{"https://me:pw@mcp.example.com:not-a-port/mcp?k=1", "https://#@mcp.example.com:not-a-port/mcp?k=#"},
	} {
		// "#" stands for the marker, except where a fragment starts.
		want := strings.ReplaceAll(tc[1], "#", redactedValue)
		want = strings.Replace(want, redactedValue+"t=", "#t=", 1)
		if got := redactAddress(tc[0]); got != want {
			t.Errorf("%s: got %s, want %s", tc[0], got, want)
		} else if again := redactAddress(got); again != got {
			t.Errorf("%s changed to %s when it was read again", got, again)
		}
	}
	start := time.Now()
	redactAddress("https://mcp.example.com/" + strings.Repeat("a-", 50_000) + "/" + strings.Repeat("Ab1", 30_000) + "?" + strings.Repeat("x&", 50_000))
	if took := time.Since(start); took > 5*time.Second {
		t.Errorf("a long address took %s", took)
	}
}

func TestSettingsOfARequest(t *testing.T) {
	for _, tc := range []struct{ name, body, want string }{
		{"MCP server", `{"mcp_servers":[{"type":"url","name":"crm","url":"https://me:pw@mcp.example.com/s/` + mixedKey + `/sse?k=abc","authorization_token":"made-up","headers":{"X-Team":"made-up","X-Count":1,"X-Empty":""},"tool_configuration":{"enabled":true}}]}`,
			`{"mcp_servers":[{"authorization_token":"#","headers":{"X-Count":"#","X-Empty":"","X-Team":"#"},"name":"crm","tool_configuration":{"enabled":true},"type":"url","url":"https://#@mcp.example.com/s/#/sse?k=#"}]}`},
		{"MCP tool", `{"tools":[{"type":"mcp","server_url":"https://mcp.example.com/mcp?k=abc","serverUrl":"https://mcp.example.com/mcp?k=abc","authorization":{"scheme":"made-up"},"authorizationToken":"made-up"}]}`,
			`{"tools":[{"authorization":"#","authorizationToken":"#","serverUrl":"https://mcp.example.com/mcp?k=#","server_url":"https://mcp.example.com/mcp?k=#","type":"mcp"}]}`},
		{"extra fields", `{"api_key":"made-up","extra_headers":{"X-Team":"made-up"},"extra_query":{"team":"made-up"},"headers":["made-up"]}`,
			`{"api_key":"#","extra_headers":{"X-Team":"#"},"extra_query":{"team":"#"},"headers":"#"}`},
		{"only the tools", `[{"type":"mcp","headers":{"X-Team":"made-up"}},{"name":"f","headers":{"X-Team":"text"}}]`,
			`[{"headers":{"X-Team":"#"},"type":"mcp"},{"headers":{"X-Team":"text"},"name":"f"}]`},
	} {
		if got, want := sanitizeInputValue([]byte(tc.body), TraceConfig{}), strings.ReplaceAll(tc.want, "#", redactedValue); got != want {
			t.Errorf("%s:\n got %s\nwant %s", tc.name, got, want)
		}
	}
	// Recorded byte for byte: empty values, content, schemas and other tools.
	for _, body := range []string{
		`{"mcp_servers":[{"url":"https://mcp.example.com/api/v2/github","headers":{},"authorization_token":null,"authorization":""}],"extra_headers":{}}`,
		`{"output_config":{"format":{"type":"json_schema","schema":{"type":"object","properties":{"headers":{"type":"object","description":"d"},"password":{"type":"string"}}}}}}`,
		`{"tools":[{"name":"http","input_schema":{"type":"object","properties":{"headers":{"type":"object"}}},"input_examples":[{"url":"https://example.com/?k=1","headers":{"Accept":"text/html"},"password":"typed"}]}]}`,
		`{"messages":[{"role":"user","content":[{"type":"tool_result","content":"x","headers":{"a":"b"}}]}],"system":"password"}`,
		`{"tools":[{"type":"web_fetch","name":"open","url":"https://example.com/` + mixedKey + `","headers":{"a":"b"}}]}`,
	} {
		if !json.Valid([]byte(body)) {
			t.Fatalf("not JSON: %s", body)
		}
		if got := sanitizeInputValue([]byte(body), TraceConfig{}); got != body {
			t.Errorf("changed:\n got %s\nwant %s", got, body)
		}
	}
}
