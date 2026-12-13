import { Attributes } from "@opentelemetry/api";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";

const metrics: Record<string, string> = {
  "<->": "l2", "<#>": "inner_product", "<=>": "cosine",
  "<+>": "l1", "<~>": "hamming", "<%>": "jaccard",
};

// Unified pgvector query classifier used by both vectorOnly gating and span metadata.
const SQL_NON_CODE = /--[^\n]*|\/\*[\s\S]*?\*\/|\x27(?:\x27\x27|\\.|[^\x27\\])*\x27|"(?:""|[^"])*"|\$([a-zA-Z_][\w]*|)\$[\s\S]*?\$\1\$/g;
const PGVECTOR_OPERATOR = /<=>|<#>|<~>|<%>/;
const PGVECTOR_TYPE = /::\s*(?:halfvec|sparsevec|vector)\b|\b(?:vector|halfvec|sparsevec)\s*\(|\bCREATE\s+INDEX\b[^;]*\bUSING\s+(?:hnsw|ivfflat)\b/i;
const SHARED_OPERATOR = /<->|<\+>/;
const OTHER_DISTANCE = /\b(?:to_tsvector|to_tsquery|plainto_tsquery|phraseto_tsquery|websearch_to_tsquery|ST_[A-Za-z0-9_]+|similarity|word_similarity|strict_word_similarity|geography|geometry)\b|::\s*(?:tsvector|tsquery|geometry|geography|point|box|circle|lseg|path|polygon)\b/i;

function stripSqlLiteralsAndComments(text: string): string {
  return text.replace(SQL_NON_CODE, " ");
}

function classifySql(text: unknown): { sql: string; isVector: boolean; operator?: string } {
  if (typeof text !== "string" || !text) {
    return { sql: "", isVector: false };
  }
  const sql = stripSqlLiteralsAndComments(text);
  const hasPgvectorOp = PGVECTOR_OPERATOR.test(sql);
  const hasSharedOp = SHARED_OPERATOR.test(sql) && !OTHER_DISTANCE.test(sql);
  const operator = hasPgvectorOp
    ? sql.match(PGVECTOR_OPERATOR)?.[0]
    : hasSharedOp
      ? sql.match(SHARED_OPERATOR)?.[0]
      : undefined;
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
