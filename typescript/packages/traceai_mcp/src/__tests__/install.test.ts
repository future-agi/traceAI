// eslint-disable-next-line @typescript-eslint/no-var-requires
const manifest = require("../../package.json");

// Applications import these packages and list only @traceai/mcp.
test("an install brings the core packages and the MCP SDK", () => {
  expect(Object.keys(manifest.dependencies)).toEqual(expect.arrayContaining(["@traceai/fi-core", "@traceai/fi-semantic-conventions"]));
  expect(manifest.peerDependencies["@modelcontextprotocol/sdk"]).toBe("^1.10.2");
  expect(manifest.peerDependenciesMeta["@modelcontextprotocol/sdk"]?.optional).toBeUndefined();
  // Only applications on the split packages need it.
  expect(manifest.peerDependenciesMeta["@modelcontextprotocol/server"].optional).toBe(true);
});
