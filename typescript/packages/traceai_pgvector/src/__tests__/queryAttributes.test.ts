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

  test("reads a long statement in a short time", () => {
    for (const part of ["from ", 'from "', "with a as (", "extract(", "a.b.", "'a' ", "from a . "]) {
      const start = performance.now();
      queryAttributes(`SELECT ${part.repeat(200_000 / part.length)}`, []);
      expect(performance.now() - start).toBeLessThan(1_000);
    }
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
