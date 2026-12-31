import { isVectorOnlyQuery, queryAttributes } from "../queryAttributes";

describe("vector query metadata", () => {
  test.each([
    ["<->", "l2"], ["<#>", "inner_product"], ["<=>", "cosine"],
    ["<+>", "l1"], ["<~>", "hamming"], ["<%>", "jaccard"],
  ])("detects %s", (operator, metric) => {
    expect(queryAttributes(`SELECT id FROM docs ORDER BY embedding ${operator} $1 LIMIT 10`, [[1, 2]]).attributes).toMatchObject({
      "fi.span.kind": "VECTOR_DB",
      "db.vector.distance_metric": metric,
      "db.vector.query.top_k": 10,
      "db.vector.query.dimensions": 2,
    });
  });

  test.each([
    "SELECT '<=>'", 'SELECT "<->"', "SELECT $$<#>$$", "SELECT $text$<->$text$",
    "SELECT 1 -- <=>", "SELECT 1 /* <=> */", "SELECT 'it''s <=>'",
  ])("ignores syntax inside literals and comments: %s", (sql) => {
    const { name, attributes } = queryAttributes(sql, []);
    expect(name).toBe("pgvector query");
    expect(attributes["fi.span.kind"]).toBe("VECTOR_DB");
    expect(attributes["db.operation.type"]).toBeUndefined();
    expect(attributes["db.vector.distance_metric"]).toBeUndefined();
  });

  test.each(["insert", "update", "delete"])("retains %s classification", (operation) => {
    const { name, attributes } = queryAttributes(`${operation} FROM docs`, []);
    expect(name).toBe(`pgvector ${operation}`);
    expect(attributes["db.operation.name"]).toBe(operation);
    expect(attributes["fi.span.kind"]).toBe("VECTOR_DB");
    expect(attributes["db.operation.type"]).toBeUndefined();
  });

  test("explicit vector insert is vector data, not a vector search", () => {
    const { attributes } = queryAttributes("INSERT INTO docs VALUES ($1::vector)", ["[1,2]"]);
    expect(attributes["fi.span.kind"]).toBe("VECTOR_DB");
    expect(attributes["db.operation.type"]).toBeUndefined();
  });

  test("selects the vector parameter instead of an unrelated numeric array", () => {
    const { attributes } = queryAttributes("SELECT id FROM docs WHERE id = ANY($1) ORDER BY embedding <-> $2 LIMIT $3", [[1, 2, 3, 4], "[0.1,0.2]", "5"]);
    expect(attributes["db.vector.query.dimensions"]).toBe(2);
    expect(attributes["db.vector.query.top_k"]).toBe(5);
    expect(attributes["db.collection.name"]).toBe("docs");
  });

  test.each([
    ["SELECT id FROM docs ORDER BY embedding <=> $1 LIMIT 5", "docs"],
    ["select * from Docs d join other o on true", "Docs"],
    ["INSERT INTO docs(id, e) VALUES ($1, $2::vector)", "docs"],
    ["INSERT INTO docs SELECT * FROM staging", "docs"],
    ["UPDATE docs SET e = $1", "docs"],
    ["DELETE FROM ONLY docs WHERE id = $1", "docs"],
    ["SELECT * FROM sales.docs", "docs"],
    ['SELECT * FROM "Sales" . "My ""docs"""', 'My "docs"'],
    ["SELECT extract(epoch from created_at), a IS DISTINCT FROM b FROM docs", "docs"],
    ["SELECT 'private from literal', $$from literal$$ /* from comment */ FROM docs -- from comment", "docs"],
    ["WITH near AS (SELECT * FROM docs ORDER BY e <=> $1) SELECT * FROM near", "docs"],
    ['WITH "Near" AS (SELECT * FROM docs) SELECT * FROM "Near"', "docs"],
    ["EXPLAIN ANALYZE SELECT * FROM docs", "docs"],
    ['SELECT "date from start", "last update time", "trim(" FROM docs', "docs"],
    ['SELECT * FROM "select"', "select"],
  ])("names the table: %s", (sql, table) => {
    expect(queryAttributes(sql, []).attributes["db.collection.name"]).toBe(table);
  });

  test.each([
    "SELECT 1", "", "SELECT * FROM (SELECT 1) x", "SELECT * FROM unnest($1)", "SELECT * FROM search_docs ($1)",
    "WITH near AS (SELECT 1) SELECT * FROM near", 'WITH "near" AS (SELECT 1) SELECT * FROM near', 'SELECT "date from start"', "WITH RECURSIVE a(x) AS (SELECT 1), b AS (SELECT 2) SELECT * FROM b",
    "SELECT * FROM (SELECT 1) x FOR UPDATE SKIP LOCKED", "SELECT substring(lower(trim(a)) from place)",
    "REVOKE ALL ON docs FROM private_role", "COPY docs FROM STDIN", "SET role from_private",
    // Not certain what is a literal or a comment here.
    "SELECT 'open from private", String.raw`SELECT 'a\', 'from private', 'b'`, "SELECT 1 /* /* a */ from private */", 'SELECT "open from private',
  ])("leaves an uncertain table name out: %s", sql => {
    expect(queryAttributes(sql, []).attributes["db.collection.name"]).toBeUndefined();
  });

  test.each([
    [String.raw`SELECT 'C:\' AS p, 'x from private_word --' AS n FROM docs`],
    [String.raw`SELECT 'C:\' AS p, 'x from private_word' AS n FROM docs -- it's a note`],
  ])("leaves the name out when it is not certain where a plain literal ends: %s", sql => {
    expect(queryAttributes(sql, []).attributes["db.collection.name"]).toBeUndefined();
  });

  test.each([
    [String.raw`SELECT E'it\'s from here', e'\\' FROM docs`, "docs"],
    [String.raw`SELECT 'C:\dir\', name FROM docs`, undefined],
    [String.raw`SELECT 'C:\dir\file' FROM docs`, "docs"],
  ])("reads backslashes in a literal: %s", (sql, table) => {
    expect(queryAttributes(sql, []).attributes["db.collection.name"]).toBe(table);
  });

  const MB = 1_000_000;
  test.each([
    ["one text", `'${"x".repeat(12 * MB)}'`, true],
    ["a text in dollar quotes", `$$${"it's ".repeat(4 * MB)}$$`, true],
    ["a text in JSON", `'${'{"a":"b"} '.repeat(2 * MB)}'`, true],
    // Only the start of these is read.
    ["a text with a quote in every word", `'${"it''s ".repeat(4 * MB)}'`, false],
    ["a text with a backslash in every word", `E'${"a\\\\b\\n ".repeat(3 * MB)}'`, false],
    ["many texts", `'a'${", 'a'".repeat(MB)}`, false],
    ["many numbers", `1${", 1".repeat(4 * MB)}`, false],
  ])("reads a statement with %s", (_name, value, whole) => {
    const start = performance.now();
    const { attributes } = queryAttributes(`INSERT INTO files(body, e) VALUES (${value}, '[1,2]'::vector) RETURNING e <=> $1`, []);
    expect(attributes).toMatchObject({ "db.collection.name": "files", "db.operation.name": "insert" });
    expect(attributes["db.vector.distance_metric"]).toBe(whole ? "cosine" : undefined);
    expect(isVectorOnlyQuery(`SELECT ${value}`)).toBe(false);
    expect(performance.now() - start).toBeLessThan(4_000);
  });

  test("a name at the end of the part that is read is left out", () => {
    for (const [padding, table] of [[900_000, "documents"], [999_980, undefined], [1_100_000, undefined]] as const) {
      expect(queryAttributes(`SELECT 1${" ".repeat(padding)}FROM documents WHERE ${"1 = 1 AND ".repeat(200_000)} true`, []).attributes["db.collection.name"]).toBe(table);
    }
  });

  test("an error while it reads a statement does not leave the function", () => {
    const values = Object.defineProperty([], "0", { get() { throw new Error("private value"); } });
    expect(queryAttributes("SELECT id FROM docs ORDER BY e <=> $1", values)).toEqual({
      name: "pgvector query", attributes: { "db.system": "postgresql", "db.operation.name": "query", "fi.span.kind": "VECTOR_DB" },
    });
    // Brackets inside brackets can still need more stack than there is.
    expect(queryAttributes(`SELECT trim(${"(1),".repeat(8 * MB)}(1)) FROM docs`, []).name).toBe("pgvector query");
  });

  test("reads a long statement in a short time", () => {
    for (const part of ["'\\'", "$a$ $b", "/* ", "' \\"]) {
      const start = performance.now();
      queryAttributes(`SELECT ${part.repeat(4 * MB / part.length)}`, []);
      expect(performance.now() - start).toBeLessThan(3_000);
    }
    for (const part of ["from ", 'from "', "with a as (", "extract(", "a.b.", "'a' ", "from a . ", "a", "create index ", "using ", "st_", "$1"]) {
      const start = performance.now();
      queryAttributes(`SELECT ${part.repeat(800_000 / part.length)}`, []);
      expect(performance.now() - start).toBeLessThan(1_000);
    }
  });

  test("reads a file next to a text that ends with a backslash in a short time", () => {
    const start = performance.now();
    const { attributes } = queryAttributes(String.raw`INSERT INTO files (folder, data) VALUES ('C:\scans\', '${"ab".repeat(MB)}')`, []);
    expect(attributes["db.operation.name"]).toBe("insert");
    expect(performance.now() - start).toBeLessThan(1_000);
  });

  test.each([
    ["CREATE INDEX ON docs USING hnsw (embedding vector_l2_ops)", true],
    ["create  index\nif not exists i on docs using ivfflat (embedding)", true],
    ["SELECT 1; CREATE INDEX ON docs USING hnsw (embedding)", true],
    ["CREATE INDEX ON docs (id); SELECT * FROM a JOIN b USING (hnsw)", false],
    ["CREATE INDEX ON docs (id); SELECT 'x' AS y USING hnsw", false],
    ["CREATE INDEX ON docs USING gin (body)", false],
  ])("knows a statement that creates a vector index: %s", (sql, vector) => {
    expect(isVectorOnlyQuery(sql)).toBe(vector);
  });

  test("a comment ends at a carriage return", () => {
    expect(queryAttributes("SELECT id -- it's\r, 'from private_word' FROM docs", []).attributes["db.collection.name"]).toBe("docs");
  });

  test("omits ambiguous limits and nonnumeric vector contents", () => {
    const { attributes } = queryAttributes("WITH candidates AS (SELECT * FROM docs LIMIT 100) SELECT * FROM candidates ORDER BY embedding <-> $1 LIMIT 10", ["[\"private\"]"]);
    expect(attributes["db.vector.query.top_k"]).toBeUndefined();
    expect(attributes["db.vector.query.dimensions"]).toBeUndefined();
    expect(JSON.stringify(attributes)).not.toContain("private");
  });

  test.each([
    ["SELECT '<=>'", false],
    ["SELECT 1 /* <-> */", false],
    ["SELECT name FROM users ORDER BY name <<-> $1", false],
    ["SELECT name FROM places ORDER BY geom <<#>> $1", false],
    ["SELECT name FROM places ORDER BY geom <#> $1::geometry", false],
    ["SELECT name FROM users ORDER BY name <-> 'jon'", false],
    ["SELECT id FROM shops ORDER BY location <-> point '(1,2)'", false],
    ["SELECT id FROM docs ORDER BY embedding <=> $1", true],
    ["SELECT id FROM docs ORDER BY embedding <-> $1", true],
    ["SELECT id FROM docs ORDER BY embedding <#> '[0.1,0.2]'", true],
    ["SELECT id FROM docs ORDER BY embedding <+> $1::halfvec(2)", true],
  ])("vectorOnly gate and vector search metadata agree: %s", (sql, vector) => {
    const { name, attributes } = queryAttributes(sql, []);
    expect(isVectorOnlyQuery(sql)).toBe(vector);
    expect(attributes["db.operation.type"] === "vector_search").toBe(vector);
    expect(name).toBe(vector ? "pgvector vectorSearch" : "pgvector query");
  });
});
