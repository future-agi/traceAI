/**
 * The one place that decides, for a request that may carry Future AGI keys:
 *   (a) whether the destination is Future AGI bound,
 *   (b) whether the request is encrypted (TLS), and
 *   (c) whether the keys may be attached under the plaintext / opt-in / proxy rules,
 * from the target as WRITTEN and the host the transport will actually dial. The two readings must agree; where they
 * do not (a backslash, a percent-encoded backslash or an `@` that one parser reads one way and another reads another)
 * the request is refused and no key goes anywhere.
 *
 * It is also the only code that reads FI_API_KEY / FI_SECRET_KEY from the environment or writes the key-named
 * headers and metadata. It returns the FINAL outgoing set: the HTTP headers, or the gRPC Metadata with the caller's
 * metadata and headers merged, so the decision is made on what is sent and not on one input. Every attach site calls
 * it before anything is attached (see FI_KEY_ATTACH_SITES.md and fiKeyAttachPoints.test.ts).
 *
 * Refusals are FiKeyRefusal errors: a stable `code` and a message that names no value.
 */
import * as grpc from "@grpc/grpc-js";
import { diag } from "@opentelemetry/api";
import { comparableHost, endpointTarget, fiHostname, isFiEndpoint, isFiHostName, isLiteralLoopback, isLiteralPrivateHost, sameEndpointTarget, targetShape, writtenHost, type EndpointTransport } from "./fi-endpoint";
import { parseKeyPairsIntoRecord } from "@opentelemetry/core";
import { credentialSecrets } from "./privacy-runtime";
import { seedSecrets } from "./secrets";

export type FiKeyRefusalCode = "FI_HOST_MISMATCH" | "FI_EMPTY_AUTHORITY" | "FI_PLAINTEXT_FI_HOST" | "FI_PLAINTEXT_NOT_ALLOWED" | "FI_PLAINTEXT_PROXIED" | "FI_AMBIENT_KEY_HEADERS" | "FI_REDIRECT" | "FI_DISPATCHER_UNKNOWN" | "FI_PROXY_UNSUPPORTED";
const MESSAGES: Record<FiKeyRefusalCode, string> = {
  FI_HOST_MISMATCH: "The endpoint names its host in a way parsers read differently (a backslash, a percent-encoded backslash or an @ outside the host part), so no Future AGI key is sent to it. Write the endpoint as scheme://host[:port]/path.",
  FI_EMPTY_AUTHORITY: "The endpoint has an empty host (scheme followed by no host), so no Future AGI key is sent to it. Write the endpoint as scheme://host[:port]/path.",
  FI_PLAINTEXT_FI_HOST: "Future AGI keys are sent only over TLS: use an https:// endpoint for a Future AGI host.",
  FI_PLAINTEXT_NOT_ALLOWED: "Future AGI keys are sent over a plaintext channel by default only to loopback (localhost, 127.0.0.1, ::1) or to a private host: "
    + "an address in 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 or fc00::/7, written as a canonical address (four decimal octets without leading zeros, "
    + "or an IPv6 literal; another spelling of an address is refused), a single-label name, a name under .svc.cluster.local, .internal or .home.arpa, "
    + "or service.namespace.svc. For another self-hosted collector without TLS, set FI_ALLOW_INSECURE_HTTP=1 or pass allowInsecureHttp: true. "
    + "FI_ALLOW_INSECURE_HTTP=0 allows loopback only.",
  FI_PLAINTEXT_PROXIED: "A plaintext channel to a host other than loopback (a private host, or one FI_ALLOW_INSECURE_HTTP or allowInsecureHttp allows) is not used when the request would go through an HTTP or HTTPS proxy; use TLS, or send without a proxy dispatcher.",
  FI_AMBIENT_KEY_HEADERS: "OTEL_EXPORTER_OTLP_HEADERS or OTEL_EXPORTER_OTLP_TRACES_HEADERS carries a Future AGI key header or a Future AGI key value, so no exporter is created for this collector. Remove it from those variables, or send the traces to Future AGI.",
  FI_REDIRECT: "The collector answered with a redirect, which is not followed when Future AGI keys are sent; nothing further was sent.",
  FI_DISPATCHER_UNKNOWN: "Key-carrying exports and checks use the SDK's own transport, so a dispatcher option is not accepted for them. Remove the dispatcher option.",
  FI_PROXY_UNSUPPORTED: "The https proxy setting (FI_HTTPS_PROXY, the httpsProxy option, or HTTPS_PROXY under NODE_USE_ENV_PROXY=1) is not an http:// or https:// proxy URL, so no Future AGI key is sent. Use an http:// or https:// proxy URL, or remove the setting.",
};
/** The FI_PLAINTEXT_NOT_ALLOWED message when FI_ALLOW_INSECURE_HTTP=0 (strict mode) is set: the code is the same. */
const STRICT_PLAINTEXT_MESSAGE = "Future AGI keys are sent over a plaintext channel only to loopback (localhost, 127.0.0.1, ::1): FI_ALLOW_INSECURE_HTTP=0 allows loopback only, "
  + "so private hosts are refused too. For a self-hosted collector without TLS, pass allowInsecureHttp: true, or set FI_ALLOW_INSECURE_HTTP=1.";
export class FiKeyRefusal extends Error {
  readonly code: FiKeyRefusalCode;
  readonly messageVariant: "strict" | undefined;
  /** `variant` "strict" selects the strict-mode text of FI_PLAINTEXT_NOT_ALLOWED; the code does not change. */
  constructor(code: FiKeyRefusalCode, variant?: "strict") {
    super(code === "FI_PLAINTEXT_NOT_ALLOWED" && variant === "strict" ? STRICT_PLAINTEXT_MESSAGE : MESSAGES[code]);
    this.name = "FiKeyRefusal"; this.code = code; this.messageVariant = variant;
  }
}

type FIHeaders = Record<string, string>;
const KEY_NAMES = ["x-api-key", "x-secret-key"] as const;
const isKeyName = (name: string): boolean => (KEY_NAMES as readonly string[]).includes(name.toLowerCase());

/** Whether `headers` carries a complete pair: a non-empty string for each key name, any entry in any case counting. */
export function hasCompleteKeyPair(headers: unknown): boolean {
  if (typeof headers !== "object" || headers === null) return false;
  const present = (name: string): boolean => Object.entries(headers).some(([key, value]) => key.toLowerCase() === name && typeof value === "string" && value.trim() !== "");
  return present("x-api-key") && present("x-secret-key");
}

/** Whether a value is one of the Future AGI key values of the environment. */
export function isEnvKeyValue(value: unknown): boolean {
  if (typeof value !== "string" || value.trim() === "") return false;
  return Object.values(readEnvKeys(false) ?? {}).some(key => key.trim() === value.trim());
}
/**
 * Whether `headers` is key-carrying: any key header (any case), a lone one included, whatever its value. A send that names a Future AGI key
 * header is judged as one that carries keys; an application that sends such a header to its own collector sets the opt-in or uses TLS.
 */
function hasAnyKeyHeader(headers: unknown): boolean {
  if (typeof headers !== "object" || headers === null) return false;
  return Object.entries(headers).some(([key, value]) => isKeyName(key) && value !== undefined && value !== null);
}

/** The string-valued entries of a gRPC Metadata object (for secret discovery and the exporter's privacy filter). */
export function metadataStrings(metadata: unknown): FIHeaders {
  const strings: FIHeaders = {};
  try {
    const map = (metadata as { getMap?: () => Record<string, unknown> } | undefined)?.getMap?.() ?? {};
    for (const [name, value] of Object.entries(map)) if (typeof value === "string") strings[name] = value;
  } catch { /* An unreadable metadata object adds nothing. */ }
  return strings;
}
/** Every string value a gRPC Metadata carries under a Future AGI key header name, repeated values included. */
export function metadataKeyValues(metadata: unknown): string[] {
  const found: string[] = [];
  try {
    const source = metadata as { getMap?: () => Record<string, unknown>; get?: (name: string) => unknown[] } | undefined;
    for (const name of Object.keys(source?.getMap?.() ?? {})) if (isKeyName(name)) for (const value of source?.get?.(name) ?? []) if (typeof value === "string") found.push(value);
  } catch { /* An unreadable metadata object adds nothing. */ }
  return found;
}
/** Whether a gRPC Metadata carries any key header, a lone one included, whatever its value. */
function metadataHasAnyKey(metadata: grpc.Metadata): boolean {
  return KEY_NAMES.some(name => metadata.get(name).length > 0);
}
/** Every value of the caller's gRPC Metadata, repeated and binary ones included, into `target`. */
function copyMetadata(metadata: unknown, target: grpc.Metadata): void {
  try {
    const source = metadata as { getMap?: () => Record<string, unknown>; get?: (name: string) => unknown[] } | undefined;
    for (const name of Object.keys(source?.getMap?.() ?? {})) for (const value of source?.get?.(name) ?? []) target.add(name, value as string | Buffer);
  } catch { /* An unreadable metadata object adds nothing. */ }
}

/** The environment's keys, or {} for an incomplete pair (warned once per call when `warn`), or undefined when none is set. */
function readEnvKeys(warn: boolean): FIHeaders | undefined {
  const apiKey = process.env.FI_API_KEY, secretKey = process.env.FI_SECRET_KEY;
  if (apiKey?.trim() && secretKey?.trim()) return { "x-api-key": apiKey, "x-secret-key": secretKey }; // lower case for gRPC
  if (apiKey?.trim() || secretKey?.trim()) {
    if (warn) diag.warn(`Ignoring incomplete FI credentials from environment: missing ${apiKey?.trim() ? "FI_SECRET_KEY" : "FI_API_KEY"}. Supply both in the same source.`);
    return {}; // Resolved empty source: nested constructors must not warn again.
  }
  return undefined;
}

/** The headers an FI-bound exporter sends: the caller's explicit ones, with the environment's keys where the caller supplied no complete pair. */
function fiBoundHeaders(headers: FIHeaders | undefined): FIHeaders | undefined {
  if (headers === undefined) return readEnvKeys(true);
  const items = Object.entries(headers), pair = items.filter(([name]) => isKeyName(name));
  if (!pair.length) return headers; // Explicit bearer/custom/empty headers remain host-owned.
  if (hasCompleteKeyPair(headers)) return headers;
  const key = pair.find(([name]) => name.toLowerCase() === "x-api-key")?.[1], secret = pair.find(([name]) => name.toLowerCase() === "x-secret-key")?.[1];
  if (key?.trim() || secret?.trim()) diag.warn(`Ignoring incomplete FI credentials from explicit headers: missing ${key?.trim() ? "FI_SECRET_KEY" : "FI_API_KEY"}. Supply both in the same source.`);
  return { ...Object.fromEntries(items.filter(([name]) => !isKeyName(name))), ...readEnvKeys(true) };
}

// --- proxies ---------------------------------------------------------------------------------------------------

const escapeRegExp = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
/**
 * NO_PROXY matching exactly as Python's urllib.request.proxy_bypass_environment: comma-separated entries, whitespace
 * trimmed, case-insensitive, leading dots ignored, an entry matches the host itself or any subdomain of it
 * (".example.com" matches a.example.com and example.com), "*" bypasses all, an entry with a port ("host:port") matches
 * only that host and port; no CIDR. `port` is the explicit port of the request, or "" when none was written.
 */
export function matchesNoProxy(host: string, port: string, noProxy: string): boolean {
  const hostOnly = host.toLowerCase().replace(/^\[|\]$/g, ""), hostPort = port ? `${hostOnly}:${port}` : hostOnly;
  for (const raw of noProxy.split(",")) {
    const entry = raw.trim().toLowerCase();
    if (!entry) continue;
    if (entry === "*") return true;
    const pattern = new RegExp(`^(?:.+\\.)?${escapeRegExp(entry.replace(/^\.+/, ""))}$`);
    if (pattern.test(hostOnly) || pattern.test(hostPort)) return true;
  }
  return false;
}
type Env = Readonly<Record<string, string | undefined>>;
/**
 * The proxy settings the way Python's urllib.request.getproxies_environment reads them: a name ending in _proxy in any
 * case, the lower-case spelling winning, and an empty lower-case value removing the setting.
 */
export function pythonProxies(env: Env): Record<string, string> {
  const proxies: Record<string, string> = {};
  for (const [name, value] of Object.entries(env)) if (value && name.toLowerCase().endsWith("_proxy")) proxies[name.toLowerCase().slice(0, -6)] = value;
  for (const [name, value] of Object.entries(env)) if (name.endsWith("_proxy") && name === name.toLowerCase()) { if (value) proxies[name.slice(0, -6)] = value; else delete proxies[name.slice(0, -6)]; }
  return proxies;
}
/** Whether Python would send a request to `host` through a proxy: an http or all proxy is set and proxy_bypass_environment does not exempt the host. */
export function proxiedByPython(host: string, port: string, env: Env = process.env): boolean {
  const proxies = pythonProxies(env);
  if (!(proxies.http || proxies.all)) return false;
  return !matchesNoProxy(host, port, proxies.no ?? "");
}
/** Whether undici's NO_PROXY rule exempts `host` (and `port`, "" when none was written): the entries are split on commas and blanks, an entry may carry a port, a leading dot or star matches a suffix, and `*` exempts everything. */
export function undiciNoProxyExempts(host: string, port: string, noProxy: string): boolean {
  const hostname = host.toLowerCase().replace(/^\[|\]$/g, "");
  for (const raw of noProxy.split(/[,\s]/)) {
    const entry = raw.trim().toLowerCase();
    if (!entry) continue;
    if (entry === "*") return true;
    const m = /^(.*?)(?::(\d+))?$/.exec(entry);
    const name = m?.[1] ?? entry, entryPort = m?.[2];
    if (entryPort && entryPort !== (port || "80")) continue;
    if (!/^[.*]/.test(name)) { if (hostname === name || hostname.endsWith(`.${name}`)) return true; }
    else if (hostname.endsWith(name.replace(/^\*/, ""))) return true;
  }
  return false;
}
/** Whether undici's EnvHttpProxyAgent would send a request to `host` through a proxy: its own environment reading and its own NO_PROXY rule. */
export function proxiedByUndiciEnvironment(host: string, port: string, env: Env = process.env): boolean {
  const proxy = env.http_proxy || env.HTTP_PROXY;
  if (!proxy) return false;
  return !undiciNoProxyExempts(host, port, env.no_proxy || env.NO_PROXY || "");
}
const DIRECT_DISPATCHERS = new Set(["Agent", "Pool", "Client", "BalancedPool", "RoundRobinPool", "H2CClient"]);
/** The constructor name of a dispatcher, or undefined when it cannot be read without running its code. */
function dispatcherName(dispatcher: unknown): string | undefined {
  try {
    if (typeof dispatcher !== "object" || dispatcher === null) return undefined;
    const descriptor = Object.getOwnPropertyDescriptor(dispatcher, "constructor");
    if (descriptor && !("value" in descriptor)) return undefined; // an accessor: reading it would run the caller's code
    const proto = Object.getPrototypeOf(dispatcher);
    if (proto === null) return undefined;
    const name = (proto as { constructor?: { name?: unknown } }).constructor?.name;
    return typeof name === "string" && name !== "" ? name : undefined;
  } catch { return undefined; }
}
/**
 * Whether a request through `dispatcher` (a caller's, or the global one) counts as proxied: any proxy or environment-reading agent
 * (EnvHttpProxyAgent included) always does, and for a direct dispatcher Python's proxy_bypass_environment decides. A dispatcher that
 * cannot be inspected, or one this code does not know to be direct, counts as proxied.
 */
export function dispatcherProxied(dispatcher: unknown, host: string, port: string, env: Env = process.env): boolean {
  const name = dispatcherName(dispatcher);
  if (name === undefined) return true;
  // A proxy agent, and every agent that may take its proxy from the environment or from an option (EnvHttpProxyAgent), is proxied:
  // what it reads can change between its construction and a send, and an option names a proxy the environment never shows.
  if (/Proxy/.test(name)) return true;
  if (!DIRECT_DISPATCHERS.has(name)) return true;
  return proxiedByPython(host, port, env);
}
/** Whether a dispatcher may route a request through a proxy on its own: a proxy or environment-reading agent, one this code does not know to be direct, or one that cannot be inspected. */
function dispatcherReadsProxy(dispatcher: unknown): boolean {
  const name = dispatcherName(dispatcher);
  return name === undefined || /Proxy/.test(name) || !DIRECT_DISPATCHERS.has(name);
}
// --- plaintext rule --------------------------------------------------------------------------------------------

let warnedInsecure = false;
/**
 * The plaintext rule for a request that carries Future AGI keys. Over TLS anything goes (not asked). In plaintext, judged on
 * the host as written (no DNS lookup):
 *   - a Future AGI host (one trailing dot stripped) is refused, checked first, whatever the settings say;
 *   - literal loopback (localhost, 127.0.0.1, ::1) is allowed with no setting and no warning;
 *   - a private host (isPrivateHostName: 10/8, 172.16/12, 192.168/16, fc00::/7, a single-label name, a name under
 *     .svc.cluster.local, .internal or .home.arpa, or service.namespace.svc) is allowed by default;
 *   - any other host needs FI_ALLOW_INSECURE_HTTP=1 (exactly) or `allowInsecureHttp: true`.
 * FI_ALLOW_INSECURE_HTTP=0 (exactly) is strict mode: loopback only, so a private host is refused, unless `allowInsecureHttp: true`
 * is passed (the option outranks the environment). Any other value of the variable is the default. The first allowed channel to
 * a host other than loopback logs one warning per process, naming its origin and why it was allowed.
 * Nothing plaintext that carries keys goes through a proxy, loopback included: a request the SDK builds itself is
 * built with proxies off (see the callers), and a request through a dispatcher the caller supplies is refused when that
 * dispatcher would proxy it. Returns whether a host other than loopback was allowed (by default or by the opt-in).
 */
function plaintextRule(target: string, transport: EndpointTransport, allowInsecureHttp: unknown, dispatcher: unknown): boolean {
  const parsed = endpointTarget(target, transport);
  if (parsed === undefined) return false;
  const host = fiHostname(parsed.hostname), written = writtenHost(target, transport);
  if (isFiHostName(host) || (written !== undefined && isFiHostName(written))) throw new FiKeyRefusal("FI_PLAINTEXT_FI_HOST");
  const loopback = isLiteralLoopback(target, transport);
  const setting = process.env.FI_ALLOW_INSECURE_HTTP;
  const optedIn = allowInsecureHttp === true || setting === "1", strict = setting === "0";
  const privateHost = !loopback && !optedIn && !strict && isLiteralPrivateHost(target, transport);
  if (!loopback && !optedIn && !privateHost) throw new FiKeyRefusal("FI_PLAINTEXT_NOT_ALLOWED", strict ? "strict" : undefined);
  const explicitPort = transport === "http" ? (() => { try { return new URL(target.trim()).port; } catch { return ""; } })() : parsed.port;
  // Loopback is exempt from the opt-in only: a dispatcher that may read a proxy is refused for it too, while a plain agent
  // (which never proxies on its own) is direct whatever the proxy environment says.
  if (dispatcher !== undefined && (loopback ? dispatcherReadsProxy(dispatcher) : dispatcherProxied(dispatcher, parsed.hostname, explicitPort))) throw new FiKeyRefusal("FI_PLAINTEXT_PROXIED");
  if (loopback) return false;
  if (!warnedInsecure) {
    warnedInsecure = true;
    const originHost = written ?? parsed.hostname;
    const origin = `${transport === "http" ? parsed.protocol : "grpc:"}//${originHost}:${parsed.port}`;
    const reason = privateHost ? "a private host, allowed by default; set FI_ALLOW_INSECURE_HTTP=0 to refuse" : "allowed by FI_ALLOW_INSECURE_HTTP / the option";
    const message = `Sending Future AGI keys in plaintext to ${origin}: ${reason}.`;
    diag.warn(message);
    try { process.emitWarning(message, { code: "FI_KEYS_PLAINTEXT" }); } catch { /* A host warning handler may throw; the decision stands. */ }
  }
  return true;
}

/** Whether a response is a redirect (3xx): not followed when keys were sent. */
export function isRedirect(response: { status?: number; type?: string } | undefined): boolean {
  return response !== undefined && ((typeof response.status === "number" && response.status >= 300 && response.status < 400) || response.type === "opaqueredirect");
}

// --- ambient OTLP headers --------------------------------------------------------------------------------------

/** What may be said about an endpoint in a log line: its host class only, never the URL, userinfo, query or keys. */
export function hostClass(endpoint: string): string {
  try {
    if (isFiEndpoint(endpoint, "http")) return "Future AGI host";
    if (isLiteralLoopback(endpoint, "http")) return "loopback";
  } catch { /* unreadable: another host */ }
  return "other host";
}

/** The headers an OTLP exporter merges in from OTEL_EXPORTER_OTLP_HEADERS and OTEL_EXPORTER_OTLP_TRACES_HEADERS, parsed as the exporter parses them (the traces variable wins). */
function ambientOtlpHeaders(): Record<string, string> {
  return { ...parseKeyPairsIntoRecord(process.env.OTEL_EXPORTER_OTLP_HEADERS?.trim()), ...parseKeyPairsIntoRecord(process.env.OTEL_EXPORTER_OTLP_TRACES_HEADERS?.trim()) };
}
/** The values the given headers (an options object, or the strings of gRPC metadata) carry under a Future AGI key header name. */
export function fiKeyHeaderValues(...sources: Array<Record<string, unknown> | undefined>): string[] {
  const found: string[] = [];
  for (const source of sources) for (const [name, value] of Object.entries(source ?? {})) if (isKeyName(name) && typeof value === "string") found.push(value);
  return found;
}
/** The forms a value can take in an ambient header: as written, percent-decoded (the exporter decodes values), and percent-encoded. */
function valueForms(text: string): string[] {
  const forms = [text];
  try { forms.push(decodeURIComponent(text)); } catch { /* not percent-encoded text */ }
  return forms;
}
/**
 * An exporter for a collector that is not Future AGI merges the ambient OTLP headers into what it sends. Refuse (naming no
 * value) when they carry a Future AGI key header, or a Future AGI key value in any header value: `fiKeyValues` (the key values of
 * the exporter's own headers option and metadata) and FI_API_KEY / FI_SECRET_KEY from the environment. Another vendor's values,
 * and secrets that are not Future AGI keys, are that collector's own. Does nothing when no OTEL header variable is set, never reads
 * the secret registry, and skips a value that is not a string. Call it where the exporter reads them, immediately before its constructor.
 */
export function assertNoKeysInAmbientHeaders(fiKeyValues: readonly unknown[] = []): void {
  const raw = [process.env.OTEL_EXPORTER_OTLP_HEADERS, process.env.OTEL_EXPORTER_OTLP_TRACES_HEADERS].filter((text): text is string => typeof text === "string" && text.trim() !== "");
  if (raw.length === 0) return;
  const ambient = ambientOtlpHeaders();
  if (Object.keys(ambient).some(isKeyName)) throw new FiKeyRefusal("FI_AMBIENT_KEY_HEADERS");
  const keys = new Set<string>();
  for (const value of [...fiKeyValues, ...["FI_API_KEY", "FI_SECRET_KEY"].map(name => process.env[name])]) if (typeof value === "string" && value.trim().length >= 8) { keys.add(value); keys.add(value.trim()); }
  if (keys.size === 0) return;
  const haystacks = [...raw.flatMap(valueForms), ...Object.values(ambient).filter((value): value is string => typeof value === "string").flatMap(valueForms)];
  for (const key of keys) {
    const needles = [key, encodeURIComponent(key)];
    if (haystacks.some(text => needles.some(needle => text.includes(needle)))) throw new FiKeyRefusal("FI_AMBIENT_KEY_HEADERS");
  }
}

// --- the decider -----------------------------------------------------------------------------------------------

export interface FiRequest {
  /** The target the transport will dial: the exporter's endpoint / url, or the URL of a request. */
  target: string;
  /** The text the target was made from, when it was rewritten on the way (a base URL joined to a path): its shape is checked too. */
  written?: string;
  transport: EndpointTransport;
  /** The caller's explicit headers option. */
  headers?: FIHeaders;
  /** The caller's gRPC Metadata (merged with the headers into the final set). */
  metadata?: unknown;
  /** The caller's gRPC channel credentials. */
  credentials?: unknown;
  /** The `allowInsecureHttp` option: plaintext to any host that is not Future AGI. FI_ALLOW_INSECURE_HTTP=1 in the environment does the same; the option outranks FI_ALLOW_INSECURE_HTTP=0. */
  allowInsecureHttp?: unknown;
  /** The SDK's own wiring says the target is the Future AGI route (the auto package resolves its base URL). */
  declaredFi?: boolean;
  /** The endpoint the FI environment (or the default) selects; a target that names the same host and port is Future AGI bound. */
  envRoute?: string;
  /** A caller-supplied undici dispatcher or HTTP agent, when the SDK can see one. */
  dispatcher?: unknown;
}
export interface FiDecision {
  fiBound: boolean;
  /** The final outgoing set carries a Future AGI key header, a lone one included. */
  keys: boolean;
  /** The request is encrypted: https for HTTP, a secure channel for gRPC. */
  tls: boolean;
  dialedHost: string;
  /** HTTP: the headers to send (FI keys included where they go). gRPC: the headers merged into `metadata`. */
  headers: FIHeaders | undefined;
  /** gRPC only: the final metadata. */
  metadata?: grpc.Metadata;
  /** gRPC only: the credentials the caller supplied, kept as they are. */
  credentials?: grpc.ChannelCredentials;
  /** gRPC only: the credentials the SDK builds (`channelCredentials` in fi-send-guard.ts) when the caller supplied none; undefined for the exporter's own choice. */
  credentialsKind?: "tls" | "plaintext";
  /** A plaintext request that carries keys to a host that is not literal loopback was allowed: a private host by default, or any host by the opt-in. */
  plaintextOptIn: boolean;
  /** The request is plaintext and carries keys, loopback included: the SDK builds its transport with proxies off. */
  plaintextDirect: boolean;
}

/**
 * Decide a request and return its final outgoing set. Throws FiKeyRefusal, naming no value, when the keys it would
 * carry may not go to that destination.
 */
export function decideFiRequest(request: FiRequest): FiDecision {
  const { target, transport } = request;
  const shapes = [targetShape(target, transport), ...(request.written !== undefined && request.written !== target ? [targetShape(request.written, transport)] : [])];
  if (shapes.some(shape => shape.emptyAuthority)) throw new FiKeyRefusal("FI_EMPTY_AUTHORITY");
  if (shapes.some(shape => shape.fiDisagreement)) throw new FiKeyRefusal("FI_HOST_MISMATCH");
  const parsed = endpointTarget(target, transport);

  // FI binding: the host the transport dials is a Future AGI host (the written host, checked above, agrees), or the SDK's
  // own route, or the route the FI environment selects.
  const fiBound = request.declaredFi === true || (parsed !== undefined && isFiHostName(parsed.hostname))
    || (request.envRoute !== undefined && sameEndpointTarget(target, request.envRoute, transport));

  // Headers: a complete pair in the caller's metadata is as explicit as one in the headers option.
  const callerStrings = transport === "grpc" ? metadataStrings(request.metadata) : {};
  const requested = transport === "grpc" && request.headers === undefined && hasCompleteKeyPair(callerStrings)
    ? Object.fromEntries(Object.entries(callerStrings).filter(([name]) => isKeyName(name))) : request.headers;
  seedSecrets(process.env, credentialSecrets(requested ?? {})); // ignored halves remain known secrets
  const headers = fiBound ? fiBoundHeaders(requested) : requested;

  // The final outgoing set.
  let metadata: grpc.Metadata | undefined;
  if (transport === "grpc") {
    metadata = new grpc.Metadata();
    copyMetadata(request.metadata, metadata);
    for (const [name, value] of Object.entries(headers ?? {})) metadata.set(name.toLowerCase(), value);
  }
  const keys = metadata ? metadataHasAnyKey(metadata) : hasAnyKeyHeader(headers);

  // A target a second parser reads differently never carries keys.
  if (shapes.some(shape => shape.ambiguous) && (keys || hasCompleteKeyPair(readEnvKeys(false)) || isFiEndpoint(target, transport) || (request.written !== undefined && isFiEndpoint(request.written, transport)))) throw new FiKeyRefusal("FI_HOST_MISMATCH");

  if (transport === "http") {
    const tls = parsed?.protocol === "https:";
    const plaintextOptIn = keys && !tls ? plaintextRule(target, transport, request.allowInsecureHttp, request.dispatcher) : false;
    return { fiBound, keys, tls, dialedHost: parsed ? comparableHost(parsed.hostname) : "", headers, plaintextOptIn, plaintextDirect: keys && !tls };
  }

  // gRPC channel. A Future AGI host always gets TLS, whatever the scheme, the credentials or OTEL_EXPORTER_OTLP_(TRACES_)INSECURE say.
  // Caller-supplied credentials are never replaced: TLS stays TLS. Without credentials, a plaintext channel is the one the target asks for
  // (an http:// scheme, the INSECURE environment variable, or literal loopback without an https:// scheme); a plaintext channel that
  // carries keys is built with proxies off, and follows the plaintext rule (loopback, a private host by default, or the opt-in).
  const supplied = request.credentials as grpc.ChannelCredentials | undefined;
  const dialedHost = parsed ? comparableHost(parsed.hostname) : "";
  const done = (credentials: grpc.ChannelCredentials | undefined, credentialsKind: "tls" | "plaintext" | undefined, tls: boolean, plaintextOptIn = false): FiDecision => ({ fiBound, keys, tls, dialedHost, headers, metadata, credentials, credentialsKind, plaintextOptIn, plaintextDirect: keys && !tls });
  if (isFiEndpoint(target, transport)) {
    // A Future AGI host is reached over TLS only: a plaintext channel asked for is refused, not upgraded.
    const asked = request.credentials as grpc.ChannelCredentials | undefined;
    const scheme = /^([\w]{1,8}):\/\//.exec(target.trim())?.[1]?.toLowerCase();
    const insecureAsked = (process.env.OTEL_EXPORTER_OTLP_TRACES_INSECURE ?? process.env.OTEL_EXPORTER_OTLP_INSECURE)?.toLowerCase() === "true";
    if (keys && (asked !== undefined ? !asked._isSecure() : scheme === "http" || (scheme !== "https" && insecureAsked))) throw new FiKeyRefusal("FI_PLAINTEXT_FI_HOST");
    return done(undefined, "tls", true);
  }
  const loopback = isLiteralLoopback(target, transport);
  const insecureEnv = (process.env.OTEL_EXPORTER_OTLP_TRACES_INSECURE ?? process.env.OTEL_EXPORTER_OTLP_INSECURE)?.toLowerCase() === "true";
  const scheme = /^([\w]{1,8}):\/\//.exec(target.trim())?.[1]?.toLowerCase();
  const plaintext = supplied !== undefined ? !supplied._isSecure() : scheme === "https" ? false : scheme === "http" || insecureEnv || loopback;
  if (!keys) return done(supplied, supplied === undefined && plaintext && loopback ? "plaintext" : undefined, !plaintext);
  if (plaintext) {
    const optIn = plaintextRule(target, transport, request.allowInsecureHttp, request.dispatcher);
    return done(supplied, supplied === undefined ? "plaintext" : undefined, false, optIn);
  }
  return done(supplied, supplied === undefined ? "tls" : undefined, true);
}
