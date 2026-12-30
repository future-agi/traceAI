import { readFileSync } from "node:fs";
import path from "node:path";

// An application on @opentelemetry/api 1.10 must share its copy with these packages. A second copy of 1.9 would
// register the provider for itself: the API of 1.10 does not read it, and the application's own spans are lost.
test.each(["fi-core", "traceai_vitest_evals"])("%s accepts every @opentelemetry/api 1.x from 1.9 on", (directory) => {
  const manifest = JSON.parse(readFileSync(path.resolve(__dirname, "../../..", directory, "package.json"), "utf8"));
  expect(manifest.dependencies["@opentelemetry/api"]).toBe("^1.9.0");
});
