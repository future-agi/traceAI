const fs = require('node:fs');
// tsc does not emit privacy.json (it is not in any tsconfig include), so these byte-exact copies are
// the only ones: a consumer's `tsc --build` reference to fi-core cannot reserialize them.
for (const dir of ['dist/src', 'dist/esm', 'dist/esnext']) {
  fs.copyFileSync('src/privacy.json', `${dir}/privacy.json`);
}
// The ESM shims re-export exactly the compiled CommonJS module's export names, so a new runtime export
// cannot go missing from the ESM entry points.
const runtimeExports = Object.keys(require('../dist/src/privacy-runtime.js'));
if (!runtimeExports.length || !runtimeExports.every(name => /^[A-Za-z_$][\w$]*$/.test(name))) throw new Error('postbuild: unexpected privacy-runtime exports');
const metadataExports = Object.keys(require('../dist/src/runtime-metadata.js'));
if (!metadataExports.length || !metadataExports.every(name => /^[A-Za-z_$][\w$]*$/.test(name))) throw new Error('postbuild: unexpected runtime-metadata exports');
const textRuleExports = Object.keys(require('../dist/src/privacy-text-rule.js'));
if (!textRuleExports.length || !textRuleExports.every(name => /^[A-Za-z_$][\w$]*$/.test(name))) throw new Error('postbuild: unexpected privacy-text-rule exports');
for (const dir of ['dist/esm', 'dist/esnext']) {
  fs.writeFileSync(`${dir}/package.json`, '{"type":"module"}\n');
  // Internal admission evidence must have one identity across require/import,
  // like the privacy runtime's existing typed session bindings.
  // Every export, including span marks and the standalone-start flag, shares one instance.
  fs.writeFileSync(`${dir}/runtime-metadata.js`, `export { ${metadataExports.join(', ')} } from "../src/runtime-metadata.js";\n`);
  // The switch that the privacy runtime reads is one object, too.
  fs.writeFileSync(`${dir}/privacy-text-rule.js`, `export { ${textRuleExports.join(', ')} } from "../src/privacy-text-rule.js";\n`);
  // Keep a single implementation across module formats, and avoid Node's JSON
  // import-attribute requirement. Browser bundlers can still inline this leaf.
  for (const name of ['privacy', 'privacy-runtime']) {
    fs.writeFileSync(`${dir}/${name}.js`, `export { ${runtimeExports.join(', ')} } from "../src/privacy-runtime.js";\n`);
  }
}
