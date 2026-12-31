import { Attributes } from "@opentelemetry/api";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";

const metrics: Record<string, string> = {
  "<->": "l2", "<#>": "inner_product", "<=>": "cosine",
  "<+>": "l1", "<~>": "hamming", "<%>": "jaccard",
};

// Unified pgvector query classifier used by both vectorOnly gating and span metadata.
// It runs on SQL with comments and quoted identifiers blanked out. A string literal
// (single- or dollar-quoted) is kept as an empty placeholder: '[]' for a vector
// literal (text starting with "["), '' otherwise, so the operand shape stays visible.
const SQL_NON_CODE = /--[^\n]*|\/\*[\s\S]*?\*\/|\x27(?:\x27\x27|\\.|[^\x27\\])*\x27|"(?:""|[^"])*"|\$([a-zA-Z_][\w]*|)\$[\s\S]*?\$\1\$/g;
// pgvector-only distance operators: cosine, L1, Hamming and Jaccard.
const PGVECTOR_OPERATOR = /<=>|<\+>|<~>|<%>/;
// A cast to, or constructor of, a pgvector type (tsvector is full-text search), or a
// pgvector index.
const PGVECTOR_TYPE = /::\s*(?:vector|halfvec|sparsevec)\b|\b(?:vector|halfvec|sparsevec)\s*\(|\bCREATE\s+INDEX\b[^;]*\bUSING\s+(?:hnsw|ivfflat)\b/i;
// L2 and inner-product distance share their operators with PostGIS and pg_trgm. They
// count only on their own, not inside the longer pg_trgm word-distance operators
// (<<->, <->>, <<<->, <->>>) or the PostGIS box-distance operators (<<->>, <<#>>).
const SHARED_OPERATOR = /(?:^|[^<])(<->|<#>)(?!>)/;
// PostGIS functions, geometric casts, a typed geometric literal or a text literal as
// the other operand, trigram similarity functions, and full-text search functions.
const OTHER_DISTANCE = /\bst_\w+\s*\(|::\s*(?:geometry|geography|box2d|box3d|box|point|polygon|circle)\b|(?:<->|<#>)\s*(?:geometry|geography|box2d|box3d|box|point|polygon|circle)\s*'|\b(?:strict_word_|word_)?similarity\s*\(|(?:<->|<#>)\s*'(?!\s*\[)|\w*to_ts(?:vector|query)\s*\(|::\s*ts(?:vector|query)\b/i;

function stripSqlLiteralsAndComments(text: string): string {
  return text.replace(SQL_NON_CODE, (match: string) => {
    const body = match.startsWith("\x27") ? match.slice(1)
      : match.startsWith("$") ? match.slice(match.indexOf("$", 1) + 1) : undefined;
    if (body === undefined) return " ";
    return /^\s*\[/.test(body) ? "\x27[]\x27" : "\x27\x27";
  });
}

/**
 * The table a statement reads or writes first. Undefined when that is not certain from the text: a function such as
 * `extract(... from ...)`, a subquery, a table function, a name of the query's own WITH, or nothing at all.
 * Texts and comments are blank here and a quoted name is only its number, so nothing in them can be taken for SQL.
 */
function tableName(text: string): string | undefined {
  const quoted: string[] = [];
  const code = text.replace(SQL_NON_CODE, match => (match.startsWith('"') ? `"${quoted.push(match.slice(1, -1).replace(/""/g, '"')) - 1}"` : stripSqlLiteralsAndComments(match)));
  // Text that is not blank for sure: an open or escaped quote, a comment in a comment.
  if (/['"\\]|\/\*|\*\/|\$\w*\$/.test(code.replace(/'(?:\[\])?'|"\d+"/g, ""))) return undefined;
  if (!/^[\s(]*(?:explain\b[^;]*?\b)?(?:select|with|insert|update|delete|merge)\b/i.test(code)) return undefined;
  // FROM is also a part of these functions and of a comparison, UPDATE of a row lock.
  const sql = code.replace(/\b(?:extract|substring|trim|overlay)\s*\((?:[^()]|\([^()]*\))*\)|\bdistinct\s+from\b|\bfor\s+(?:no\s+key\s+)?update\b/gi, " ");
  if (/\b(?:extract|substring|trim|overlay)\s*\(/i.test(sql)) return undefined;
  const name = String.raw`(?:"\d+"|[a-z_\x80-\uffff][\w$\x80-\uffff]*)`;
  const read = (part: string) => (part.startsWith('"') ? quoted[Number(part.slice(1, -1))] : part);
  const match = new RegExp(String.raw`\b(from|into|update)\s+(?:only\s+)?(${name}(?:\s*\.\s*${name})*)(?=\s*(\()?)`, "i").exec(sql);
  if (!match) return undefined;
  const [, keyword, path, call] = match;
  if (call && !/^into$/i.test(keyword)) return undefined; // A function; INSERT INTO docs(id) names its columns.
  const parts = path.match(new RegExp(name, "gi"))!, part = parts[parts.length - 1], table = read(part);
  if (/\bwith\b/i.test(sql)) {
    const own = sql.matchAll(new RegExp(String.raw`(?:\bwith\s+(?:recursive\s+)?|,\s*)(${name})\s*(?:\([^()]*\)\s*)?as\b`, "gi"));
    for (const [, other] of own) if (read(other).toLowerCase() === table.toLowerCase()) return undefined;
  }
  return /^(?:lateral|select|values|unnest|set|where)$/i.test(part) ? undefined : table;
}

function classifySql(text: unknown): { sql: string; isVector: boolean; operator?: string } {
  if (typeof text !== "string" || !text) {
    return { sql: "", isVector: false };
  }
  const sql = stripSqlLiteralsAndComments(text);
  const operator = sql.match(PGVECTOR_OPERATOR)?.[0]
    ?? (OTHER_DISTANCE.test(sql) ? undefined : sql.match(SHARED_OPERATOR)?.[1]);
  const isVector = Boolean(operator) || PGVECTOR_TYPE.test(sql);
  return { sql, isVector, operator };
}

/** Returns true when SQL is a pgvector query (not full-text, PostGIS, or trigram distance). */
export function isVectorOnlyQuery(text: unknown): boolean {
  return classifySql(text).isVector;
}

/** Best-effort metadata, not a SQL parser. Never export parameter or row contents. */
export function queryAttributes(text: string, values: unknown): { name: string; attributes: Attributes } {
  const { sql, operator } = classifySql(text);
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
  const table = tableName(text);
  if (table) attributes["db.collection.name"] = table;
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
