import { withoutMcpCredentials } from "@traceai/fi-core";

const REPLACEMENT = "<redacted>";
/** Settings of a provider's tool that are a credential by their name, in lower case and without `_`. */
const CREDENTIALS = [
  "apikey", "apikeystring", "token", "accesstoken", "authtoken", "idtoken", "refreshtoken", "secret", "secretkey", "clientsecret",
  "credential", "credentials", "credentialsecret", "awssecretaccesskey", "privatekey", "password", "auth", "authconfig", "apiauth",
  "authorization", "domainsecrets",
];
const isCredential = (name: string) => CREDENTIALS.includes(name.replace(/_/g, "").toLowerCase());
const HAS_CREDENTIAL = new RegExp(`"(?:${CREDENTIALS.map(name => name.split("").join("_?")).join("|")})":`, "i");

function settings(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(settings);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).map(([name, field]) =>
    [name, isCredential(name) && field !== null && field !== "" ? REPLACEMENT : settings(field)]));
}

/** Serialized tool definitions, one or a list, in which nothing of a remote MCP server or of a provider's tool can be a credential. */
export function toolDefinitions(text: string): string {
  const withMcp = /"(?:type|id)":"(?:[\w-]+\.)?mcp(?:_server)?"/.test(text);
  if (!withMcp && !(/"type":"provider(?:-defined)?"/.test(text) && HAS_CREDENTIAL.test(text))) return text;
  try {
    const parsed = JSON.parse(text);
    const list = Array.isArray(parsed);
    // Only a provider's tool has settings in `args`; a tool of the application has a schema, in which such names are ordinary.
    const definitions = (list ? parsed : [parsed]).map((tool: any) => (/^provider/.test(tool?.type) && tool.args ? { ...tool, args: settings(tool.args) } : tool));
    const { tools } = withoutMcpCredentials({ tools: definitions });
    return JSON.stringify(list ? tools : tools[0]);
  } catch { return REPLACEMENT; } // Cut off by an attribute limit, so its fields cannot be told apart.
}
