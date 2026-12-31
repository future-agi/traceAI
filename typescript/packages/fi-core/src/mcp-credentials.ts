// The same file is in @traceai/fi-core (src) and in @traceai/auto (src/wire), whose wire capture also runs on edge
// runtimes and cannot load the whole of fi-core. A test in @traceai/auto keeps the two equal.
import { isRedactionMarker, scrubText } from "./privacy-runtime";

const REPLACEMENT = "<redacted>";
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** A name of words, numbers, dates and versions, such as `my-company-mcp-server-v2`, and not a random text with separators in it. */
function readableName(part: string): boolean {
  let words = 0, other = 0;
  for (const piece of part.split(/[^A-Za-z0-9]+/)) {
    // Numbers, versions and the parts of a date with a time say nothing either way.
    if (/^(?:v?\d*|\d{2,8}T\d{2,6}Z?|\d{2,6}Z)$/i.test(piece)) continue;
    const word = /^(?:[A-Z]?[a-z]{2,}|(?=[A-Za-z]{4})[A-Z]?[a-z]+(?:[A-Z][a-z]+)*\d{0,8})$/.test(piece) && !/[bcdfghjklmnpqrstvwxz]{5}/i.test(piece);
    if (word) words += piece.length;
    else if (/^[A-Z]{1,8}$/.test(piece)) other = other || 1; // An abbreviation.
    else if (piece.length >= 8) return false;
    else other += piece.length;
  }
  return words > other || !other;
}

/** Whether a part of an address can be a key: a known shape, or 16 or more characters with a letter, a digit and 8 different characters that are no name and no UUID. */
function keyLike(part: string): boolean {
  let text = part;
  try { text = decodeURIComponent(part); } catch { /* As written. */ }
  if (isRedactionMarker(text)) return false;
  if (scrubText(text) !== text) return true;
  return text.length >= 16 && /[a-z]/i.test(text) && /\d/.test(text) && new Set(text).size >= 8 && !UUID.test(text) && !readableName(text);
}

/** The address without blanks around it. One that is no URL can have a password with `/` or `#` in it, so all of it up to the last `@` is replaced. */
function readable(address: string): string {
  const text = address.trim(), scheme = /^[a-z][a-z0-9+.-]*:[/\\]+/i.exec(text)?.[0], at = text.lastIndexOf("@");
  if (scheme === undefined || at < scheme.length) return text;
  try { new URL(text); return text; } catch { return `${scheme}${REPLACEMENT}${text.slice(at)}`; }
}

/** An address in which only what can be a credential is replaced: user name and password, query values and the parts of the path that can be a key. */
function addressWithoutCredentials(address: string): string {
  try {
    const [, scheme, authority, path, query = "", fragment = ""] = /^((?:[a-z][a-z0-9+.-]*:)?[/\\]*)([^/\\?#]*)([^?#]*)(\?[^#]*)?(#[^]*)?$/i.exec(readable(address))!;
    const parts = (text: string) => text.replace(/[^/\\]+/g, part => (keyLike(part) ? REPLACEMENT : part));
    const pairs = (text: string) => text.slice(0, 1) + text.slice(1).split("&").map(pair => {
      const [name, ...value] = pair.split("=");
      return `${keyLike(name) ? REPLACEMENT : name}${value.length ? "=" : ""}${value.join("") && REPLACEMENT}`;
    }).join("&");
    const host = authority.slice(authority.lastIndexOf("@") + 1);
    return `${scheme}${host === authority ? "" : `${REPLACEMENT}@`}${/[/\\]{2}$/.test(scheme) ? host : parts(host)}${parts(path)}${pairs(query)}${pairs(fragment)}`;
  } catch { return REPLACEMENT; }
}

function mcpServer(server: unknown): unknown {
  if (server === null || typeof server !== "object" || Array.isArray(server)) return server;
  const fields: Record<string, unknown> = { ...server };
  for (const [name, value] of Object.entries(fields)) {
    if (value === null || value === undefined || value === "") continue;
    if (name === "url" || name === "server_url" || name === "serverUrl") {
      if (typeof value === "string" || value instanceof URL) fields[name] = addressWithoutCredentials(String(value));
    } else if (name === "args" || name === "streamableHttpTransport" || name === "streamable_http_transport") {
      fields[name] = mcpServer(value);
    } else if (name === "authorization" || name === "authorization_token" || name === "authorizationToken") {
      fields[name] = REPLACEMENT;
    } else if (name === "headers") {
      fields[name] = typeof value === "object" && !Array.isArray(value) ? Object.fromEntries(Object.keys(value).map(header => [header, REPLACEMENT])) : REPLACEMENT;
    }
  }
  return Object.entries(server).some(([name, value]) => value !== fields[name]) ? fields : server;
}

/** `owner` with every item of its list `name` read by `read`, or `owner` itself when it has no such list or nothing in it changes. */
function withList<T>(owner: T, name: string, read: (item: unknown) => unknown): T {
  const list = owner !== null && typeof owner === "object" ? (owner as Record<string, unknown>)[name] : undefined;
  if (!Array.isArray(list)) return owner;
  const items = list.map(read);
  return items.some((item, i) => item !== list[i]) ? { ...owner, [name]: items } : owner;
}

function toolWithoutCredentials(tool: any, depth = 0): unknown {
  const isMcpTool = tool?.type === "mcp" || tool?.type === "mcp_server" || (typeof tool?.id === "string" && /\.mcp(?:_server)?$/.test(tool.id));
  let read = isMcpTool ? mcpServer(tool) : tool;
  for (const name of ["mcpServers", "mcp_servers"]) read = withList(read, name, mcpServer);
  return depth < 5 ? withList(read, "tools", inner => toolWithoutCredentials(inner, depth + 1)) : read;
}

/** An item of `input`: its `tools` are a list, or in a `configuration_update` the definitions in the lists `add` and `replace`. */
function inputItem(item: unknown): unknown {
  const read = withList(item, "tools", tool => toolWithoutCredentials(tool)), update = (read as { tools?: unknown } | null | undefined)?.tools;
  const entry = (given: any) => {
    const definition = toolWithoutCredentials(given?.definition);
    return definition === given?.definition ? given : { ...given, definition };
  };
  const tools = withList(withList(update, "add", entry), "replace", entry);
  return tools === update ? read : { ...(read as object), tools };
}

/**
 * A copy of a model request, for a span, in which nothing of a remote MCP server can be a credential: `mcp_servers`,
 * tools of type `mcp`, tools of the AI SDK such as `openai.mcp`, which have their settings in `args`, and `mcpServers`
 * in a tool of Gemini. Such tools are also read inside another tool and in the items of `input`. The address of the
 * server and the names of its headers stay. A request without MCP servers is returned as it is. The request itself is
 * not changed.
 */
export function withoutMcpCredentials<T>(request: T): T {
  const read = withList(withList(request, "tools", tool => toolWithoutCredentials(tool)), "mcp_servers", mcpServer);
  return withList(read, "input", inputItem);
}
