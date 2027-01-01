import * as fs from "node:fs";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { dirname, isAbsolute, join, relative, sep } from "node:path";
import {
  digest, hash, integer, MAX_BUNDLE, MAX_FILES, object, selector, selectorAttrs, skillLoadMode,
  slug, uuid, type SkillHost, type SkillLoadRecord, type SkillSelector,
} from "./skill-contract.js";
import { skillWork } from "./skill-work.js";

export type { SkillHost, SkillLoadAttrs, SkillLoadRecord, SkillSelector } from "./skill-contract.js";
export { skillLoadMode } from "./skill-contract.js";

// Bounds from SKILL-LOAD-EMITTER §3.2.2/§3.2.3 and the SDK installer
// (SkillOwnership.skills max 50, OwnedSkill.files max 200, FileMeta 512 KiB,
// MAX_BUNDLE_BYTES 2 MiB). The receipt and lock are read up to 1 MiB each.
const DOCUMENT_LIMIT = 1024 * 1024;
const FILE_LIMIT = 512 * 1024;
const MAX_SKILLS = 50;
const MAX_LEVELS = 32;
const CACHE_SKILLS = 128;
// A cached hash is reused only when the file's mtime is older than this at the
// time of the check: a same-tick rewrite with equal size and inode is otherwise
// indistinguishable from the cached file.
const UNTRUSTED_MTIME_NS = 2_000_000_000n;
const OWNERSHIP = ".futureagi/skills/ownership.json";
const LOCK = ".futureagi-skills.lock.json";
const PROFILE_DIRECTORY: Record<SkillHost, string> = {
  "claude-code": ".claude/skills",
  codex: ".agents/skills",
};

const sha = (bytes: Buffer | string) => createHash("sha256").update(bytes).digest("hex");
const real = fs.realpathSync.native;

/** Not a verified difference: emit nothing. */
class Refused extends Error {}
/** A verified difference between the receipt and the bytes on disk. */
class Difference extends Error {}
function check(value: unknown): asserts value {
  if (!value) throw new Refused("INVALID_SKILL_OWNERSHIP");
}
function same(value: unknown): asserts value {
  if (!value) throw new Difference("LOCAL_MODIFICATION");
}
const exact = (v: unknown, allowed: string[]): v is Record<string, unknown> =>
  object(v) && Object.keys(v).every(k => allowed.includes(k));

interface FileMeta { path: string; sha256: string; size_bytes: number }
interface OwnedSkill {
  id: string; versionId: string; name: string; version: number; digest: string;
  requested: SkillSelector; files: FileMeta[]; bytes: number;
}
/** [path relative to the skill directory, "dev:ino:size:mtimeNs:ctimeNs", sha256 hex] */
type FileHash = [path: string, stat: string, sha256: string];
/** Persisted per-file sha256 cache, at most 128 skills of at most 200 files each.
 * JSON-safe and compact (about 150 bytes per file), ordered least recently used first.
 * Hosts keep it in their own private state (never in the project) and pass the same
 * object back on the next event; recognition updates `entries` in place on a match. */
export interface SkillHashCache {
  entries: Array<{ root: string; name: string; files: FileHash[] }>;
}

// fi.context.adapters.codex.check_supporting_path: host-control and alternate
// instruction names are never owned skill content.
const forbidden = new Set((".git .github .claude .codex .cursor .gemini .vscode .agents .mcp.json node_modules " +
  "agents.md agents.override.md claude.md claude.local.md gemini.md package.json pyproject.toml setup.py setup.cfg " +
  "makefile dockerfile compose.yml docker-compose.yml .env .gitmodules").split(" "));
// fi.context.lock.collision_key is NFC + casefold; upper-then-lower is the closest JS fold.
const fold = (s: string) => s.normalize("NFC").toUpperCase().toLowerCase();
/** fi.context.journal.SafeProject._check_case, applied to each component of `rel` below
 * `root`: false when a directory on the way holds another entry with the same collision
 * key as the component. A directory that does not exist lists nothing; the caller's
 * own existence check decides that case. */
function caseSafe(root: string, rel: string): boolean {
  let dir = root;
  for (const part of rel.split("/")) {
    let entries: string[];
    try { entries = fs.readdirSync(dir); } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return true;
      throw error;
    }
    const key = fold(part);
    if (entries.some(entry => entry !== part && fold(entry) === key)) return false;
    dir = join(dir, part);
  }
  return true;
}
/** fi.context.lock.validate_path(source=True) plus check_supporting_path. */
function sourcePath(v: unknown): v is string {
  if (typeof v !== "string" || !v || [...v].length > 255 || /[\x00-\x1f\x7f\\:]|[\ud800-\udfff]/u.test(v)) return false;
  const parts = v.split("/");
  return parts.length <= 8 && parts.every(p => p && !/[ .]$/.test(p) && !forbidden.has(fold(p)) &&
    !/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(p));
}
/** fi.context.lock.manifest_digest: "sha256:" + sha256 of json.dumps([[path, sha256], ...],
 * separators=(",", ":"), ensure_ascii=True) with pairs sorted by path (code point order).
 * JSON.stringify matches Python for these values except non-ASCII, which Python
 * escapes as lowercase \uXXXX per UTF-16 unit (surrogate pairs included). */
function bundleHash(files: FileMeta[]): string {
  const pairs = [...files].sort((a, b) => Buffer.compare(Buffer.from(a.path), Buffer.from(b.path)))
    .map(f => [f.path, f.sha256]);
  return "sha256:" + sha(JSON.stringify(pairs).replace(/[\u007f-￿]/g,
    c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0")));
}
/** fi.context.lock ResourceIdentity.origin: http(s), a host, no credentials, query or
 * fragment, no control characters. Returns the value with trailing slashes removed. */
function origin(v: unknown): string | undefined {
  if (typeof v !== "string" || v.length > 2048 || /[\x00-\x1f]/.test(v)) return;
  const m = /^https?:\/\/([^/?#]*)[^?#]*(?:\?([^#]*))?(?:#(.*))?$/i.exec(v);
  if (!m || !m[1] || m[1].includes("@") || m[2] || m[3]) return;
  return v.replace(/\/+$/, "");
}

/** installer.SkillOwnership + _read_ownership: schema, scope and inventory checks, then
 * the v1 lock must byte-equal the receipt's legacy_lock projection (canonical JSON:
 * sorted keys, "," ":" separators, UTF-8). Any failure refuses the whole receipt. */
function readOwnership(bytes: Buffer, lock: Buffer, host: SkillHost): OwnedSkill[] {
  const v: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  check(exact(v, ["schema", "profile", "profile_version", "skills"]) && v.profile === host &&
    (v.schema === undefined || v.schema === 1) && (v.profile_version === undefined || v.profile_version === "1") &&
    Array.isArray(v.skills) && v.skills.length > 0 && v.skills.length <= MAX_SKILLS);
  const names = new Set<string>(), ids = new Set<string>();
  let scope: string | undefined, firstOrigin: string | undefined;
  const skills = v.skills.map((raw: unknown): OwnedSkill => {
    check(exact(raw, ["identity", "files"]) && Array.isArray(raw.files) && raw.files.length > 0 && raw.files.length <= MAX_FILES);
    const i = raw.identity;
    check(exact(i, ["origin", "organization_id", "workspace_id", "name", "skill_id", "version_id", "version", "digest", "requested"]) &&
      uuid(i.organization_id) && uuid(i.workspace_id) && uuid(i.skill_id) && uuid(i.version_id) && slug(i.name) &&
      digest(i.digest) && integer(i.version, 1) && exact(i.requested, ["label", "version"]));
    const normalized = origin(i.origin), requested = selector(i.requested.label, i.requested.version);
    check(normalized && requested && !names.has(i.name) && !ids.has(i.skill_id));
    const identityScope = JSON.stringify([normalized, i.organization_id, i.workspace_id]);
    check(scope === undefined || identityScope === scope);
    scope = identityScope; firstOrigin ??= normalized; names.add(i.name); ids.add(i.skill_id);
    const paths = new Set<string>();
    let bytes = 0;
    const files = raw.files.map((f: unknown): FileMeta => {
      check(exact(f, ["path", "sha256", "size_bytes"]) && sourcePath(f.path) && hash(f.sha256) && integer(f.size_bytes, 0, FILE_LIMIT));
      const key = fold(f.path);
      check(!paths.has(key)); paths.add(key); bytes += f.size_bytes;
      return { path: f.path, sha256: f.sha256, size_bytes: f.size_bytes };
    });
    // A file may not also be used as a directory.
    for (const p of paths) {
      for (let n = p.indexOf("/"); n !== -1; n = p.indexOf("/", n + 1)) check(!paths.has(p.slice(0, n)));
    }
    files.sort((a, b) => Buffer.compare(Buffer.from(a.path), Buffer.from(b.path)));
    check(bytes <= MAX_BUNDLE && files.some(f => f.path === "SKILL.md") && bundleHash(files) === i.digest);
    return { id: i.skill_id, versionId: i.version_id, version: i.version, digest: i.digest, name: i.name, files, bytes, requested };
  });
  // Literal key order here is canonical_json's sort_keys=True, nested rows included.
  const projection = { origin: firstOrigin, schema: 1, skills: skills.map(s => ({ digest: s.digest,
    label: "label" in s.requested ? s.requested.label : null, name: s.name, version: s.version, version_id: s.versionId })), skipped: [] };
  check(lock.equals(Buffer.from(JSON.stringify(projection), "utf8")));
  return skills;
}

/** Nearest ancestor of cwd holding a receipt: at most 32 levels, never $HOME or the root. */
function projectRoot(cwd: string): string | undefined {
  let home = homedir();
  try { home = real(home); } catch { /* The host home need not exist. */ }
  for (let root = cwd, level = 0; level < MAX_LEVELS && root !== home && dirname(root) !== root; level++, root = dirname(root)) {
    if (fs.lstatSync(join(root, OWNERSHIP), { throwIfNoEntry: false })) return root;
  }
}
function tuple(st: fs.BigIntStats) {
  return `${st.dev}:${st.ino}:${st.size}:${st.mtimeNs}:${st.ctimeNs}`;
}
/** Bounded no-follow read of one single-link regular file whose stat must not change. */
function readBounded(path: string, st: fs.BigIntStats, limit: number): Buffer {
  check(st.size <= BigInt(limit));
  const fd = fs.openSync(path, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK);
  try {
    const before = tuple(st);
    check(tuple(fs.fstatSync(fd, { bigint: true })) === before);
    // Never let concurrent growth or a special file turn a stat bound into an unbounded read.
    const bytes = Buffer.alloc(Number(st.size) + 1);
    let n = 0, count: number;
    while (n < bytes.length && (count = fs.readSync(fd, bytes, n, bytes.length - n, n)) !== 0) n += count;
    check(n === Number(st.size) && tuple(fs.lstatSync(path, { bigint: true })) === before);
    return bytes.subarray(0, n);
  } finally { fs.closeSync(fd); }
}
/** The receipt and lock: any link, special file or oversize document refuses. */
function readMetadata(path: string): Buffer {
  check(real(path) === path);
  const st = fs.lstatSync(path, { bigint: true });
  check(st.isFile() && st.nlink === 1n);
  return readBounded(path, st, DOCUMENT_LIMIT);
}

function cacheEntries(cache: SkillHashCache | undefined): SkillHashCache["entries"] {
  // A malformed persisted cache is treated as empty, never as a reason to stop recognising.
  if (!cache || !Array.isArray(cache.entries)) return [];
  return cache.entries.filter(e => object(e) && typeof e.root === "string" && typeof e.name === "string" &&
    Array.isArray(e.files)).slice(-CACHE_SKILLS).map(e => ({ root: e.root, name: e.name,
    files: e.files.filter((f: unknown): f is FileHash => Array.isArray(f) && f.length === 3 &&
      typeof f[0] === "string" && typeof f[1] === "string" && hash(f[2])).slice(0, MAX_FILES) }));
}

/** fi.skills._installed.verify_installed: true when every owned file matches and nothing
 * else is under the skill directory. A missing, changed, linked, hard-linked or special
 * file, an unlisted file, or an inventory over its bound is a difference (false). So is a
 * case/Unicode collision (NFC + casefold), as SafeProject.parent and files_under raise
 * path_collision inside verify_installed's try: a sibling entry colliding with the profile
 * directory, `skills` or the skill name (`.Claude`, `Refund/` beside `refund/`), or two
 * colliding entries in one directory of the tree. The same collision on the receipt or
 * lock path is raised outside that try and refuses instead (recognizeSkillRead). */
function verify(root: string, dir: string, skill: OwnedSkill, cache?: SkillHashCache): boolean {
  try {
    return verifyTree(root, dir, skill, cache);
  } catch (error) {
    if (error instanceof Difference) return false;
    throw error;
  }
}
function verifyTree(root: string, dir: string, skill: OwnedSkill, cache?: SkillHashCache): boolean {
  // The skills directory and the skill directory must not be reached through a link
  // (refused: nothing is attributed). A missing skill directory is a difference.
  // A case/Unicode-colliding sibling on the way to it is a difference too.
  same(caseSafe(root, relative(root, dir).split(sep).join("/")));
  let resolved: string;
  try { resolved = real(dir); } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") throw new Difference("MISSING");
    throw error;
  }
  check(resolved === dir);
  const inventory = new Set<string>();
  let visited = 0;
  function walk(path: string, prefix: string, depth: number) {
    let d: fs.Dir;
    try { d = fs.opendirSync(path); } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT" && depth === 0) return; // nothing installed
      throw error;
    }
    try {
      // files_under: two case/Unicode-colliding entries in one directory are a difference.
      const keys = new Set<string>();
      let ent: fs.Dirent | null;
      while ((ent = d.readSync())) {
        same(++visited <= 10000 && depth <= 16);
        const key = fold(ent.name);
        same(!keys.has(key)); keys.add(key);
        const file = prefix + ent.name;
        if (ent.isDirectory()) walk(join(path, ent.name), file + "/", depth + 1);
        else { same(ent.isFile()); inventory.add(file); }
        same(inventory.size <= MAX_FILES);
      }
    } finally { d.closeSync(); }
  }
  walk(dir, "", 0);
  same(inventory.size === skill.files.length && skill.files.every(f => inventory.has(f.path)));

  const entries = cacheEntries(cache);
  const prior = entries.find(e => e.root === root && e.name === skill.name);
  const previous = new Map<string, FileHash>((prior?.files ?? []).map(f => [f[0], f] as const));
  const trustedBefore = BigInt(Date.now()) * 1_000_000n - UNTRUSTED_MTIME_NS;
  const next: FileHash[] = [], observed: FileMeta[] = [];
  for (const f of skill.files) {
    const path = join(dir, f.path);
    const st = fs.lstatSync(path, { bigint: true, throwIfNoEntry: false });
    // Compared by sha256 only, as fi.skills._installed does; size is only a read bound,
    // and a file grown past it is a difference.
    same(st && st.isFile() && st.nlink === 1n && st.size <= BigInt(FILE_LIMIT));
    // No directory on the way may have become a link since the inventory walk.
    same(real(path) === path);
    const stat = tuple(st), hit = previous.get(f.path);
    skillWork.checked++;
    // A file rewritten within the same mtime tick keeps size and inode: an entry
    // from the ambiguous 2 s window is neither trusted nor persisted.
    const trusted = st.mtimeNs < trustedBefore;
    const cached = trusted && hit?.[1] === stat;
    if (!cached) skillWork.hashed++;
    const sha256 = cached && hit ? hit[2] : sha(readBounded(path, st, FILE_LIMIT));
    same(sha256 === f.sha256);
    if (trusted) next.push([f.path, stat, sha256]);
    observed.push({ ...f, sha256 });
  }
  same(bundleHash(observed) === skill.digest);
  if (cache) cache.entries = [...entries.filter(e => e !== prior).slice(-(CACHE_SKILLS - 1)), { root, name: skill.name, files: next }];
  return true;
}

// Positive grammar only (§3.2.4, gated on V2): one of cat, head, tail, sed -n, nl, less
// and exactly one path operand. No shell metacharacters, expansions or extra operands.
// Unsupported spellings cost one observation, never a false load.
function shellPath(input: Record<string, unknown>, cwd: string): string | undefined {
  const cmd = input.cmd;
  if (typeof cmd !== "string" || cmd.length > 4096 || /[|;&<>$`*?(){}\r\n\\]/.test(cmd) ||
      input.shell !== undefined || (input.workdir !== undefined && input.workdir !== cwd)) return;
  const match = /^(?:(?:cat|less|nl)|(?:head|tail)(?: -n [1-9][0-9]*)?|sed -n (?:'[1-9][0-9]*(?:,[1-9][0-9]*)?p'|[1-9][0-9]*(?:,[1-9][0-9]*)?p)) (?:-- )?(?:'([\w./ -]+)'|"([\w./ -]+)"|([\w./-]+))$/.exec(cmd.trim());
  const path = match && (match[1] ?? match[2] ?? match[3]);
  if (path && !path.startsWith("-")) return path;
}

/**
 * Recognise a successful tool call that read a file of a skill this project owns
 * (§3.2.2-§3.2.3). Call with the raw, uncleaned tool input on PostToolUse only.
 * Returns null for anything that is not a read of an owned skill file, for an
 * invalid receipt or a lock mismatch, and when TRACEAI_SKILL_LOADS is not "on".
 * A verified difference on disk returns a local_modification failure with no identity.
 * Never returns a path or file content; never throws.
 */
export function recognizeSkillRead(input: {
  host: SkillHost; cwd: string; toolName: string; rawInput: unknown; toolOk: boolean; cache?: SkillHashCache;
}): SkillLoadRecord | null {
  try {
    if (skillLoadMode() === "off" || input.toolOk !== true) return null;
    const { host, cwd, toolName } = input;
    // Codex hook events may carry tool_input as the JSON text of the call arguments.
    const rawInput: unknown = typeof input.rawInput === "string" && input.rawInput.length <= 65536
      ? JSON.parse(input.rawInput) : input.rawInput;
    if (!object(rawInput) || typeof cwd !== "string" || !isAbsolute(cwd) || (host !== "claude-code" && host !== "codex")) return null;
    const named = host === "claude-code" && toolName === "Skill";
    const operand = host === "codex" && toolName === "exec_command" ? shellPath(rawInput, cwd) :
      host === "claude-code" && toolName === "Read" ? rawInput.file_path : undefined;
    if (named ? !slug(rawInput.skill) : typeof operand !== "string" || !operand || operand.length > 4096) return null;
    const base = real(cwd), root = projectRoot(base);
    if (!root) return null;
    const skillsDir = join(root, PROFILE_DIRECTORY[host]);
    // realpath the operand as given: a link that resolves outside the skills
    // directory yields a "../" path below and is refused.
    const parts = named ? [rawInput.skill as string, "SKILL.md"] : relative(skillsDir,
      real(isAbsolute(operand as string) ? operand as string : `${base}/${operand}`)).split(sep);
    const [name, ...rest] = parts, file = rest.join("/");
    if (!slug(name) || !sourcePath(file)) return null;
    // SafeProject.read raises path_collision for a case/Unicode-colliding sibling of the
    // receipt or lock path (`.FutureAGI` beside `.futureagi`): the receipt is refused.
    check(caseSafe(root, OWNERSHIP) && caseSafe(root, LOCK));
    const skills = readOwnership(readMetadata(join(root, OWNERSHIP)), readMetadata(join(root, LOCK)), host);
    const s = skills.find(s => s.name === name);
    if (!s || !s.files.some(f => f.path === file)) return null;
    if (!verify(root, join(skillsDir, name), s, input.cache))
      return { ok: false, name, requested: s.requested, errorType: "local_modification" };
    return { ok: true, attrs: {
      "fi.skill.id": s.id, "fi.skill.version_id": s.versionId, "fi.skill.version": s.version, "fi.skill.digest": s.digest,
      "fi.skill.name": name, ...selectorAttrs(s.requested), "fi.skill.files": s.files.length, "fi.skill.bytes": s.bytes,
      "fi.skill.load.via": `host.${host}`, "fi.skill.load.evidence": "agent_read", "fi.skill.load.cached": true,
      "fi.skill.load.root_file": file === "SKILL.md",
    } };
  } catch { return null; }
}
