/** @internal Whether the credential pair rule and the vocabulary words of privacy.json are read inside texts.
 *
 * Off: credential handling inside texts is as in `@traceai/fi-core` 1.4.2. It is not a setting: no environment variable, option or
 * package export reaches it. privacy-runtime reads it on every call, so a test can turn it on and off in one process. Secrets registered
 * by the name of an environment variable (`seedSecrets`) are decided when they are registered. */
export const textRule = { on: false };

/** @internal Reads a text with the rule on where `on` is set. Only for a synchronous read of plain text: nothing of the application
 * runs inside `read`, and the rule is back in its state when it returns or throws. */
export function withTextRule<T>(on: boolean, read: () => T): T {
  if (!on || textRule.on) return read();
  textRule.on = true;
  try { return read(); } finally { textRule.on = false; }
}
