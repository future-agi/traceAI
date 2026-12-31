import { Attributes } from "@opentelemetry/api";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";

const metrics: Record<string, string> = {
  "<->": "l2", "<#>": "inner_product", "<=>": "cosine",
  "<+>": "l1", "<~>": "hamming", "<%>": "jaccard",
};

const NON_CODE_START = /--|\/\*|['"]|\$(?:[a-zA-Z_]\w*)?\$/g;
/** So many starts without an end are looked at, each to the end of the text. What follows then counts as code. */
const MAX_OPEN = 10;
/**
 * A statement is read up to this many literals, names and comments (with each doubled quote and backslash in them), and
 * up to this many characters outside of them. A statement can hold files: what follows is not read.
 */
const MAX_MARKS = 200_000;
const MAX_CODE = 1_000_000;

/** Finds the next backslash from a place on. It is remembered, so many literals without one do not each read to the end. */
function escapeFinder(text: string): (from: number) => number {
  let last = 0, next = -2;
  return from => {
    if (next === -2 || from < last || (next >= 0 && next < from)) next = text.indexOf("\\", from);
    last = from;
    return next;
  };
}

/** The end of the literal or quoted name whose content starts at `at`, or -1. A doubled quote belongs to the content. */
function quotedEnd(text: string, quote: string, at: number, marks: { left: number }, escapeFrom?: (from: number) => number, onEscapedQuote = () => {}): number {
  // Each search goes on from its own last place, so the text is read once.
  let end = text.indexOf(quote, at), escape = escapeFrom ? escapeFrom(at) : -1;
  while (end >= 0 && --marks.left > 0) {
    if (escape >= 0 && escape < end) {
      if (escape + 1 === end) {
        onEscapedQuote();
        end = text.indexOf(quote, end + 1);
      }
      escape = escapeFrom!(escape + 2);
    } else if (text[end + 1] === quote) end = text.indexOf(quote, end + 2);
    else return end + 1;
  }
  return -1;
}

const isSpace = (code: number) => code === 32 || (code >= 9 && code <= 13);

/** Whether the quote at `at` opens an E'...' literal. */
function escapes(text: string, at: number): boolean {
  return (text.charCodeAt(at - 1) | 32) === 101 && !(at > 1 && /\w/.test(text[at - 2]));
}

interface Sql {
  /**
   * The statement without its comments. A string literal (single- or dollar-quoted) is an empty placeholder: '[]' for a
   * vector literal (text starting with "["), '' otherwise, so the operand shape stays visible. A quoted name is its
   * number in `names`, so nothing in it can be taken for SQL.
   */
  code: string;
  names: string[];
  /** It is not certain where a literal ends. */
  uncertain: boolean;
  /** Only the start of the statement was read. */
  cut: boolean;
}

/** A scanner and not one regular expression: that one needs stack for each part of a literal, and a literal can hold a file. */
function readSql(text: string): Sql {
  const parts: string[] = [], names: string[] = [];
  let uncertain = false;
  const onEscapedQuote = () => { uncertain = true; };
  const start = new RegExp(NON_CODE_START), lineEnd = /[\n\r]/g, escapeFrom = escapeFinder(text);
  const marks = { left: MAX_MARKS };
  let done = 0, open = 0, length = 0;
  const read = (cut: boolean): Sql => ({ code: parts.join(""), names, uncertain, cut });
  /** Adds the code up to `to`, or as much of it as there is room for. */
  const add = (to: number): boolean => {
    const room = MAX_CODE - length;
    parts.push(text.slice(done, Math.min(to, done + room)));
    length += to - done;
    return length <= MAX_CODE;
  };
  for (let found = start.exec(text); found && open < MAX_OPEN; found = start.exec(text)) {
    const mark = found[0], from = found.index, content = from + mark.length;
    let end: number, instead = " ";
    marks.left--;
    if (mark === "--") {
      lineEnd.lastIndex = content;
      end = lineEnd.exec(text)?.index ?? text.length;
    } else if (mark === "/*") {
      end = text.indexOf("*/", content) + 2;
      if (end < 2) end = -1;
    } else if (mark === '"') {
      end = quotedEnd(text, mark, content, marks);
      if (end >= 0) instead = `"${names.push(text.slice(content, end - 1).replace(/""/g, '"')) - 1}"`;
    } else {
      // In E'...' the backslash is an escape. In a plain literal that depends on a setting of the server.
      end = mark === "'" ? quotedEnd(text, mark, content, marks, escapeFrom, escapes(text, from) ? undefined : onEscapedQuote)
        : text.indexOf(mark, content) + mark.length;
      if (end < content) end = -1;
      let first = content;
      while (isSpace(text.charCodeAt(first))) first++;
      instead = text[first] === "[" ? "'[]'" : "''";
    }
    if (marks.left <= 0) { add(from); return read(true); }
    if (end < 0) { open++; start.lastIndex = from + 1; continue; }
    if (!add(from)) return read(true);
    parts.push(instead);
    start.lastIndex = done = end;
  }
  return read(!add(text.length));
}

// The code can be one word of a million characters, and it can come from the text of a user. So no pattern below may
// read on from each place of a word or for each time a word is repeated: that takes seconds.
// pgvector-only distance operators: cosine, L1, Hamming and Jaccard.
const PGVECTOR_OPERATOR = /<=>|<\+>|<~>|<%>/;
// A cast to, or constructor of, a pgvector type (tsvector is full-text search).
const PGVECTOR_TYPE = /::\s*(?:vector|halfvec|sparsevec)\b|\b(?:vector|halfvec|sparsevec)\s*\(/i;
/** Whether a statement of the text creates a pgvector index. */
const createsVectorIndex = (sql: string): boolean => sql.split(";").some(statement => {
  const at = statement.search(/\bCREATE\s+INDEX\b/i);
  return at >= 0 && /\bUSING\s+(?:hnsw|ivfflat)\b/i.test(statement.slice(at));
});
// L2 and inner-product distance share their operators with PostGIS and pg_trgm. They
// count only on their own, not inside the longer pg_trgm word-distance operators
// (<<->, <->>, <<<->, <->>>) or the PostGIS box-distance operators (<<->>, <<#>>).
const SHARED_OPERATOR = /(?:^|[^<])(<->|<#>)(?!>)/;
// PostGIS functions, geometric casts, a typed geometric literal or a text literal as
// the other operand, trigram similarity functions, and full-text search functions.
const OTHER_DISTANCE = /\bst_\w+\s*\(|::\s*(?:geometry|geography|box2d|box3d|box|point|polygon|circle)\b|(?:<->|<#>)\s*(?:geometry|geography|box2d|box3d|box|point|polygon|circle)\s*'|\b(?:strict_word_|word_)?similarity\s*\(|(?:<->|<#>)\s*'(?!\s*\[)|to_ts(?:vector|query)\s*\(|::\s*ts(?:vector|query)\b/i;

/**
 * The table a statement reads or writes first. Undefined when that is not certain from the text: a function such as
 * `extract(... from ...)`, a subquery, a table function, a name of the query's own WITH, or nothing at all.
 */
function tableName({ code, names, uncertain, cut }: Sql): string | undefined {
  // Text that is not blank for sure: an open or escaped quote, a comment in a comment.
  if (uncertain || /['"\\]|\/\*|\*\/|\$\w*\$/.test(code.replace(/'(?:\[\])?'|"\d+"/g, ""))) return undefined;
  if (!/^[\s(]*(?:explain\b[^;]*?\b)?(?:select|with|insert|update|delete|merge)\b/i.test(code)) return undefined;
  // FROM is also a part of these functions and of a comparison, UPDATE of a row lock.
  const sql = code.replace(/\b(?:extract|substring|trim|overlay)\s*\([^()]*(?:\([^()]*\)[^()]*)*\)|\bdistinct\s+from\b|\bfor\s+(?:no\s+key\s+)?update\b/gi, " ");
  if (/\b(?:extract|substring|trim|overlay)\s*\(/i.test(sql)) return undefined;
  const name = String.raw`(?:"\d+"|[a-z_\x80-\uffff][\w$\x80-\uffff]*)`;
  const read = (part: string) => (part.startsWith('"') ? names[Number(part.slice(1, -1))] : part);
  const match = new RegExp(String.raw`\b(from|into|update)\s+(?:only\s+)?(${name}(?:\s*\.\s*${name})*)(?=\s*(\()?)`, "i").exec(sql);
  if (!match || (cut && match.index + match[0].length === sql.length)) return undefined; // The name can go on after the cut.
  const [, keyword, path, call] = match;
  if (call && !/^into$/i.test(keyword)) return undefined; // A function; INSERT INTO docs(id) names its columns.
  const parts = path.match(new RegExp(name, "gi"))!, part = parts[parts.length - 1], table = read(part);
  if (/\bwith\b/i.test(sql)) {
    const own = sql.matchAll(new RegExp(String.raw`(?:\bwith\s+(?:recursive\s+)?|,\s*)(${name})\s*(?:\([^()]*\)\s*)?as\b`, "gi"));
    for (const [, other] of own) if (read(other).toLowerCase() === table.toLowerCase()) return undefined;
  }
  return /^(?:lateral|select|values|unnest|set|where)$/i.test(part) ? undefined : table;
}

function classifySql(text: unknown): { read: Sql; isVector: boolean; operator?: string } {
  const read = readSql(typeof text === "string" ? text : "");
  const sql = read.code;
  const operator = sql.match(PGVECTOR_OPERATOR)?.[0]
    ?? (OTHER_DISTANCE.test(sql) ? undefined : sql.match(SHARED_OPERATOR)?.[1]);
  const isVector = Boolean(operator) || PGVECTOR_TYPE.test(sql) || createsVectorIndex(sql);
  return { read, isVector, operator };
}

/** Returns true when SQL is a pgvector query (not full-text, PostGIS, or trigram distance). */
export function isVectorOnlyQuery(text: unknown): boolean {
  try { return classifySql(text).isVector; } catch { return false; }
}

/** Reading a statement never keeps it from the database: one that cannot be read has the attributes of any query. */
export function queryAttributes(text: string, values: unknown): { name: string; attributes: Attributes } {
  try { return readAttributes(text, values); } catch {
    return { name: "pgvector query", attributes: { "db.system": "postgresql", "db.operation.name": "query", [SemanticConventions.FI_SPAN_KIND]: "VECTOR_DB" } };
  }
}

/** Best-effort metadata, not a SQL parser. Never export parameter or row contents. */
function readAttributes(text: string, values: unknown): { name: string; attributes: Attributes } {
  const { read, operator } = classifySql(text);
  const sql = read.code;
  const command = sql.trim().match(/^\w+/)?.[0].toLowerCase();
  const operation = operator && (command === "select" || command === "with")
    ? "vectorSearch"
    : ["insert", "update", "delete"].includes(command ?? "") ? command! : "query";
  // Preserve fi.span.kind=VECTOR_DB on every instrumented pg span for backward
  // compatibility with saved dashboards, filters, and alerts.
  const attributes: Attributes = {
    "db.system": "postgresql",
    "db.operation.name": operation,
    [SemanticConventions.FI_SPAN_KIND]: "VECTOR_DB",
  };
  try {
    const table = tableName(read);
    if (table) attributes["db.collection.name"] = table;
  } catch { /* Only the name is missing then. */ }
  if (operator) {
    attributes["db.operation.type"] = "vector_search";
    attributes["db.vector.distance_metric"] = metrics[operator];
    const params = Array.isArray(values) ? values : [];
    // Omit ambiguous metadata (e.g. several LIMIT clauses in a CTE).
    const limits = [...sql.matchAll(/\blimit\s+(\$\d+|\d+)\b/gi)];
    if (limits.length === 1) {
      const limit = limits[0][1];
      const value = limit.startsWith("$") ? params[Number(limit.slice(1)) - 1] : Number(limit);
      if ((typeof value === "number" || typeof value === "string") && /^\d+$/.test(String(value)) && Number.isSafeInteger(Number(value))) {
        attributes["db.vector.query.top_k"] = Number(value);
      }
    }
    // Inspect only the parameter used by a distance operator, not arbitrary array parameters.
    const vectorParam = sql.match(/<[-#=+~%]>\s*\$(\d+)/)?.[1];
    let value = vectorParam ? params[Number(vectorParam) - 1] : undefined;
    if (typeof value === "string" && value.length <= 1_000_000 && value.startsWith("[")) {
      try { value = JSON.parse(value); } catch { value = undefined; }
    }
    if (Array.isArray(value) && value.length > 0 && value.every((entry) => typeof entry === "number" && Number.isFinite(entry))) {
      attributes["db.vector.query.dimensions"] = value.length;
    }
  }
  return { name: `pgvector ${operation}`, attributes };
}
