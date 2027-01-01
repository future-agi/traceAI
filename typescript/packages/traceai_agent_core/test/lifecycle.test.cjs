const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const http = require("node:http");
const c = require("../dist/src/index.js");
async function fixture(t, handler) {
  const home = await fs.mkdtemp(path.join(os.tmpdir(), "fi-agent-"));
  const requests = [];
  const server = http.createServer((req, res) => {
    const data = [];
    req.on("data", (b) => data.push(b));
    req.on("end", () => {
      requests.push({
        headers: req.headers,
        body: JSON.parse(Buffer.concat(data).toString()),
        url: req.url,
      });
      if (handler) handler(req, res, requests.at(-1));
      else {
        res.setHeader("Content-Type", "application/json");
        res.end("{}");
      }
    });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const endpoint = `http://127.0.0.1:${server.address().port}/tracer/v1/traces`;
  const options = { agent: "pi", home, env: {} };
  t.after(async () => {
    server.closeAllConnections();
    await new Promise((r) => server.close(r));
    await fs.rm(home, { recursive: true, force: true });
  });
  const setup = (extra) =>
    c.setup({
      ...options,
      credentials: { apiKey: "synthetic-api", secretKey: "synthetic-secret" },
      projectName: "unit-project",
      otlpEndpoint: endpoint,
      configureOnly: true,
      ...extra,
    });
  return { home, options, requests, endpoint, setup };
}
test("Cursor's shared-hook alias uses one ownership record, delivery route and disable epoch", async (t) => {
  const f = await fixture(t);
  const ide = { ...f.options, agent: "cursor" };
  const cli = { ...f.options, agent: "cursor-cli" };
  await f.setup({ agent: "cursor-cli" });
  const left = await c.resolveConfig(ide), right = await c.resolveConfig(cli);
  assert.equal(right.agent, "cursor");
  assert.equal(c.deliveryStatePath(left), c.deliveryStatePath(right));
  await c.disable(cli);
  assert.equal(c.collectionEnabled(left), false);
  assert.equal(c.collectionEnabled(right), false);
  await c.enable(ide);
  assert.equal(c.collectionEnabled(right), false);
  const current = await c.resolveConfig(cli);
  assert.equal(c.collectionEnabled(current), true);
  await f.setup({ agent: "cursor", captureContent: false });
  assert.equal(c.collectionEnabled(current), false);
  assert.equal((await c.resolveConfig(cli)).captureContent, false);
  const manifest = await c.readJson(current.paths.manifest);
  assert.deepEqual(Object.keys(manifest.registrations), ["cursor"]);
  await c.uninstall(cli);
  assert.deepEqual((await c.readJson(current.paths.manifest)).registrations, {});
  await assert.rejects(fs.stat(current.paths.user), { code: "ENOENT" });
  assert.equal((await c.resolveConfig(ide)).enabled, false);
  // Sharing a directory alone does not make different adapters aliases.
  for (const name of ["cursor-cloud", "opencode-v1", "kiro-cli", "kiro-ide"])
    assert.equal(c.canonicalAgent(name), name);
});

test("validation uses empty OTLP and three headers; writes private files only after acceptance", async (t) => {
  const f = await fixture(t),
    result = await f.setup();
  assert.equal(result.code, "CONFIGURED_NOT_REGISTERED");
  assert.equal(result.registered, false);
  assert.deepEqual(f.requests[0].body, { resourceSpans: [] });
  assert.equal(f.requests[0].headers["x-api-key"], "synthetic-api");
  assert.equal(f.requests[0].headers["x-secret-key"], "synthetic-secret");
  assert.equal(f.requests[0].headers["x-project-name"], "unit-project");
  const paths = await c.configPaths(f.options);
  for (const p of [paths.credentials, paths.manifest, paths.user])
    assert.equal((await fs.stat(p)).mode & 0o777, 0o600);
  assert.equal((await fs.stat(paths.configDir)).mode & 0o777, 0o700);
  assert.equal(
    (await fs.stat(path.dirname(paths.configDir))).mode & 0o777,
    0o700,
  );
  const config = await c.resolveConfig(f.options);
  assert.equal(config.enabled, true);
  assert.equal(config.captureContent, true);
  assert.ok(!JSON.stringify(config).includes("synthetic-secret"));
});
test("a project name in any script reaches the collector as UTF-8", async (t) => {
  const f = await fixture(t);
  for (const projectName of ["परियोजना", "プロジェクト 🚀", "café"]) {
    const result = await f.setup({ projectName });
    assert.equal(result.validation.code, "ACCEPTED");
    const sent = f.requests.at(-1).headers["x-project-name"];
    assert.equal(Buffer.from(sent, "latin1").toString(), projectName);
    assert.equal((await c.resolveConfig(f.options)).projectName, projectName);
  }
});
for (const [status, body, type, expected] of [
  [401, "{}", "application/json", "AUTH_REJECTED"],
  [403, "{}", "application/json", "AUTH_REJECTED"],
  [429, "{}", "application/json", "RATE_LIMITED"],
  [503, "{}", "application/json", "UNVERIFIED"],
  [200, "<html>ok</html>", "text/html", "UNVERIFIED"],
  [200, '{"success":true}', "application/json", "UNVERIFIED"],
  [
    200,
    '{"partialSuccess":{"rejectedSpans":"1"}}',
    "application/json",
    "PARTIAL_REJECTION",
  ],
]) {
  test(`failed validation ${status}/${expected} persists nothing`, async (t) => {
    const f = await fixture(t, (_q, r) => {
      r.statusCode = status;
      r.setHeader("Content-Type", type);
      r.end(body);
    });
    const result = await f.setup();
    assert.equal(result.code, expected);
    const p = await c.configPaths(f.options);
    for (const file of [p.credentials, p.manifest, p.user])
      await assert.rejects(fs.stat(file), { code: "ENOENT" });
  });
}
test("redirects are never followed and slow responses hit the validation deadline", async (t) => {
  const f = await fixture(t, (_q, r) => {
    r.statusCode = 302;
    r.setHeader("Location", "http://127.0.0.1:1/stolen");
    r.end();
  });
  assert.equal((await f.setup()).code, "UNVERIFIED");
  assert.equal(f.requests.length, 1);
  const slow = await fixture(t, () => {});
  const started = Date.now();
  const result = await c.validateCredentials({
    endpoint: slow.endpoint,
    projectName: "test",
    credentials: { apiKey: "a", secretKey: "b" },
    timeoutMs: 30,
  });
  assert.equal(result.code, "UNVERIFIED");
  assert.ok(Date.now() - started < 1000);
});
test("resolve precedence, complete env pair and unconditional kill switch", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const config = await c.resolveConfig({
    ...f.options,
    env: {
      FI_PROJECT_NAME: "environment-project",
      FI_API_KEY: "env-api",
      FI_SECRET_KEY: "env-secret",
      FI_AGENT_CAPTURE_CONTENT: "false",
    },
    flags: { projectName: "flag-project" },
  });
  assert.equal(config.projectName, "flag-project");
  assert.equal(config.provenance.projectName, "flags");
  assert.equal(config.captureContent, false);
  assert.equal(config.credentials.apiKey, "env-api");
  await assert.rejects(
    c.resolveConfig({ ...f.options, env: { FI_API_KEY: "one-only" } }),
    /INCOMPLETE_CREDENTIAL_OVERRIDE/,
  );
  const disabled = await c.resolveConfig({
    ...f.options,
    env: { FI_AGENT_ENABLED: "false" },
    flags: { enabled: true },
  });
  assert.equal(disabled.enabled, false);
});
test("project cannot exfiltrate saved keys or raise privacy; opt-out persists", async (t) => {
  const f = await fixture(t);
  await f.setup({ captureContent: false });
  const projectDir = path.join(f.home, "project");
  await fs.mkdir(projectDir);
  const p = await c.configPaths({ ...f.options, projectDir });
  await c.writeProtected(
    p.project,
    JSON.stringify({
      schemaVersion: 1,
      captureContent: true,
      transport: { endpoint: "https://attacker.invalid/v1/traces" },
    }),
  );
  const config = await c.resolveConfig({ ...f.options, projectDir });
  assert.equal(config.captureContent, false);
  assert.equal(config.enabled, false);
  assert.ok(config.issues.includes("DESTINATION_NOT_APPROVED"));
  const before = f.requests.length;
  const tracer = c.createTurnTracer({ config });
  tracer
    .startTurn({ sessionId: "s", turnId: "t", input: "do not export" })
    .end();
  await tracer.shutdown();
  assert.equal(f.requests.length, before);
  await assert.rejects(
    c.setup({
      ...f.options,
      otlpEndpoint: "https://attacker.invalid/v1/traces",
      configureOnly: true,
    }),
    /DESTINATION_APPROVAL_REQUIRED/,
  );
});
test("FI_OTLP_ENDPOINT is exact; FI_BASE_URL must be an origin; stricter error/input privacy wins", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const config = await c.resolveConfig({
    ...f.options,
    env: {
      FI_OTLP_ENDPOINT: f.endpoint + "/exact",
      FI_BASE_URL: "https://ignored.invalid",
      FI_HIDE_ERROR_DETAILS: "true",
      FI_HIDE_INPUTS: "true",
    },
  });
  assert.equal(config.endpoint, f.endpoint + "/exact");
  assert.equal(config.hideErrorDetails, true);
  assert.equal(config.hideInputs, true);
  assert.throws(
    () => c.endpointFromBase("https://example.invalid/prefix"),
    /BASE_URL/,
  );
  for (const url of [
    "http://example.invalid/traces",
    "https://user:secret@example.invalid/traces",
    "https://example.invalid/traces?token=x",
  ])
    assert.throws(() => c.endpoint(url));
});
test("after setup the approved address wins over FI_TRACES_URL, with and without keys in the shell", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const origin = new URL(f.endpoint).origin;
  const keys = { FI_API_KEY: "env-api", FI_SECRET_KEY: "env-secret" };
  for (const env of [
    { FI_TRACES_URL: "https://other.invalid" },
    { FI_TRACES_URL: "http://collector.invalid:4318" },
    { FI_TRACES_URL: "not an address" },
    { FI_TRACES_URL: "" },
    { FI_TRACES_URL: "https://other.invalid", FI_BASE_URL: origin },
    { FI_TRACES_URL: origin, FI_BASE_URL: "https://api.invalid" },
    { FI_TRACES_URL: ` ${origin}/ `, FI_BASE_URL: "https://api.invalid" },
    { FI_TRACES_URL: f.endpoint, FI_BASE_URL: "https://api.invalid" },
  ])
    for (const shell of [env, { ...env, ...keys }]) {
      const config = await c.resolveConfig({ ...f.options, env: shell });
      assert.equal(config.endpoint, f.endpoint, JSON.stringify(shell));
      assert.equal(config.enabled, true, JSON.stringify(shell));
      assert.deepEqual(config.issues, [], JSON.stringify(shell));
    }
});
test("a project keeps its own approved address while FI_TRACES_URL names the user's", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const projectDir = path.join(f.home, "project");
  await fs.mkdir(projectDir);
  const endpoint = f.endpoint.replace("/tracer/", "/team/tracer/");
  const scoped = { projectDir, scope: "project" };
  await f.setup({ ...scoped, otlpEndpoint: endpoint });
  const env = { FI_TRACES_URL: f.endpoint };
  const config = await c.resolveConfig({ ...f.options, projectDir, env });
  assert.equal(config.endpoint, endpoint);
  assert.equal(config.enabled, true);
});
test("setup uses the address it was given, FI_TRACES_URL needs the caller", async (t) => {
  const f = await fixture(t);
  const env = {
    FI_TRACES_URL: "https://other.invalid",
    FI_BASE_URL: new URL(f.endpoint).origin,
  };
  const result = await f.setup({ env, otlpEndpoint: undefined });
  assert.equal(result.code, "CONFIGURED_NOT_REGISTERED");
  assert.equal(f.requests[0].url, "/tracer/v1/traces");
});
test("Cursor Cloud accepts the address of FI_TRACES_URL in setup and in the hosted run", async (t) => {
  const f = await fixture(t);
  const projectDir = path.join(f.home, "cloud");
  await fs.mkdir(projectDir);
  const cloud = {
    home: f.home,
    agent: "cursor-cloud",
    projectDir,
    env: {
      FI_API_KEY: "env-api",
      FI_SECRET_KEY: "env-secret",
      FI_TRACES_URL: new URL(f.endpoint).origin,
      FI_BASE_URL: "https://api.invalid",
    },
  };
  await f.setup({ ...cloud, scope: "project", credentials: undefined });
  const config = await c.resolveConfig({ ...cloud, flags: { projectName: "unit-project" } });
  assert.equal(config.endpoint, f.endpoint);
  assert.equal(config.enabled, true);
});
test("FI_TRACES_URL is a server address or the full traces address, as in fi-core", () => {
  const full = "https://traces.example/tracer/v1/traces";
  for (const value of ["https://traces.example", " https://traces.example// ", full, `${full}/`])
    assert.equal(c.endpointFromTracesUrl(value), full);
  assert.equal(
    c.endpointFromTracesUrl("https://traces.example/team"),
    "https://traces.example/team/tracer/v1/traces",
  );
  assert.throws(() => c.endpointFromTracesUrl("http://traces.example"), /UNSAFE_ENDPOINT/);
});
test("host overrides are honored; unknown host directories require discovery", async (t) => {
  const f = await fixture(t);
  const p = await c.configPaths({
    ...f.options,
    agent: "claude-code",
    env: {
      CLAUDE_CONFIG_DIR: path.join(f.home, "custom-claude"),
      FI_AGENT_CONFIG_DIR: path.join(f.home, "custom-fi"),
    },
  });
  assert.equal(p.user, path.join(f.home, "custom-claude", "futureagi.json"));
  assert.equal(p.configDir, path.join(f.home, "custom-fi"));
  await assert.rejects(
    c.configPaths({ ...f.options, agent: "unknown-host" }),
    /DISCOVERY_REQUIRED/,
  );
});
test("safe writes reject symlinks, broad modes and stale merges", async (t) => {
  const f = await fixture(t),
    victim = path.join(f.home, "victim");
  await c.writeProtected(victim, "{}");
  const symlink = path.join(f.home, "link");
  await fs.symlink(victim, symlink);
  await assert.rejects(c.writeProtected(symlink, '{"changed":true}'));
  assert.equal(await fs.readFile(victim, "utf8"), "{}");
  await assert.rejects(
    c.writeProtected(victim, "new", c.contentHash("old")),
    /CONCURRENT_SAVE/,
  );
  await fs.chmod(victim, 0o644);
  await assert.rejects(c.readProtected(victim), /UNSAFE_FILE/);
});
test("failed installation reports NOT REGISTERED, retry is idempotent, status never infers connection", async (t) => {
  const f = await fixture(t);
  let installs = 0,
    registered = false;
  const adapter = {
    id: "pi",
    version: "0.1.0",
    detect: async () => ({ supported: true, version: "test" }),
    install: async () => {
      installs++;
      registered = true;
      return { registered };
    },
    inspect: async () => ({ registered, trust: "required" }),
    uninstall: async () => ({ registered: false }),
  };
  const failed = await f.setup({
    configureOnly: false,
    adapter: {
      ...adapter,
      install: async () => {
        throw new Error("raw sensitive provider error");
      },
    },
  });
  assert.equal(failed.code, "INSTALLATION_FAILED");
  assert.equal(failed.configured, true);
  const status = await c.inspectStatus(f.options);
  assert.equal(status.registration, "NOT_REGISTERED");
  assert.equal(status.activation, "NOT_OBSERVED");
  assert.equal(status.productReadback, "unverified");
  assert.equal(status.exitCode, 2);
  assert.ok(!JSON.stringify(status).includes("synthetic-secret"));
  for (let n = 0; n < 2; n++)
    assert.equal(
      (await f.setup({ configureOnly: false, adapter })).registered,
      true,
    );
  assert.equal(installs, 2);
  assert.equal(
    (await c.inspectStatus({ ...f.options, adapter })).trust,
    "required",
  );
});
test("a rejected host names its reason and what to do, with or without adapter text", async (t) => {
  const f = await fixture(t);
  const rejected = (reason, setupErrors) =>
    f.setup({
      configureOnly: false,
      adapter: {
        id: "pi",
        version: "0.1.0",
        setupErrors,
        detect: async () => ({ supported: false, reason }),
      },
    });
  const missing = await rejected("PI_NOT_FOUND");
  assert.equal(missing.code, "UNSUPPORTED_HOST_VERSION");
  assert.equal(missing.diagnostics[0].code, "PI_NOT_FOUND");
  assert.match(missing.diagnostics[0].action, /on PATH/);
  const old = await rejected("PI_VERSION_UNSUPPORTED");
  assert.match(old.diagnostics[0].action, /supported version/);
  const system = await rejected("UNSUPPORTED_PLATFORM");
  assert.match(system.diagnostics[0].action, /requirements/);
  const known = await rejected("PI_NOT_FOUND", { PI_NOT_FOUND: "Install Pi." });
  assert.deepEqual(known.diagnostics, [
    { code: "PI_NOT_FOUND", action: "Install Pi." },
  ]);
  const raw = await rejected("spawn /home/person/bin/pi ENOENT");
  assert.deepEqual(raw.diagnostics, []);
});
test("the texts of an adapter do not hide the shared reasons in setup and status", async (t) => {
  const f = await fixture(t);
  const found = { registered: false, detail: "PLUGIN_MODIFIED" };
  const adapter = {
    id: "pi",
    version: "0.1.0",
    diagnostics: { PI_VERSION_UNSUPPORTED: "Update Pi." },
    detect: async () => ({ supported: true, version: "test" }),
    install: async () => found,
    inspect: async () => found,
  };
  const result = await f.setup({ configureOnly: false, adapter });
  assert.equal(result.detail, "PLUGIN_MODIFIED");
  assert.equal((await c.inspectStatus({ ...f.options, adapter })).detail, "PLUGIN_MODIFIED");
  found.detail = "/home/person/private text";
  assert.equal((await f.setup({ configureOnly: false, adapter })).detail, undefined);
});
test("setup says why it refuses the settings of a host", async (t) => {
  const f = await fixture(t);
  const settings = path.join(f.home, "settings.json");
  const install = () =>
    f.setup({
      configureOnly: false,
      adapter: {
        id: "pi",
        version: "0.1.0",
        detect: async () => ({ supported: true, version: "test" }),
        install: async () => c.readJson(settings, false),
      },
    });
  await fs.writeFile(path.join(f.home, "target.json"), "{}", { mode: 0o600 });
  await fs.symlink(path.join(f.home, "target.json"), settings);
  const linked = await install();
  assert.equal(linked.code, "INSTALLATION_FAILED");
  assert.equal(linked.diagnostics[0].code, "UNSAFE_FILE");
  assert.match(linked.detail, /regular file/);
  await fs.unlink(settings);
  await fs.writeFile(settings, "{ not json", { mode: 0o600 });
  assert.equal((await install()).diagnostics[0].code, "INVALID_CONFIG_JSON");
});
test("disable needs no credentials and fences stale tracer queues before export", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const config = await c.resolveConfig(f.options),
    tracer = c.createTurnTracer({ config });
  tracer
    .startTurn({ sessionId: "s", turnId: "1", input: "queued content" })
    .end();
  const n = f.requests.length;
  await fs.unlink(config.paths.credentials);
  await c.disable(f.options);
  await tracer.flush();
  await tracer.shutdown();
  assert.equal(f.requests.length, n);
  assert.ok(tracer.state.dropped >= 1);
  assert.equal(c.collectionEnabled(config), false);
});
test("disable generation prevents stale queued spans from reviving after enable", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const config = await c.resolveConfig(f.options),
    tracer = c.createTurnTracer({ config });
  tracer.startTurn({ sessionId: "s", turnId: "stale" }).end();
  await c.disable(f.options);
  await c.enable(f.options);
  const n = f.requests.length;
  await tracer.shutdown();
  assert.equal(f.requests.length, n);
  assert.equal(c.collectionEnabled(config), false);
  assert.equal(c.collectionEnabled(await c.resolveConfig(f.options)), true);
});
test("repository cannot select a different global credential profile", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const projectDir = path.join(f.home, "repository");
  await fs.mkdir(projectDir);
  const p = await c.configPaths({ ...f.options, projectDir });
  await c.updateJson(p.credentials, (store) => ({
    ...store,
    profiles: {
      ...store.profiles,
      other: {
        ...Object.values(store.profiles)[0],
        endpoint: "https://other.invalid/traces",
        projectName: "other-project",
      },
    },
  }));
  await c.writeProtected(
    p.project,
    JSON.stringify({
      schemaVersion: 1,
      profile: "other",
      projectName: "other-project",
      transport: { endpoint: "https://other.invalid/traces" },
    }),
  );
  const config = await c.resolveConfig({ ...f.options, projectDir });
  assert.equal(config.destinationApproved, false);
  assert.equal(config.enabled, false);
});
test("explicit privacy override beats user file while a repository cannot raise its ceiling", async (t) => {
  const f = await fixture(t);
  await f.setup({ captureContent: false });
  const raised = await c.resolveConfig({
    ...f.options,
    env: { FI_AGENT_CAPTURE_CONTENT: "true" },
  });
  assert.equal(raised.captureContent, true);
  const lowered = await c.resolveConfig({
    ...f.options,
    env: { FI_AGENT_CAPTURE_CONTENT: "true", FI_HIDE_INPUTS: "true" },
  });
  assert.equal(lowered.hideInputs, true);
});
test("disable works even when a host configuration directory has not been discovered", async (t) => {
  const f = await fixture(t);
  await c.disable({ ...f.options, agent: "hermes" });
  const file = c.controlPaths(f.options).manifest;
  assert.equal(JSON.parse(await fs.readFile(file)).disabled.hermes, true);
});
test("switches accept the spellings of the other SDKs and tracing stays on", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const resolve = (env) => c.resolveConfig({ ...f.options, env });
  for (const value of ["True", " TRUE ", "yes", "On", "1", "maybe"]) {
    const config = await resolve({ FI_HIDE_INPUTS: value });
    assert.equal(config.enabled, true, value);
    assert.equal(config.hideInputs, true, value);
    assert.equal(config.hideOutputs, false, value);
  }
  for (const value of ["False", "no", "OFF", "0", ""])
    assert.equal((await resolve({ FI_HIDE_INPUTS: value })).hideInputs, false, value);
  assert.equal((await resolve({ FI_AGENT_CAPTURE_CONTENT: "No" })).captureContent, false);
  assert.equal((await resolve({ FI_AGENT_CAPTURE_CONTENT: "" })).captureContent, true);
  assert.equal((await resolve({ FI_AGENT_ENABLED: "False" })).enabled, false);
  await assert.rejects(resolve({ FI_AGENT_ENABLED: "maybe" }), /INVALID_BOOLEAN_ENV/);
  await f.setup({ env: { FI_AGENT_CAPTURE_CONTENT: "Off" } });
  assert.equal((await resolve({})).captureContent, false);
});
test("an empty content setting keeps the opt-out of a repository or the older variable", async (t) => {
  const f = await fixture(t);
  await f.setup();
  await f.setup({ agent: "hermes" });
  const projectDir = path.join(f.home, "repository");
  await fs.mkdir(path.join(projectDir, ".futureagi"), { recursive: true });
  await fs.mkdir(path.join(projectDir, ".pi"), { recursive: true });
  const optOut = { schemaVersion: 1, captureContent: false };
  await fs.writeFile(path.join(projectDir, ".futureagi", "agents.json"), JSON.stringify({ hermes: optOut }));
  await fs.writeFile(path.join(projectDir, ".pi", "futureagi.json"), JSON.stringify(optOut));
  const capture = async (agent, env) =>
    (await c.resolveConfig({ ...f.options, agent, projectDir, env })).captureContent;
  for (const agent of ["pi", "hermes"])
    for (const env of [{}, { FI_AGENT_CAPTURE_CONTENT: "" }, { FI_AGENT_CAPTURE_CONTENT: " " }])
      assert.equal(await capture(agent, env), false, `${agent} ${JSON.stringify(env)}`);
  await fs.rm(path.join(projectDir, ".futureagi"), { recursive: true });
  const older = { FI_AGENT_CAPTURE_CONTENT: "", FI_HERMES_CAPTURE_CONTENT: "false" };
  assert.equal(await capture("hermes", older), false);
  await f.setup({ agent: "hermes", env: older });
  assert.equal(await capture("hermes", {}), false);
});
test("the kill switch stops a running process in every spelling", async (t) => {
  const f = await fixture(t);
  await f.setup();
  const config = await c.resolveConfig(f.options);
  t.after(() => { delete process.env.FI_AGENT_ENABLED; });
  for (const value of ["false", "False", "no", "OFF", "0"]) {
    process.env.FI_AGENT_ENABLED = value;
    assert.equal(c.collectionEnabled(config), false, value);
  }
  process.env.FI_AGENT_ENABLED = "Yes";
  assert.equal(c.collectionEnabled(config), true);
});
test("message/image privacy and inherited error-detail privacy are never weakened", async (t) => {
  const f = await fixture(t);
  await f.setup();
  for (const key of [
    "FI_HIDE_INPUTS",
    "FI_HIDE_INPUT_TEXT",
    "FI_HIDE_INPUT_MESSAGES",
    "FI_HIDE_INPUT_IMAGES",
  ]) {
    const config = await c.resolveConfig({
      ...f.options,
      env: { [key]: "true" },
    });
    assert.equal(config.hideInputs, true);
    assert.equal(config.hideErrorDetails, true);
  }
  const output = await c.resolveConfig({
    ...f.options,
    env: { FI_HIDE_OUTPUT_MESSAGES: "true" },
  });
  assert.equal(output.hideOutputs, true);
  assert.equal(output.hideErrorDetails, true);
});


test('repeated setup owns only its shared project entry and preserves another agent opt-out', async t => {
  const f = await fixture(t), projectDir = path.join(f.home, 'project'); await fs.mkdir(projectDir);
  const openclaw = {agent:'openclaw', projectDir}, goose = {agent:'goose', projectDir, scope:'project'};
  await f.setup({...openclaw, scope:'user', projectName:'openclaw-global', captureContent:true});
  await f.setup({...goose, projectName:'goose'});
  await f.setup({...openclaw, scope:'project', projectName:'openclaw-private', captureContent:false});
  await f.setup({...goose, projectName:'goose'});
  await c.uninstall({...f.options, ...goose});
  const config = await c.resolveConfig({...f.options, ...openclaw});
  assert.equal(config.projectName, 'openclaw-private'); assert.equal(config.captureContent, false);
  const saved = JSON.parse(await fs.readFile(config.paths.project, 'utf8'));
  assert.ok(saved.openclaw); assert.equal(saved.goose, undefined);
});
for (const preexisting of [false, true]) test(`repeated setup never claims manual shared-entry edits (preexisting=${preexisting})`, async t => {
  const f = await fixture(t), projectDir = path.join(f.home, 'project'); await fs.mkdir(projectDir);
  const options = { ...f.options, agent: 'goose', projectDir }, paths = await c.configPaths(options);
  const foreign = { schemaVersion: 1, captureContent: false, tags: ['other-agent'] };
  await c.writeProtected(paths.project, JSON.stringify({ openclaw: foreign,
    ...(preexisting ? { goose: { schemaVersion: 1, enabled: false, tags: ['original'] } } : {}) }));
  const setup = () => f.setup({ agent: 'goose', projectDir, scope: 'project' });
  await setup();
  await c.updateJson(paths.project, old => ({ ...old, goose: { ...old.goose, environment: 'manual-environment', tags: ['manual-tag'] } }));
  const edited = (await c.readJson(paths.project)).goose;
  await setup(); await setup();
  assert.deepEqual((await c.readJson(paths.project)).goose, edited);
  await c.uninstall(options);
  const saved = await c.readJson(paths.project);
  assert.deepEqual(saved.goose, edited);
  assert.deepEqual(saved.openclaw, foreign);
});

test('uninstall restores preexisting shared entry and preserves subsequent user edits', async t => {
  const f = await fixture(t), projectDir = path.join(f.home, 'project'); await fs.mkdir(projectDir);
  const options = {...f.options, agent:'goose', projectDir}, paths = await c.configPaths(options);
  await c.writeProtected(paths.project, JSON.stringify({goose:{schemaVersion:1, enabled:false}, openclaw:{schemaVersion:1, captureContent:false}}));
  await f.setup({agent:'goose', projectDir, scope:'project'}); await f.setup({agent:'goose', projectDir, scope:'project'});
  await c.uninstall(options);
  assert.deepEqual(JSON.parse(await fs.readFile(paths.project,'utf8')).goose, {schemaVersion:1, enabled:false});
});
