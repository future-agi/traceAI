/**
 * The totals a resumed session starts from, read where Claude Code reads them.
 *
 * At the end of a run Claude Code adds a `cost-state` entry with the session's
 * running totals to the transcript, and a run that resumes the session goes on
 * from the last one. So the transcript has the exact start in every process,
 * also when another process ran the session before. The Python package does the
 * same (`_session_start.py`). With `options.sessionStore` the entries are those
 * that the SDK loads from the store.
 */
import { closeSync, existsSync, openSync, readSync, readdirSync, realpathSync, statSync } from "fs";
import { homedir } from "os";
import { basename, join } from "path";
import { diag } from "@opentelemetry/api";
import { ContentBlockLike, OptionsLike, QueryParamsLike, ResultMessageLike } from "./types";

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

export const TOKEN_FIELDS = ["inputTokens", "outputTokens", "cacheReadTokens", "cacheCreationTokens"] as const;
export const USAGE_FIELDS = ["costUsd", ...TOKEN_FIELDS] as const;

export const NOTHING_USED: Readonly<UsageTotals> = {
  costUsd: 0,
  inputTokens: 0,
  outputTokens: 0,
  cacheReadTokens: 0,
  cacheCreationTokens: 0,
};

/** `message.model` on an assistant message the CLI synthesized itself (API errors). */
export const SYNTHETIC_MODEL = "<synthetic>";

const SESSION_ID = /^[0-9A-Za-z-]+$/;
/** How much of the end of a transcript is read, until it holds totals. */
const MAX_BYTES = 1 << 26;
const READ_BYTES = [1 << 20, 1 << 23, MAX_BYTES];
const MAX_LEFT = 1000;

/** The parts of a transcript entry that are read. */
interface Entry {
  type?: unknown;
  totalCostUSD?: number;
  modelUsage?: ResultMessageLike["modelUsage"];
  uuid?: string;
  parentUuid?: string | null;
  isSidechain?: unknown;
  promptId?: unknown;
  isMeta?: unknown;
  timestamp?: unknown;
  origin?: { kind?: unknown };
  message?: { model?: unknown; content?: unknown };
}

/** What an entry says: the session's totals at the end of a run, or that it belongs to a prompt or an answer. */
interface Fact {
  state?: UsageTotals;
  uuid?: string;
  parent?: string | null;
  at?: number;
  /** The id of the prompt. */
  prompt?: string;
  text?: string;
  /** Claude Code wrote the prompt itself: this background task ended. Empty when one told something and goes on. */
  task?: string;
  answer?: boolean;
}

/** What tells the runs of this query from those of other processes. */
interface Asked {
  start: number;
  /** When Claude Code said that it took a prompt. It writes the prompt into the transcript before. */
  taken: number[];
  /** The ids of the answers, which a message and its entry in the transcript share, and of the tasks that ended. */
  seen: Set<string>;
  /** The prompt that Claude Code takes next, when the query ended after it was told about earlier tasks only. */
  waiting?: string;
}

/** The transcript that a query went on from. Positions are bytes of a file or entries of a store. */
interface Transcript {
  /** Where it ended when the query was made. */
  size: number;
  /** The last totals before `end`: zero when there are none, null when they are not known. */
  totalsBefore(end: number): UsageTotals | null;
  /** What was added between two positions, up to now without `to`. */
  facts(from: number, to?: number): Fact[];
}

/**
 * Queries of one session, one after the other: the first can have had a result,
 * those after it had none. Nobody counted what they used since that result.
 */
interface Left {
  /** Where the transcript ended before the first of them. */
  from: number;
  /** The first of them made the session as a fork, and went on from the totals of another one. */
  forked: boolean;
  /** The totals of its last result, when it had one. */
  counted?: UsageTotals;
  queries: Asked[];
}

const left = new Map<string, Left>();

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

const differ = (a: UsageTotals, b: UsageTotals) => USAGE_FIELDS.some((f) => (a[f] ?? 0) !== (b[f] ?? 0));

/** An error by its name only: its message can quote the transcript. */
const nameOf = (error: unknown) => (error instanceof Error ? error.name : typeof error);

function factOf(entry: Entry | null | undefined): Fact {
  if (entry?.type === "cost-state") {
    return { state: cumulativeUsage({ total_cost_usd: entry.totalCostUSD, modelUsage: entry.modelUsage }) ?? {} };
  }
  if (!entry || entry.isSidechain === true) return {};
  const fact: Fact = { uuid: entry.uuid, parent: entry.parentUuid, at: Date.parse(String(entry.timestamp)) };
  const content = entry.message?.content;
  const blocks = Array.isArray(content) ? (content as ContentBlockLike[]) : [];
  const isTool = blocks.some((block) => block?.type === "tool_result");
  if (entry.type === "user" && typeof entry.promptId === "string" && entry.isMeta !== true && !isTool) {
    fact.prompt = entry.promptId;
    fact.text = typeof content === "string" ? content : blocks.map((block) => block?.text ?? "").join("");
    if (entry.origin?.kind === "task-notification") {
      // Without a status the task goes on: this is an event of a monitor, and there can be more of them.
      const [head] = fact.text.split("<summary>", 1);
      fact.task = (head.includes("<status>") && /<task-id>([^<]*)/.exec(head)?.[1]) || "";
    }
  }
  // Claude Code writes a synthetic answer itself, also for the query before.
  fact.answer = entry.type === "assistant" && entry.message?.model !== SYNTHETIC_MODEL;
  return fact;
}

/** Whether the entry is a prompt that `query` can have written, or that a task it was told about ended. */
const isPromptOf = ({ start, seen }: Asked, { prompt, at, task }: Fact) =>
  prompt !== undefined && at !== undefined && at >= start && (task === undefined || seen.has(task));

/** Whether all prompts and answers in `facts` are of the queries `before` and of `last`, and none of another process. */
function areOf(before: readonly Asked[], last: Asked, facts: readonly Fact[]): boolean {
  const prompts = new Map<string, Fact>();
  const tasks = new Set<string>();
  // The entries that hang on one of these prompts, with its id.
  const known = new Map<string, string>();
  const answers: { id: string; prompt: string }[] = [];
  for (const fact of facts) {
    const prompt = fact.prompt ?? known.get(String(fact.parent));
    if (prompt === undefined) {
      if (fact.answer) return false;
      continue;
    }
    known.set(String(fact.uuid), prompt);
    if (fact.answer) answers.push({ id: String(fact.uuid), prompt });
    if (fact.task !== undefined) {
      known.set(fact.task, prompt);
      tasks.add(prompt);
    }
    if (fact.prompt && !tasks.has(prompt) && !prompts.has(prompt)) prompts.set(prompt, fact);
  }
  // A query that saw answers left them. If they are missing, what is here is of another process.
  if (!before.every(({ seen }) => seen.size === 0 || [...seen].some((id) => known.has(id)))) return false;
  // A prompt is written after its query began and before Claude Code says that it
  // took it. There can be fewer of them, when a query was stopped at once. That a
  // task ended is told with the prompt after it, so it has no place of its own.
  const taken = [...before, last].flatMap((query) => [
    ...query.taken.map((end) => ({ query, end, text: undefined })),
    ...(query.waiting === undefined ? [] : [{ query, end: Infinity, text: query.waiting }]),
  ]);
  const own = new Set<string>();
  let next = 0;
  for (const [prompt, { at = NaN, text }] of prompts) {
    const place = taken.findIndex(
      (one, i) => i >= next && one.query.start <= at && at <= one.end && (one.text === undefined || one.text === text),
    );
    if (place === -1) return false;
    if (taken[place].query === last) own.add(prompt);
    next = place + 1;
  }
  // The last query saw all of its answers up to now.
  return answers.every(({ id, prompt }) => !own.has(prompt) || last.seen.has(id));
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

function factsIn(text: string, mark: string): Fact[] {
  return text
    .split("\n")
    .filter((line) => line.includes(mark))
    .map((line) => factOf(JSON.parse(line) as Entry));
}

const statesIn = (text: string) => factsIn(text, '"cost-state"').flatMap(({ state }) => (state ? [state] : []));

class TranscriptFile implements Transcript {
  constructor(
    readonly path: string,
    readonly size = statSync(path).size,
  ) {}

  totalsBefore(end: number): UsageTotals | null {
    for (const length of READ_BYTES) {
      const cut = Math.max(0, end - length);
      const text = readRange(this.path, cut, end);
      // A cut can be within a line.
      const states = statesIn(cut > 0 ? text.slice(text.indexOf("\n") + 1) : text);
      if (states.length > 0) return { ...NOTHING_USED, ...states[states.length - 1] };
      if (cut === 0) return { ...NOTHING_USED };
    }
    return null;
  }

  facts(from: number, to = statSync(this.path).size): Fact[] {
    if (to < from) throw new RangeError("another transcript");
    const text = readRange(this.path, from, to);
    // Claude Code can be writing the last line.
    return factsIn(text.slice(0, text.lastIndexOf("\n") + 1), "{");
  }
}

/** `entries` can be the store's own list, which grows while the SDK reads it. */
class StoredTranscript implements Transcript {
  readonly size: number;

  constructor(private readonly entries: readonly unknown[]) {
    this.size = entries.length;
  }

  totalsBefore(end: number): UsageTotals {
    const states = this.facts(0, end).flatMap(({ state }) => (state ? [state] : []));
    return { ...NOTHING_USED, ...states[states.length - 1] };
  }

  facts(from: number, to?: number): Fact[] {
    if (this.entries.length < this.size) throw new RangeError("another transcript");
    return this.entries.slice(from, to).map((entry) => factOf(entry as Entry));
  }
}

/**
 * An object that looks like `of`, with values from `read`. The proxy is not
 * around `of` itself: there a frozen property could not have another value, and
 * a method would lose the private fields of its object.
 */
function standIn<T extends object>(of: T, read: (name: string | symbol) => unknown): T {
  return new Proxy({} as T, {
    get: (_target, name) => read(name),
    set: (_target, name, value) => Reflect.set(of, name, value),
    has: (_target, name) => Reflect.has(of, name),
    ownKeys: () => Reflect.ownKeys(of),
    getPrototypeOf: () => Reflect.getPrototypeOf(of),
    getOwnPropertyDescriptor(_target, name) {
      const own = Reflect.getOwnPropertyDescriptor(of, name);
      return own && { value: read(name), enumerable: own.enumerable, writable: true, configurable: true };
    },
  });
}

/** Made right before `query()` starts Claude Code, so that it can tell what was written before. */
export class SessionStart {
  /** The query goes on with an earlier session. */
  readonly resumed: boolean;
  private readonly resume?: string;
  private readonly fork: boolean;
  private projects = "";
  /** The transcripts that can be the one to go on from; undefined when not known. */
  private readonly files?: readonly TranscriptFile[];
  /** With a session store: what the SDK loaded from it, by session id; null when the store had nothing. */
  private readonly loaded?: Map<string, StoredTranscript | null>;
  private readonly asked: Asked = { start: Date.now(), taken: [], seen: new Set() };

  constructor(options: OptionsLike = {}) {
    const extra = (options.extraArgs ?? {}) as Record<string, unknown>;
    const resume = options.resume || extra.resume;
    this.fork = options.forkSession === true || "fork-session" in extra;
    this.resume = typeof resume === "string" && resume ? resume : undefined;
    this.resumed = this.resume !== undefined || options.continue === true || "continue" in extra;
    if (!this.resumed) return;
    if (options.sessionStore) this.loaded = new Map();
    try {
      this.files = this.transcripts(options);
    } catch (error) {
      diag.debug(`@traceai/claude-agent-sdk: the transcripts were not read: ${nameOf(error)}`);
    }
  }

  /**
   * What to call the SDK's `query()` with: the same, but this sees what the SDK
   * loads from the application's session store. The store is not asked again.
   */
  observed(params: QueryParamsLike): QueryParamsLike {
    const { loaded } = this;
    const store = params.options?.sessionStore;
    if (!loaded || !store || typeof store !== "object") return params;
    const sessionStore = standIn(store, (name) => {
      const value = Reflect.get(store, name);
      if (typeof value !== "function" || name === "constructor") return value;
      if (name !== "load") return value.bind(store);
      return async (...args: unknown[]) => {
        const entries = await value.apply(store, args);
        const key = args[0] as { sessionId?: unknown; subpath?: unknown } | undefined;
        try {
          if (key?.subpath === undefined) {
            const some = Array.isArray(entries) && entries.length > 0;
            loaded.set(String(key?.sessionId), some ? new StoredTranscript(entries) : null);
          }
        } catch (error) {
          diag.debug(`@traceai/claude-agent-sdk: the stored session was not read: ${nameOf(error)}`);
        }
        return entries;
      };
    });
    const given = params.options!;
    const options = standIn(given, (name) => (name === "sessionStore" ? sessionStore : Reflect.get(given, name)));
    return standIn(params, (name) => (name === "options" ? options : Reflect.get(params, name)));
  }

  private transcripts(options: OptionsLike): TranscriptFile[] | undefined {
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
      if (this.fork) return undefined;
      found = readdirSync(folder)
        .filter((name) => name.endsWith(".jsonl"))
        .map((name) => join(folder, name));
    }
    return found.map((path) => new TranscriptFile(path));
  }

  /** The transcripts of a session in the folders of all working directories. */
  private elsewhere(sessionId: string): string[] {
    return readdirSync(this.projects)
      .map((name) => join(this.projects, name, `${sessionId}.jsonl`))
      .filter((path) => existsSync(path));
  }

  /** The transcript this query went on from: null when there was none, undefined when that is not known. */
  private transcript(sessionId: string | undefined): Transcript | null | undefined {
    const stored = this.loaded?.get(this.resume ?? (this.fork ? "" : String(sessionId)));
    // When the store has nothing, Claude Code goes on with the transcript on this machine.
    if (this.loaded && stored !== null) return stored;
    if (!this.files) return undefined;
    if (this.resume !== undefined) return this.files[0];
    return this.files.find(({ path }) => basename(path) === `${sessionId}.jsonl`) ?? null;
  }

  /** Up to the first entry that is surely of this query: Claude Code had read the totals to go on from before it. */
  private upToOwn(facts: Fact[]): Fact[] {
    const { seen } = this.asked;
    const own = facts.findIndex(({ uuid, task }) => seen.has(String(uuid)) || seen.has(String(task)));
    return own === -1 ? facts : facts.slice(0, own + 1);
  }

  /**
   * Where the last prompt of this query is, -1 without one. The totals before
   * it are of other runs, and Claude Code can have gone on from them.
   */
  private lastPrompt(facts: readonly Fact[]): number {
    return facts.reduce((last, fact, i) => (isPromptOf(this.asked, fact) ? i : last), -1);
  }

  /** The totals in `facts` that are not those of this query, `now`, which it adds at its end. */
  private ofOthers(facts: readonly Fact[], now?: UsageTotals): Fact[] {
    const prompt = now ? this.lastPrompt(facts) : -1;
    return facts.filter(({ state }, i) => state && (prompt === -1 || i < prompt || differ(state, now!)));
  }

  /**
   * The queries before this one, and what was added to the transcript since
   * their first prompt, when that is only of them and this one. Without the
   * totals of this one, `now`, that is looked at up to where this one began: it
   * may be running still.
   */
  private leftBefore(sessionId: string, transcript: Transcript, now?: UsageTotals) {
    const before = left.get(sessionId);
    left.delete(sessionId);
    if (!before || before.from > transcript.size || transcript.size - before.from > MAX_BYTES) return undefined;
    try {
      const all = transcript.facts(before.from, now ? undefined : transcript.size);
      // What came before the first prompt is in the counted totals: a run that
      // ended meanwhile, or the copy of the other session in a fork.
      const first = before.counted ? all.findIndex((fact) => isPromptOf(before.queries[0], fact)) : 0;
      const older = all.slice(0, Math.max(first, 0));
      const facts = this.upToOwn(all.slice(older.length));
      // Each of them can have added its totals at the end.
      if (this.ofOthers(facts, now).length > before.queries.length) return undefined;
      if (!areOf(before.queries, this.asked, facts)) return undefined;
      return { before, facts, older: older.flatMap(({ state }) => (state ? [state] : [])).pop() };
    } catch (error) {
      diag.debug(`@traceai/claude-agent-sdk: the transcript was not read: ${nameOf(error)}`);
      return undefined;
    }
  }

  /** The totals to count this query from, whose first result has `now` after the turn `turn`; null when not known. */
  totals(sessionId: string | undefined, now: UsageTotals, turn?: UsageTotals): UsageTotals | null {
    try {
      const transcript = this.transcript(sessionId);
      if (transcript === undefined) return null;
      if (transcript === null) {
        // There was no session to continue here. One from another folder has totals.
        const others = this.elsewhere(String(sessionId)).map((path) => new TranscriptFile(path));
        const states = others.map((other) => other.totalsBefore(other.size));
        return states.every((state) => state && (!differ(state, NOTHING_USED) || !differ(state, now)))
          ? { ...NOTHING_USED }
          : null;
      }
      // What a query used after its last result is counted with the query after it.
      const found = this.leftBefore(this.resume ?? String(sessionId), transcript, now);
      if (found) {
        const { before, facts, older } = found;
        const prompt = this.lastPrompt(facts);
        // The totals before the first of them. A fork went on from those of another session.
        let start = older ? { ...NOTHING_USED, ...older } : null;
        if (!start && !before.forked) start = transcript.totalsBefore(before.from);
        // Totals that came after the prompt of this query were too late for it: it
        // went on from older ones. So it did when only its first turn was added to them.
        const inTime = facts.slice(0, prompt === -1 ? undefined : prompt).some(({ state }) => state);
        const added = start && TOKEN_FIELDS.every((f) => (now[f] ?? 0) - (start[f] ?? 0) === turn?.[f]);
        return before.counted && inTime && !added ? before.counted : start;
      }
      const start = transcript.totalsBefore(transcript.size);
      if (start && differ(start, now)) {
        // Another run of the session ended meanwhile; which totals this one started from is open.
        const since = this.upToOwn(transcript.facts(transcript.size));
        if (this.ofOthers(since, now).length > 0) return null;
        if (since.some(({ state }) => state) && !areOf([], this.asked, since)) return null;
      }
      return start;
    } catch (error) {
      diag.debug(`@traceai/claude-agent-sdk: the transcript was not read: ${nameOf(error)}`);
      return null;
    }
  }

  /** Called with every message of the query, also with those that come after the application stopped it. */
  saw(message: { type?: unknown; subtype?: unknown; uuid?: unknown; task_id?: unknown }): void {
    const { seen, taken } = this.asked;
    if (message.type === "assistant" && typeof message.uuid === "string") seen.add(message.uuid);
    if (message.type !== "system") return;
    if (message.subtype === "task_notification" && typeof message.task_id === "string") seen.add(message.task_id);
    if (message.subtype === "init") taken.push(Date.now());
  }

  /** The query ended, and Claude Code goes on to its `prompt`. */
  waits(prompt: string): void {
    this.asked.waiting = prompt;
  }

  /**
   * The next query of the session in this process counts from the totals of the
   * last result of this one, `counted`, or without a result from where this one
   * began. Claude Code can go on after a result: with a background agent, a side
   * call, or the next prompt.
   */
  leave(sessionId: string | undefined, counted?: UsageTotals): void {
    // A fork without a result began with the totals of another session.
    if (!sessionId || (this.fork && !counted)) return;
    // After `/clear` the session is another one, with a new transcript.
    const goesOn = this.resumed && !this.fork && (this.resume === undefined || this.resume === sessionId);
    const transcript = goesOn ? this.transcript(sessionId) : null;
    if (transcript === undefined) return;
    const before = transcript && !counted ? this.leftBefore(sessionId, transcript)?.before : undefined;
    left.delete(sessionId);
    left.set(sessionId, {
      from: before?.from ?? transcript?.size ?? 0,
      forked: before?.forked ?? this.fork,
      counted: before?.counted ?? counted,
      queries: [...(before?.queries ?? []), this.asked],
    });
    if (left.size > MAX_LEFT) left.delete(left.keys().next().value as string);
  }
}
