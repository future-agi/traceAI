/** The serializable boundary between a successful host tool event and turn replay. */
export type SkillHost = "claude-code" | "codex";
export type SkillSelector = { label: string } | { version: number };
type SelectorAttrs =
  | { "fi.skill.requested_label": string; "fi.skill.requested_version"?: never }
  | { "fi.skill.requested_version": number; "fi.skill.requested_label"?: never };
export type SkillLoadAttrs = SelectorAttrs & {
  "fi.skill.id": string;
  "fi.skill.version_id": string;
  "fi.skill.name": string;
  "fi.skill.version": number;
  "fi.skill.digest": string;
  "fi.skill.files": number;
  "fi.skill.bytes": number;
  "fi.skill.load.via": `host.${SkillHost}`;
  "fi.skill.load.evidence": "agent_read";
  "fi.skill.load.cached": true;
  "fi.skill.load.root_file": boolean;
};
export type SkillLoadRecord =
  | { ok: true; attrs: SkillLoadAttrs }
  | { ok: false; name: string; requested: SkillSelector; errorType: "local_modification" };

export const MAX_FILES = 200;
export const MAX_BUNDLE = 2 * 1024 * 1024;
export const slug = (v: unknown): v is string =>
  typeof v === "string" && v.length <= 64 && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(v);
export const uuid = (v: unknown): v is string =>
  typeof v === "string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(v);
export const hash = (v: unknown): v is string => typeof v === "string" && /^[a-f0-9]{64}$/.test(v);
export const digest = (v: unknown): v is string => typeof v === "string" && v.startsWith("sha256:") && hash(v.slice(7));
export const integer = (v: unknown, min: number, max = Number.MAX_SAFE_INTEGER): v is number =>
  typeof v === "number" && Number.isSafeInteger(v) && min <= v && v <= max;
export const object = (v: unknown): v is Record<string, unknown> =>
  v !== null && typeof v === "object" && !Array.isArray(v);
export const selector = (label: unknown, version: unknown): SkillSelector | undefined =>
  label == null && integer(version, 1) ? { version } :
    version == null && typeof label === "string" && /^[a-z0-9][a-z0-9-]{0,39}$/.test(label) ? { label } : undefined;
export const selectorAttrs = (s: SkillSelector): SelectorAttrs =>
  "label" in s ? { "fi.skill.requested_label": s.label } : { "fi.skill.requested_version": s.version };

export const skillHost = (agent: string): SkillHost | undefined =>
  agent === "claude" || agent === "claude-code" ? "claude-code" : agent === "codex" ? "codex" : undefined;
/**
 * Host skill-load switch (SKILL-LOAD-EMITTER §3.2.5), default off in this build.
 * TRACEAI_SKILL_LOADS opts in only when it is exactly "on"; unset, "off", "load_only"
 * or any other value gives nothing. FI_SKILLS_TRACING then applies with the SDK's
 * meaning: unset or "on" gives load spans and fi.skills.* scope lists, "load_only"
 * gives load spans only, and "off", "" (empty) or any other value gives nothing.
 */
export function skillLoadMode(env: NodeJS.ProcessEnv = process.env): "off" | "load_only" | "on" {
  if (env.TRACEAI_SKILL_LOADS !== "on") return "off";
  const fi = env.FI_SKILLS_TRACING;
  if (fi === undefined || fi === "on") return "on";
  return fi === "load_only" ? "load_only" : "off";
}

/** Validate again at replay (state may come from disk). Construct a fresh allowlist
 * projection; never pass a caller's attrs object, even if it type-checks. */
export function admitRecord(record: SkillLoadRecord, host: SkillHost) {
  const via = `host.${host}` as const;
  if (record.ok === false) {
    const { name, requested, errorType } = record;
    const raw: unknown = requested;
    if (!slug(name) || errorType !== "local_modification" || !object(raw)) return;
    const s = selector(raw.label, raw.version);
    if (s) return { ok: false as const, name, requested: s, attrs: {
      "fi.skill.name": name, "fi.skill.load.via": via, "error.type": errorType, ...selectorAttrs(s),
    } };
    return;
  }
  if (record.ok !== true || !object(record.attrs)) return;
  const a = record.attrs;
  const id = a["fi.skill.id"], vid = a["fi.skill.version_id"], name = a["fi.skill.name"],
    version = a["fi.skill.version"], bundle = a["fi.skill.digest"], files = a["fi.skill.files"],
    bytes = a["fi.skill.bytes"], root = a["fi.skill.load.root_file"];
  const s = selector(a["fi.skill.requested_label"], a["fi.skill.requested_version"]);
  if (!s || !uuid(id) || !uuid(vid) || !slug(name) || !integer(version, 1) || !digest(bundle) ||
      !integer(files, 1, MAX_FILES) || !integer(bytes, 0, MAX_BUNDLE) || typeof root !== "boolean" ||
      a["fi.skill.load.via"] !== via || a["fi.skill.load.evidence"] !== "agent_read" || a["fi.skill.load.cached"] !== true) return;
  const attrs: SkillLoadAttrs = {
    "fi.skill.id": id, "fi.skill.version_id": vid, "fi.skill.name": name, "fi.skill.version": version,
    "fi.skill.digest": bundle, "fi.skill.files": files, "fi.skill.bytes": bytes, "fi.skill.load.via": via,
    "fi.skill.load.evidence": "agent_read", "fi.skill.load.cached": true, "fi.skill.load.root_file": root,
    ...selectorAttrs(s),
  };
  return { ok: true as const, attrs };
}
