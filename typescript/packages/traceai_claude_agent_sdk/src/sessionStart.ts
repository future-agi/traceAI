/**
 * The totals a resumed session starts from, read where Claude Code reads them.
 *
 * At the end of a run Claude Code adds a `cost-state` line with the session's
 * running totals to the transcript, and a run that resumes the session goes on
 * from the last one. So the transcript has the exact start in every process,
 * also when another process ran the session before. The Python package does the
 * same (`_session_start.py`).
 */
import { closeSync, existsSync, openSync, readSync, readdirSync, realpathSync, statSync } from "fs";
import { homedir } from "os";
import { basename, join } from "path";
import { diag } from "@opentelemetry/api";
import { OptionsLike, ResultMessageLike } from "./types";

/**
 * Running totals of a session: `total_cost_usd` and `modelUsage` summed over
 * models (sdk.d.ts:5679, 5687). A field is absent when the source did not carry it.
 */
export interface UsageTotals {
  costUsd?: number;
  inputTokens?: number;
  outputTokens?: number;
  cacheReadTokens?: number;
  cacheCreationTokens?: number;
}

export const USAGE_FIELDS = ["costUsd", "inputTokens", "outputTokens", "cacheReadTokens", "cacheCreationTokens"] as const;

export const NOTHING_USED: Readonly<UsageTotals> = {
  costUsd: 0,
  inputTokens: 0,
  outputTokens: 0,
  cacheReadTokens: 0,
  cacheCreationTokens: 0,
};

const MARK = '"cost-state"';
const SESSION_ID = /^[0-9A-Za-z-]+$/;
/** How much of the end of a transcript is read, until it holds totals. */
const READ_BYTES = [1 << 20, 1 << 23, 1 << 26];

function finiteNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

/**
 * Running totals from a result: cost from `total_cost_usd`, tokens from
 * `modelUsage` summed over models. `result.usage` is not read: it is main-loop
 * only and per turn (sdk.d.ts:5683). Returns undefined when there is nothing, or
 * only zeros (a crash/startup-error result).
 */
export function cumulativeUsage(
  message: Pick<ResultMessageLike, "total_cost_usd" | "modelUsage">,
): UsageTotals | undefined {
  const totals: UsageTotals = {};
  const cost = finiteNumber(message.total_cost_usd);
  if (cost !== undefined) totals.costUsd = cost;
  const models = message.modelUsage;
  const entries =
    models && typeof models === "object" ? Object.values(models).filter((e) => e && typeof e === "object") : [];
  if (entries.length > 0) {
    const sum = (read: (entry: (typeof entries)[number]) => unknown) =>
      entries.reduce((total, entry) => total + (finiteNumber(read(entry)) ?? 0), 0);
    totals.inputTokens = sum((e) => e.inputTokens);
    totals.outputTokens = sum((e) => e.outputTokens);
    totals.cacheReadTokens = sum((e) => e.cacheReadInputTokens);
    totals.cacheCreationTokens = sum((e) => e.cacheCreationInputTokens);
  }
  return USAGE_FIELDS.some((f) => totals[f]) ? totals : undefined;
}

/** `~/.claude/projects` as the subprocess sees it: `options.env` replaces its environment. */
function projectsDir(options: OptionsLike): string {
  const env = options.env ?? process.env;
  return join(env.CLAUDE_CONFIG_DIR || join(env.HOME || homedir(), ".claude"), "projects");
}

/** The folder name Claude Code gives the working directory (a long one has a hash as well). */
function projectName(options: OptionsLike): string {
  return realpathSync(options.cwd ?? process.cwd()).normalize("NFC").replace(/[^a-zA-Z0-9]/g, "-");
}

function readRange(path: string, from: number, to: number): string {
  const file = openSync(path, "r");
  try {
    const buffer = Buffer.alloc(to - from);
    let read = 0;
    while (read < buffer.length) {
      const count = readSync(file, buffer, read, buffer.length - read, from + read);
      if (count === 0) break;
      read += count;
    }
    return buffer.toString("utf8", 0, read);
  } finally {
    closeSync(file);
  }
}

function costStates(text: string): UsageTotals[] {
  const states: UsageTotals[] = [];
  for (const line of text.split("\n")) {
    if (!line.includes(MARK)) continue;
    const entry = JSON.parse(line) as { type?: unknown; totalCostUSD?: number; modelUsage?: ResultMessageLike["modelUsage"] };
    if (entry.type === "cost-state") {
      states.push(cumulativeUsage({ total_cost_usd: entry.totalCostUSD, modelUsage: entry.modelUsage }) ?? {});
    }
  }
  return states;
}

/** The last totals in the first `size` bytes: zero when there are none, null when that much was not read. */
function lastState(path: string, size: number): UsageTotals | null {
  for (const length of READ_BYTES) {
    const cut = Math.max(0, size - length);
    const text = readRange(path, cut, size);
    // A cut can be within a line.
    const states = costStates(cut > 0 ? text.slice(text.indexOf("\n") + 1) : text);
    if (states.length > 0) return { ...NOTHING_USED, ...states[states.length - 1] };
    if (cut === 0) return { ...NOTHING_USED };
  }
  return null;
}

const differ = (a: UsageTotals, b: UsageTotals) => USAGE_FIELDS.some((f) => (a[f] ?? 0) !== (b[f] ?? 0));

/** Made right before `query()` starts Claude Code, so that it can tell what was written before. */
export class SessionStart {
  /** The query goes on with an earlier session. */
  readonly resumed: boolean;
  private readonly resume?: string;
  private projects = "";
  /** The size of each transcript that can be the one to go on from; undefined when not known. */
  private readonly sizes?: ReadonlyMap<string, number>;

  constructor(options: OptionsLike = {}) {
    const extra = (options.extraArgs ?? {}) as Record<string, unknown>;
    const resume = options.resume || extra.resume;
    const fork = options.forkSession === true || "fork-session" in extra;
    this.resume = typeof resume === "string" && resume ? resume : undefined;
    this.resumed = this.resume !== undefined || options.continue === true || "continue" in extra;
    if (!this.resumed) return;
    try {
      this.sizes = this.transcripts(options, fork);
    } catch (error) {
      diag.debug(`@traceai/claude-agent-sdk: the transcripts were not read: ${error}`);
    }
  }

  private transcripts(options: OptionsLike, fork: boolean): Map<string, number> | undefined {
    // Claude Code then reads a copy of the session from the store.
    if (options.sessionStore) return undefined;
    this.projects = projectsDir(options);
    const folder = join(this.projects, projectName(options));
    let found: string[];
    if (this.resume !== undefined) {
      if (!SESSION_ID.test(this.resume)) return undefined;
      found = [join(folder, `${this.resume}.jsonl`)];
      if (!existsSync(found[0])) found = this.elsewhere(this.resume);
      if (found.length !== 1) return undefined;
    } else {
      // The parent of a fork of "the most recent session" is not known.
      if (fork) return undefined;
      found = readdirSync(folder)
        .filter((name) => name.endsWith(".jsonl"))
        .map((name) => join(folder, name));
    }
    return new Map(found.map((path) => [path, statSync(path).size]));
  }

  /** The transcripts of a session in the folders of all working directories. */
  private elsewhere(sessionId: string): string[] {
    return readdirSync(this.projects)
      .map((name) => join(this.projects, name, `${sessionId}.jsonl`))
      .filter((path) => existsSync(path));
  }

  /** The session's totals before the query whose first result has `now`; null when not known. */
  totals(sessionId: string | undefined, now: UsageTotals): UsageTotals | null {
    if (!this.sizes) return null;
    try {
      const [path, size] =
        this.resume !== undefined
          ? [...this.sizes][0]
          : [...this.sizes].find(([name]) => basename(name) === `${sessionId}.jsonl`) ?? [undefined, 0];
      if (path === undefined) {
        // There was no session to continue here. One from another folder has totals.
        const others = this.elsewhere(String(sessionId)).map((other) => lastState(other, statSync(other).size));
        return others.every((state) => state && (!differ(state, NOTHING_USED) || !differ(state, now)))
          ? { ...NOTHING_USED }
          : null;
      }
      const length = statSync(path).size;
      if (length < size) return null; // It is another file now.
      // Another run of the session ended meanwhile; which totals this one started from is open.
      if (costStates(readRange(path, size, length)).some((state) => differ(state, now))) return null;
      return lastState(path, size);
    } catch (error) {
      diag.debug(`@traceai/claude-agent-sdk: the transcript was not read: ${error}`);
      return null;
    }
  }
}
