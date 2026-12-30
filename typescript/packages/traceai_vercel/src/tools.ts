import { withoutMcpCredentials } from "@traceai/fi-core";

/** Serialized tool definitions, one or a list, in which nothing of a remote MCP server can be a credential. */
export function toolDefinitions(text: string): string {
  if (!/"(?:type|id)":"(?:[\w-]+\.)?mcp"/.test(text)) return text;
  try {
    const parsed = JSON.parse(text);
    const list = Array.isArray(parsed);
    const { tools } = withoutMcpCredentials({ tools: list ? parsed : [parsed] });
    return JSON.stringify(list ? tools : tools[0]);
  } catch { return "<redacted>"; } // Cut off by an attribute limit, so its fields cannot be told apart.
}
