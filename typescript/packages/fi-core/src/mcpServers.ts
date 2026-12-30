const isObject = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === "object" && !Array.isArray(value);

/** The address without path, query and user info, which can hold credentials. */
function origin(address: unknown): string {
  try {
    const url = new URL(String(address));
    if (url.protocol === "https:" || url.protocol === "http:") return url.origin;
  } catch { /* Not an address. */ }
  return "[REDACTED]";
}

function serverFields(server: unknown): unknown {
  if (!isObject(server)) return server;
  const { headers: _headers, authorization: _authorization, authorization_token: _token, ...fields } = server;
  for (const name of ["server_url", "url"]) if (name in fields) fields[name] = origin(fields[name]);
  return fields;
}

/**
 * A copy of a model request, for a span, in which remote MCP servers (`mcp_servers` and tools of type `mcp`)
 * keep their type, name and origin, but not the fields that can hold credentials: headers, authorization and
 * the rest of the address. A request without MCP servers is returned as it is. The request itself is not changed.
 */
export function withoutMcpServerDetails<T>(request: T): T {
  if (!isObject(request)) return request;
  const isMcpTool = (tool: unknown) => isObject(tool) && tool.type === "mcp";
  const tools = Array.isArray(request.tools) && request.tools.some(isMcpTool);
  const servers = Array.isArray(request.mcp_servers) && request.mcp_servers.length > 0;
  if (!tools && !servers) return request;
  return {
    ...(request as Record<string, unknown>),
    ...(tools ? { tools: (request.tools as unknown[]).map(tool => (isMcpTool(tool) ? serverFields(tool) : tool)) } : {}),
    ...(servers ? { mcp_servers: (request.mcp_servers as unknown[]).map(serverFields) } : {}),
  } as T;
}
