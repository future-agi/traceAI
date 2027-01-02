import { randomBytes, randomUUID } from "node:crypto";
import { dirname } from "node:path";
import { lstat, rmdir } from "node:fs/promises";
import {
  approvedTracesUrl,
  canonicalAgent,
  controlPaths,
  deliveryStatePath,
  environmentCredentialsOnly,
  selectSetupProfile,
  configPaths,
  credentialPair,
  DEFAULT_ENDPOINT,
  destinationId,
  endpoint,
  endpointFromBase,
  readSettings,
  readStore,
  resolveConfig,
  type AgentSettings,
  type Credentials,
  type CredentialStore,
  type Manifest,
  type ResolveOptions,
  type ResolvedConfig,
} from "./config.js";
import {
  contentHash,
  readJson,
  readProtected,
  removeProtected,
  restoreJsonEntry,
  updateJson,
  ensurePrivateDirectory,
} from "./files.js";
import { readSwitch } from "./switches.js";
import { validateCredentials, type DeliveryResult } from "./validation.js";

export interface FinisherStatus {
  pending: {
    turn: string;
    startedAt: string;
    deadline: string;
    recoverable: boolean;
  }[];
  last?: { turn: string; result: string; finishedAt: string };
}
export interface AdapterInspection {
  finisher?: FinisherStatus;
  registered: boolean;
  pendingTurns?: number;
  recovery?: string;
  activated?: boolean;
  hostVersion?: string;
  trust?: "required" | "confirmed" | "unknown";
  detail?: string;
  issues?: string[];
  duplicate?: boolean;
  /** Version of our own plugin that the host has installed. */
  pluginVersion?: string;
}
/** True for our own plugin of this release or of an older one that npm's caret range also accepts. */
export function compatiblePlugin(installed: unknown, current: string): boolean {
  if (installed === current) return true;
  const pattern = /^(\d+)\.(\d+)\.(\d+)$/;
  const [older, newer] = [String(installed), current].map((version) =>
    pattern.exec(version)?.slice(1).map(Number),
  );
  if (!older || !newer || older[0] !== newer[0]) return false;
  if (newer[0] === 0 && older[1] !== newer[1]) return false;
  return (older[1] - newer[1] || older[2] - newer[2]) <= 0;
}
export interface AdapterContext {
  config: ResolvedConfig;
  scope: "user" | "project";
  projectDir?: string;
}
/** Host installers own host-specific configuration. Core never edits arbitrary host settings. */
export interface CoreAdapter {
  id: string;
  version: string;
  requiresWorker?: boolean;
  diagnostics?: Readonly<Record<string, string>>;
  setupErrors?: Readonly<Record<string, string>>;
  /** Texts for failures that setup keeps reporting as INSTALLATION_FAILED. */
  reasons?: Readonly<Record<string, string>>;
  detect(
    context: AdapterContext,
  ): Promise<{ supported: boolean; version?: string; reason?: string }>;
  install(context: AdapterContext): Promise<AdapterInspection>;
  update?(context: AdapterContext): Promise<AdapterInspection>;
  inspect(context: AdapterContext): Promise<AdapterInspection>;
  uninstall(context: AdapterContext): Promise<AdapterInspection>;
  uninstallUnconfigured?(options: ResolveOptions): Promise<AdapterInspection>;
  /** Offline host-owned settings reconciliation after the shared enable/disable fence. */
  onEnabledChange?(options: ResolveOptions, enabled: boolean): Promise<void>;
  runUnconfigured?(args: string[], projectDir?: string): Promise<number>;
  run?(context: AdapterContext, args: string[]): Promise<number>;
}
export interface SetupOptions extends ResolveOptions {
  projectName?: string;
  baseUrl?: string;
  otlpEndpoint?: string;
  captureContent?: boolean;
  scope?: "user" | "project";
  configureOnly?: boolean;
  credentials?: Credentials;
  /** Explicit local dialog approval; never accepted from a project file. */
  approveDestination?: boolean;
  adapter?: CoreAdapter;
}
export interface AdapterDiagnostic {
  code: string;
  action: string;
}
const knownDiagnostics: Readonly<Record<string, string>> = {
  NATIVE_TRACING_CONFLICT:
    "Disable conflicting native tracing in the host settings and launching environment, then retry. Existing settings were not changed.",
  INVALID_HOST_HOOKS:
    "The host hooks structure is unsupported; correct it before retrying.",
  RUNTIME_MISSING_OR_CHANGED:
    "Restore the Node.js installation and update the owned hook runtime.",
  DUPLICATE_REGISTRATION:
    "Remove the duplicate tracing registration before retrying.",
  NODE_INTERPRETER_MISSING:
    "Restore the Node.js installation and update this integration.",
  UNKNOWN_HOOK_SHAPE: "Update the integration for this host hook schema.",
  HOOK_RUNTIME_MISSING: "Run update to restore the owned hook runtime.",
  HOOK_RUNTIME_CHANGED:
    "Review the runtime changes and run update to repair the integration.",
};
/** Added to a failed installation; its general code stays the same. */
const settingsReasons: Readonly<Record<string, string>> = {
  UNSAFE_DIRECTORY:
    "A folder on the path of the settings is a symbolic link or not a folder. Use a real folder, then run setup again.",
  UNSAFE_DIRECTORY_MODE:
    "Other users can write to a folder on the path of the settings. Remove that permission, then run setup again.",
  UNSAFE_FILE:
    "A settings file is a link, is too large (over 64 KiB), or other users have access to it. Use a smaller regular file that only you can write, then run setup again.",
  UNSAFE_FILE_OWNER:
    "A settings file belongs to another user. Make it yours, then run setup again.",
  INVALID_CONFIG_JSON:
    "A settings file is not valid JSON. Correct it, then run setup again.",
};
function adapterDiagnostics(
  adapter: CoreAdapter | undefined,
  ...codes: unknown[]
): AdapterDiagnostic[] {
  const allowed = {
    ...knownDiagnostics,
    ...adapter?.setupErrors,
    ...adapter?.diagnostics,
  };
  return [...new Set(codes)].flatMap((code) =>
    typeof code === "string" &&
    /^[A-Z][A-Z0-9_]{0,80}$/.test(code) &&
    Object.hasOwn(allowed, code)
      ? [{ code, action: allowed[code] }]
      : [],
  );
}
/** Every rejected host names its reason, also when the adapter has no text for it. */
function unsupportedHost(
  adapter: CoreAdapter,
  reason: string | undefined,
): AdapterDiagnostic[] {
  const known = adapterDiagnostics(adapter, reason);
  if (known.length || !reason || !/^[A-Z][A-Z0-9_]{0,80}$/.test(reason))
    return known;
  const step = reason.endsWith("_NOT_FOUND")
    ? "Install the agent and make sure its command is on PATH"
    : /VERSION|_OR_NEWER_/.test(reason)
      ? "Install a supported version of the agent"
      : "Check the requirements in the README of this integration";
  return [{ code: reason, action: `${step}, then run setup again.` }];
}
function installationReason(
  adapter: CoreAdapter | undefined,
  error: unknown,
): AdapterDiagnostic[] {
  const { code, message } = (error ?? {}) as NodeJS.ErrnoException;
  // Protected files are opened without following links, which fails with ELOOP.
  const reason = code === "ELOOP" ? "UNSAFE_FILE" : (message ?? "");
  const texts = { ...settingsReasons, ...adapter?.reasons };
  return Object.hasOwn(texts, reason)
    ? [{ code: reason, action: texts[reason] }]
    : [];
}
const inspectionCodes = new Set(
  "AUGMENT_REGISTRATION_NEEDS_ATTENTION CLOUD_ENVIRONMENT_NOT_PREPARED CURSOR_IDE_SHARED_HOOKS_RETAINED DEVIN_SIGN_IN_AND_NATIVE_PLUGIN_TRUST_REQUIRED DEVIN_SIGN_IN_TRUST_OR_POLICY_REQUIRED ENABLE_PLUGIN_IN_AGY EXISTING_PLUGIN_REQUIRES_MANUAL_UPDATE_OR_ENABLE GUI_ACTIVATION_NOT_QUALIFIED HOOK_MODIFIED_PRESERVED HOOK_REMOVED_SHARED_PROFILE_RETAINED INSTALLED_CONTENT_MISMATCH KIRO_IDE_PROJECT_DIRECTORY_REQUIRED NATIVE_PLUGIN_NOT_VERIFIED NATIVE_SOURCE_VERIFICATION_REQUIRED_BEFORE_REMOVAL NODE_INTERPRETER_MISSING NOT_INSTALLED NOT_OWNED_OR_CHANGED_REMOVE_WITH_OMP NOT_OWNED_REMOVE_WITH_PI NOT_REGISTERED NO_OWNED_GUI_REGISTRATION NO_OWNED_REGISTRATION OWNERSHIP_CHANGED_NOT_REMOVED OWNERSHIP_REVIEW_REQUIRED PLUGIN_MODIFIED PROFILE_RETAINED PROJECT_HOOKS_MISSING PROJECT_PLUGIN_INSTALL_UNQUALIFIED REGISTRATION_CHANGED REMOVE_DUPLICATE_FUTUREAGI_HOOKS REMOVE_LEGACY_FUTUREAGI_HOOKS RUNTIME_MODIFIED_OR_OUTDATED SETUP_REQUIRED UNEXPECTED_INSTALL_LOCATION UNINSTALLED UNOWNED_PLUGIN_CONFLICT UNOWNED_PLUGIN_PRESERVED USER_PLUGIN_REQUIRED_USE_PROJECT_CONFIG_OVERRIDE USE_USER_HOOKS_AND_PROJECT_CONFIG_OVERRIDE".split(
    " ",
  ),
);
function safeInspection(
  adapter: CoreAdapter | undefined,
  inspection: AdapterInspection,
): AdapterInspection {
  const allowed = adapterDiagnostics(adapter, inspection.detail);
  const detail =
    allowed.length || inspectionCodes.has(inspection.detail ?? "")
      ? inspection.detail
      : undefined;
  return { ...inspection, detail };
}
export interface SetupResult {
  configured: boolean;
  registered: boolean;
  code: string;
  validation: DeliveryResult;
  restartRequired?: boolean;
  trust?: AdapterInspection["trust"];
  detail?: string;
  diagnostics?: AdapterDiagnostic[];
  inspection?: AdapterInspection;
  /** Compatibility alias for adapters that call this registration. */
  registration?: AdapterInspection;
}
const emptyManifest = (): Manifest => ({
  schemaVersion: 1,
  disabled: {},
  registrations: {},
});
/** All legacy setup preview APIs share the same scope-aware defaults. */
export async function setupBaseline(options: SetupOptions) {
  const selected = await selectSetupProfile(options);
  return { ...selected, old: selected.saved };
}
export async function readSetupDefaults(options: SetupOptions) {
  return { ...(await setupBaseline(options)), repositoryProfileTrusted: true };
}
export async function setupDefaults(options: SetupOptions) {
  const selected = await setupBaseline(options);
  return {
    ...selected,
    profile: selected.old,
    projectName:
      selected.existing.projectName ??
      selected.old?.projectName ??
      "coding-agents",
    captureContent:
      selected.existing.captureContent !== false &&
      selected.old?.captureContent !== false,
  };
}
export async function setup(options: SetupOptions): Promise<SetupResult> {
  options = { ...options, agent: canonicalAgent(options.agent) };
  const { paths, existing, old, project } = await setupBaseline(options);
  const env = options.env ?? process.env;
  const environmentOnly = environmentCredentialsOnly(options.agent);
  if (environmentOnly && (options.scope !== "project" || !paths.project))
    throw new Error("CLOUD_PROJECT_SCOPE_REQUIRED");
  const creds = environmentOnly
    ? credentialPair(env)
    : (options.credentials ??
      credentialPair(env) ??
      (old ? { apiKey: old.apiKey, secretKey: old.secretKey } : undefined));
  if (!creds)
    return {
      configured: false,
      registered: false,
      code: "CREDENTIALS_REQUIRED",
      validation: { code: "UNVERIFIED" },
    };
  const projectName =
    options.projectName ??
    env.FI_PROJECT_NAME ??
    existing?.projectName ??
    old?.projectName ??
    "coding-agents";
  const url = options.otlpEndpoint
    ? endpoint(options.otlpEndpoint)
    : options.baseUrl
      ? endpointFromBase(options.baseUrl)
      : env.FI_OTLP_ENDPOINT
        ? endpoint(env.FI_OTLP_ENDPOINT)
        : env.FI_BASE_URL
          ? endpointFromBase(env.FI_BASE_URL)
          : (old?.endpoint ?? DEFAULT_ENDPOINT);
  if (environmentOnly) {
    const destination = env.FI_OTLP_ENDPOINT
      ? endpoint(env.FI_OTLP_ENDPOINT)
      : (approvedTracesUrl(env, url) ??
        (env.FI_BASE_URL
          ? endpointFromBase(env.FI_BASE_URL)
          : DEFAULT_ENDPOINT));
    if (url !== destination) throw new Error("CLOUD_DESTINATION_ENV_REQUIRED");
  }
  if (
    !projectName ||
    projectName.length > 256 ||
    /[\x00-\x1f]/.test(projectName)
  )
    throw new Error("INVALID_PROJECT_NAME");
  if (
    old &&
    !options.credentials &&
    !credentialPair(env) &&
    (url !== old.endpoint || projectName !== old.projectName) &&
    !options.approveDestination
  )
    throw new Error("DESTINATION_APPROVAL_REQUIRED");
  const explicitTransport = !!(
    options.otlpEndpoint ||
    options.baseUrl ||
    env.FI_OTLP_ENDPOINT ||
    env.FI_BASE_URL
  );
  const explicitProject =
    options.projectName !== undefined || env.FI_PROJECT_NAME !== undefined;
  if (
    !options.approveDestination &&
    !environmentOnly &&
    project &&
    ((project.transport &&
      !explicitTransport &&
      (project.transport.endpoint
        ? endpoint(project.transport.endpoint)
        : project.transport.baseUrl
          ? endpointFromBase(project.transport.baseUrl)
          : url) !== old?.endpoint) ||
      (project.projectName &&
        !explicitProject &&
        project.projectName !== old?.projectName))
  )
    throw new Error("DESTINATION_APPROVAL_REQUIRED");
  const requestedCapture =
    readSwitch(env.FI_AGENT_CAPTURE_CONTENT) ??
    (options.agent === "hermes"
      ? readSwitch(env.FI_HERMES_CAPTURE_CONTENT)
      : undefined);
  const captureContent =
    options.captureContent ??
    requestedCapture ??
    existing?.captureContent ??
    old?.captureContent ??
    true;
  const validation = await validateCredentials({
    endpoint: url,
    projectName,
    credentials: creds,
  });
  if (validation.code !== "ACCEPTED")
    return {
      configured: false,
      registered: false,
      code: validation.code,
      validation,
    };
  const profileId =
    destinationId(url, projectName) +
    (paths.hostBinding ? `-h${paths.hostBinding}` : "") +
    (options.scope === "project"
      ? `-${paths.projectBinding!.slice(0, 16)}`
      : "");
  await ensurePrivateDirectory(paths.configDir);
  if (!environmentOnly)
    await updateJson<CredentialStore>(paths.credentials, (previous) => {
      const next = previous ?? { schemaVersion: 1, profiles: {} };
      if (next.schemaVersion !== 1 || !next.profiles)
        throw new Error("INVALID_CREDENTIAL_STORE");
      const previousProfile = next.profiles[profileId];
      return {
        ...next,
        defaultProfile: next.defaultProfile ?? profileId,
        profiles: {
          ...next.profiles,
          [profileId]: {
            ...creds,
            endpoint: url,
            projectName,
            validatedAt: validation.acceptedAt!,
            captureContent,
            ...(paths.hostBinding ? { hostBinding: paths.hostBinding } : {}),
            identityKey:
              previousProfile?.identityKey ?? randomBytes(32).toString("hex"),
            userId: previousProfile?.userId ?? randomUUID(),
            ...(options.scope === "project"
              ? { projectBinding: paths.projectBinding }
              : {}),
          },
        },
      };
    });
  const target = options.scope === "project" ? paths.project! : paths.user;
  const config: AgentSettings = {
    schemaVersion: 1,
    enabled: true,
    ...(environmentOnly ? {} : { profile: profileId }),
    projectName,
    captureContent,
    transport: { endpoint: url },
  };
  const previousText = await readProtected(target, false);
  const previousCloudPolicy = environmentOnly
    ? await readProtected(paths.user, false)
    : undefined;
  const createdDirectories: string[] = [];
  for (const file of environmentOnly ? [target, paths.user] : [target]) {
    for (
      let directory = dirname(file);
      dirname(directory) !== directory;
      directory = dirname(directory)
    ) {
      const exists = await lstat(directory).then(
        () => true,
        (error: NodeJS.ErrnoException) => {
          if (error.code === "ENOENT") return false;
          throw error;
        },
      );
      if (exists) break;
      createdDirectories.push(directory);
    }
  }
  const sharedSettings = target.endsWith("/.futureagi/agents.json");
  let entryOwnership: {
    hash: string;
    previousHash?: string;
    previous?: AgentSettings;
  } | undefined;
  if (sharedSettings)
    await updateJson<Record<string, AgentSettings>>(
      target,
      (old) => {
        const entry = { ...old?.[options.agent], ...config };
        entryOwnership = {
          hash: contentHash(JSON.stringify(entry)),
          previousHash: old?.[options.agent] === undefined
            ? undefined : contentHash(JSON.stringify(old[options.agent])),
          previous: old?.[options.agent],
        };
        return { ...old, [options.agent]: entry };
      },
      false,
    );
  else
    await updateJson<AgentSettings>(
      target,
      (old) => ({ ...old, ...config }),
      false,
    );
  if (environmentOnly)
    await updateJson<AgentSettings>(paths.user, () => ({
      schemaVersion: 1,
      captureContent,
      projectName,
      transport: { endpoint: url },
    }));
  const targetHash = contentHash((await readProtected(target, false))!);
  const cloudPolicyHash = environmentOnly
    ? contentHash((await readProtected(paths.user, false))!)
    : undefined;
  // Setup is an explicit enable action, but FI_AGENT_ENABLED=false still overrides it.
  await updateJson<Manifest>(paths.manifest, (m) => ({
    ...(m ?? emptyManifest()),
    disabled: { ...m?.disabled, [options.agent]: false },
    // Reconfiguration fences every pending snapshot, including same-route privacy changes.
    generations: {
      ...m?.generations,
      [options.agent]: (m?.generations?.[options.agent] ?? 0) + 1,
    },
    registrations: {
      ...m?.registrations,
      [options.agent]: {
        version:
          options.adapter?.version ??
          m?.registrations?.[options.agent]?.version ??
          "unregistered",
        scope: options.scope ?? "user",
        status: "CONFIGURED_NOT_REGISTERED",
        ownership: {
          ...m?.registrations?.[options.agent]?.ownership,
          ...(!sharedSettings && (previousText === undefined ||
          m?.registrations?.[options.agent]?.ownership?.[target])
            ? { [target]: targetHash }
            : {}),
          ...(cloudPolicyHash &&
          (previousCloudPolicy === undefined ||
            m?.registrations?.[options.agent]?.ownership?.[paths.user])
            ? { [paths.user]: cloudPolicyHash }
            : {}),
        },
        settingsOwnership: {
          ...m?.registrations?.[options.agent]?.settingsOwnership,
          ...(entryOwnership ? { [target]: {
            hash: entryOwnership.hash,
            // Repeated setup may merge manual fields. Only retain the original
            // restoration snapshot if the entry still matches our last write.
            // Otherwise the pre-setup entry (including user edits) must survive.
            previous: entryOwnership.previousHash !== undefined &&
              m?.registrations?.[options.agent]?.settingsOwnership?.[target]?.hash === entryOwnership.previousHash
              ? m?.registrations?.[options.agent]?.settingsOwnership?.[target]?.previous
              : entryOwnership.previous,
          } } : {}),
        },
        createdDirectories: [
          ...new Set([
            ...(m?.registrations?.[options.agent]?.createdDirectories ?? []),
            ...createdDirectories,
          ]),
        ],
      },
    },
  }));
  if (options.configureOnly)
    return {
      configured: true,
      registered: false,
      code: "CONFIGURED_NOT_REGISTERED",
      validation,
    };
  if (!options.adapter || canonicalAgent(options.adapter.id) !== options.agent)
    return {
      configured: true,
      registered: false,
      code: "ADAPTER_NOT_AVAILABLE",
      validation,
    };
  const resolved = await resolveConfig(options);
  const context: AdapterContext = {
    config: resolved,
    scope: options.scope ?? "user",
    projectDir: options.projectDir,
  };
  try {
    const detected = await options.adapter.detect(context);
    if (!detected.supported)
      return {
        configured: true,
        registered: false,
        code: "UNSUPPORTED_HOST_VERSION",
        diagnostics: unsupportedHost(options.adapter, detected.reason),
        inspection: safeInspection(options.adapter, {
          registered: false,
          hostVersion: detected.version,
          detail: detected.reason,
        }),
        validation,
      };
    // Managed hook/native workers are a distinct release gate, not the held preview daemon.
    if (options.adapter.requiresWorker)
      return {
        configured: true,
        registered: false,
        code: "MANAGED_WORKER_NOT_QUALIFIED",
        validation,
      };
    const installation = safeInspection(
      options.adapter,
      await options.adapter.install(context),
    );
    const observed = installation.registered
      ? safeInspection(options.adapter, await options.adapter.inspect(context))
      : installation;
    const registered =
      installation.registered && observed.registered && !observed.duplicate;
    await updateJson<Manifest>(paths.manifest, (m) => ({
      ...(m ?? emptyManifest()),
      registrations: {
        ...m?.registrations,
        [options.agent]: {
          ...m?.registrations?.[options.agent],
          version: options.adapter!.version,
          scope: context.scope,
          status: registered ? "REGISTERED" : "NOT_REGISTERED",
        },
      },
    }));
    return {
      configured: true,
      registered,
      code:
        observed.trust === "required"
          ? "TRUST_REQUIRED"
          : registered
            ? "REGISTERED"
            : "NOT_REGISTERED",
      validation,
      restartRequired: observed.activated !== true,
      trust: observed.trust,
      detail: observed.detail,
      inspection: observed,
      registration: observed,
      diagnostics: adapterDiagnostics(
        options.adapter,
        installation.detail,
        observed.detail,
      ),
    };
  } catch (error) {
    const known = adapterDiagnostics(
      options.adapter,
      error instanceof Error ? error.message : undefined,
    );
    const diagnostics = known.length
      ? known
      : installationReason(options.adapter, error);
    return {
      configured: true,
      registered: false,
      code: known[0]?.code ?? "INSTALLATION_FAILED",
      detail: diagnostics[0]?.action,
      diagnostics,
      validation,
    };
  }
}
export async function disable(options: ResolveOptions): Promise<void> {
  options = { ...options, agent: canonicalAgent(options.agent) };
  const paths = controlPaths(options);
  // Fence first. No profile lookup, credentials, registration or network needed.
  await updateJson<Manifest>(paths.manifest, (m) => ({
    ...(m ?? emptyManifest()),
    disabled: { ...m?.disabled, [options.agent]: true },
    generations: {
      ...m?.generations,
      [options.agent]: (m?.generations?.[options.agent] ?? 0) + 1,
    },
  }));
}
export async function enable(options: ResolveOptions): Promise<void> {
  options = { ...options, agent: canonicalAgent(options.agent) };
  const config = await resolveConfig(options);
  if (!config.destinationApproved || !config.credentials)
    throw new Error("SETUP_REQUIRED");
  await updateJson<Manifest>(config.paths.manifest, (m) => ({
    ...(m ?? emptyManifest()),
    disabled: { ...m?.disabled, [options.agent]: false },
  }));
}
export interface DeliveryState {
  pending: number;
  exported: number;
  dropped: number;
  lastAcceptedAt?: string;
  lastError?: string;
  /** Spans lost since the last turn that arrived without a loss, and when the last of them was lost. */
  lastDropped?: number;
  lastDroppedAt?: string;
  activatedAt?: string;
  binding?: string;
}
const lossReasons: Readonly<Record<string, string>> = {
  PARTIAL_REJECTION:
    "Future AGI refused them. Check that this integration and the server are up to date.",
  AUTH_REJECTED: "The API keys were refused. Run setup again with valid keys.",
  RATE_LIMITED: "Future AGI limited the number of requests.",
  TOO_LARGE: "They were too large.",
  TRANSPORT_AMBIGUOUS: "Future AGI could not be reached.",
};
function lossText(delivery: Pick<DeliveryState, "lastDropped" | "lastDroppedAt" | "lastError">): string {
  return [
    `Spans not delivered: ${delivery.lastDropped}, the last at ${delivery.lastDroppedAt}.`,
    lossReasons[delivery.lastError ?? ""],
    "This notice ends when a new turn is delivered.",
  ]
    .filter(Boolean)
    .join(" ");
}
export interface AgentStatus {
  agent: string;
  pendingTurns?: number;
  registrationDetail?: string;
  adapterDetail?: string;
  detail?: string;
  recovery?: string;
  diagnostics: AdapterDiagnostic[];
  enabled: boolean;
  destination: string;
  projectName: string;
  privacy: string;
  provenance: Record<string, string>;
  credentials: "present" | "missing";
  credentialCheck: string;
  validatedAt?: string;
  registration: string;
  activation: string;
  trust: string;
  adapterVersion?: string;
  /** Set while the host runs an older, still compatible version of our plugin. */
  update?: string;
  hostVersion?: string;
  finisher?: FinisherStatus;
  productReadback: "unverified";
  productUrl?: string;
  delivery: Omit<DeliveryState, "pending"> & { pending: number | null };
  issues: string[];
  exitCode: number;
}
export async function inspectStatus(
  options: ResolveOptions & { check?: boolean; adapter?: CoreAdapter },
): Promise<AgentStatus> {
  const config = await resolveConfig(options),
    manifest = await readJson<Manifest>(config.paths.manifest);
  const saved = manifest?.registrations?.[config.agent];
  const recorded = await readJson<DeliveryState>(deliveryStatePath(config));
  const delivery = (recorded &&
  (!config.deliveryBinding || recorded.binding === config.deliveryBinding)
    ? recorded
    : undefined) ?? { pending: 0, exported: 0, dropped: 0 };
  let inspection: AdapterInspection | undefined;
  let diagnostics: AdapterDiagnostic[] = [];
  if (options.adapter) {
    try {
      inspection = await options.adapter.inspect({
        config,
        scope: saved?.scope ?? "user",
        projectDir: options.projectDir,
      });
      inspection = safeInspection(options.adapter, inspection);
      diagnostics = adapterDiagnostics(options.adapter, inspection.detail);
    } catch (error) {
      diagnostics = adapterDiagnostics(
        options.adapter,
        error instanceof Error ? error.message : undefined,
      );
      /* Unknown, never connected by inference. */
    }
  }
  let check = config.validatedAt ? "previously-accepted" : "unverified";
  if (options.check && config.credentials && config.destinationApproved)
    check = (
      await validateCredentials({
        endpoint: config.endpoint,
        projectName: config.projectName,
        credentials: config.credentials,
      })
    ).code;
  const registration = inspection
    ? inspection.registered && !inspection.duplicate
      ? "REGISTERED"
      : "NOT_REGISTERED"
    : saved &&
        !["NOT_REGISTERED", "CONFIGURED_NOT_REGISTERED"].includes(saved.status)
      ? "UNVERIFIED_REGISTRATION"
      : "NOT_REGISTERED";
  const issues = [
    ...config.issues,
    ...(inspection?.issues ?? []),
    ...diagnostics.map((d) => d.code),
  ];
  if (inspection?.pendingTurns) issues.push("PENDING_TURNS");
  const activated =
    !!delivery.activatedAt ||
    (options.agent !== "hermes" && inspection?.activated === true);
  if (registration !== "REGISTERED") issues.push(registration);
  if (!config.enabled) issues.push("DISABLED");
  if (inspection?.duplicate) issues.push("DUPLICATE_REGISTRATION");
  if (!activated) issues.push("ACTIVATION_NOT_OBSERVED");
  if (delivery.lastError) {
    const code = `EXPORT_${delivery.lastError}`;
    issues.push(code);
    if (delivery.lastDroppedAt)
      diagnostics.push({ code, action: lossText(delivery) });
  }
  if (inspection?.trust === "required") issues.push("TRUST_REQUIRED");
  if (options.check && check !== "ACCEPTED")
    issues.push("CREDENTIAL_CHECK_NOT_ACCEPTED");
  return {
    agent: options.agent,
    enabled: config.enabled,
    destination: config.endpoint,
    projectName: config.projectName,
    privacy: config.captureContent ? "content-on-by-default" : "structure-only",
    provenance: config.provenance,
    credentials: config.credentials ? "present" : "missing",
    credentialCheck: check,
    validatedAt: config.validatedAt,
    registration,
    activation: activated ? "OBSERVED" : "NOT_OBSERVED",
    registrationDetail: inspection?.detail,
    adapterDetail: inspection?.detail,
    detail: inspection?.detail,
    recovery: inspection?.recovery,
    pendingTurns: inspection?.pendingTurns,
    diagnostics,
    trust: inspection?.trust ?? "unknown",
    adapterVersion: inspection?.pluginVersion ?? saved?.version,
    update:
      registration === "REGISTERED" &&
      inspection?.pluginVersion &&
      inspection.pluginVersion !== options.adapter?.version
        ? `Version ${options.adapter?.version} is available, run fi-agent update ${options.agent}`
        : undefined,
    hostVersion: inspection?.hostVersion,
    finisher: inspection?.finisher,
    productReadback: "unverified",
    delivery: { ...delivery, pending: null },
    issues,
    exitCode: issues.length ? 2 : 0,
  };
}
/** Ownership-aware registration reconciliation; adapter supplies syntax-preserving host edits. */
export async function reconcileRegistration<T>(
  path: string,
  edit: (current: T | undefined) => T,
): Promise<void> {
  await updateJson(path, edit);
}

/** Fence first, then remove only unchanged files and directories created by this setup. */
export async function uninstall(
  options: ResolveOptions & { adapter?: CoreAdapter },
): Promise<AdapterInspection> {
  options = { ...options, agent: canonicalAgent(options.agent) };
  await disable(options);
  const paths = await configPaths(options);
  const manifest = await readJson<Manifest>(paths.manifest);
  const registration = manifest?.registrations?.[options.agent];
  let result: AdapterInspection = { registered: false };
  if (options.adapter) {
    let config: ResolvedConfig | undefined;
    try {
      config = await resolveConfig(options);
    } catch (error) {
      if (!options.adapter.uninstallUnconfigured) throw error;
    }
    result = config
      ? await options.adapter.uninstall({
          config,
          scope: registration?.scope ?? "user",
          projectDir: options.projectDir,
        })
      : await options.adapter.uninstallUnconfigured!(options);
  }
  if (result.registered) return result;
  const allowedDirectories = new Set<string>();
  for (const file of [paths.user, paths.project]) {
    if (!file) continue;
    for (
      let directory = dirname(file);
      dirname(directory) !== directory;
      directory = dirname(directory)
    )
      allowedDirectories.add(directory);
  }
  for (const [path, hash] of Object.entries(registration?.ownership ?? {})) {
    // A manifest cannot authorize deleting arbitrary host files or credentials.
    if (path !== paths.user && path !== paths.project) continue;
    // Legacy whole-file ownership is not authority over another agent's settings.
    if (path.endsWith("/.futureagi/agents.json")) continue;
    await removeProtected(path, hash, false);
  }
  for (const [path, entry] of Object.entries(registration?.settingsOwnership ?? {})) {
    if (path !== paths.project || !path.endsWith("/.futureagi/agents.json")) continue;
    await restoreJsonEntry(path, options.agent, entry.hash, entry.previous);
  }
  for (const directory of [...(registration?.createdDirectories ?? [])].sort(
    (a, b) => b.length - a.length,
  )) {
    if (allowedDirectories.has(directory))
      await rmdir(directory).catch(() => {});
  }
  await updateJson<Manifest>(paths.manifest, (old) => {
    const next = old ?? emptyManifest();
    const registrations = { ...next.registrations };
    delete registrations[options.agent];
    return { ...next, registrations };
  });
  return result;
}
