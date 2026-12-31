/** @internal Whether the credential pair rule and the vocabulary words of privacy.json are read inside texts.
 *
 * Off: credential handling inside texts is as in `@traceai/fi-core` 1.4.2. It is not a setting: no environment variable, option or
 * package export reaches it. privacy-runtime reads it on every call, so a test can turn it on and off in one process. Secrets registered
 * by the name of an environment variable (`seedSecrets`) are decided when they are registered. */
export const textRule = { on: false };
