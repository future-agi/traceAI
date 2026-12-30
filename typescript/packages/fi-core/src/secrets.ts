import { longEnoughSecret, isCredentialName, isRedactionMarker, isSchemeMarker } from "./privacy-runtime";

/** A redaction marker, alone or after a credential scheme word ("Bearer [REDACTED]"): it stands for a value already hidden. */
const hiddenMarker = (value: unknown): boolean => isRedactionMarker(value) || isSchemeMarker(value);

/** Cross-copy protocol: keep this interface stable for embedded and installed agents. */
interface SecretRegistry {
  register(value: unknown): void;
  values(): readonly string[];
  fail?(): void;
}
const KEY = Symbol.for("traceai.secrets");
function registry(): SecretRegistry {
  const root = globalThis as typeof globalThis & { [KEY]?: SecretRegistry };
  const existing = root[KEY];
  if (existing) return existing;
  // Recency is the last registration/transport observation, not an export read.
  const lru = new Map<string, true>();
  let snapshot: readonly string[] | undefined, failed = false;
  const holder: SecretRegistry = Object.freeze({
    register(value: unknown) {
      if (typeof value !== "string" || !longEnoughSecret(value) || value === "<redacted>" || hiddenMarker(value)) return;
      const known = lru.delete(value);
      lru.set(value, true);
      if (!known) snapshot = undefined;
      if (lru.size > 1024) { lru.delete(lru.keys().next().value!); snapshot = undefined; }
    },
    values() {
      if (failed) throw new Error("Privacy credential discovery incomplete");
      return snapshot ??= Object.freeze([...lru.keys()].sort((a, b) => b.length - a.length));
    },
    // Unknown credentials may be echoed by any later span. A process-wide latch,
    // not a request-local flag, makes all copies' export boundaries fail closed.
    fail() { failed = true; },
  });
  Object.defineProperty(root, KEY, { value: holder, configurable: true });
  return holder;
}
/** Register an extra known credential. Non-strings, values shorter than eight characters, the placeholder and bracketed
 * redaction markers ([REDACTED], [REDACTED_EMAIL], ..., alone or after a scheme word such as "Bearer") are ignored.
 * Values are private, process-local, and shared by all copies of fi-core and the Node agent.
 */
export function registerSecret(value: unknown): void {
  // Checked here too: a holder created by an earlier copy of fi-core keeps that copy's register().
  if (hiddenMarker(value)) return;
  registry().register(value);
}
// The last snapshot read and the same snapshot without redaction markers. A holder created by an earlier copy of fi-core can
// still hold one; a snapshot without any is returned as it is, so callers that key work on the snapshot keep that identity.
let markerFreeFrom: readonly string[] | undefined, markerFree: readonly string[] = [];
/** @internal Export-boundary snapshot; never include it in diagnostics or errors. */
export function getRegisteredSecrets(): readonly string[] {
  const values = registry().values();
  if (values !== markerFreeFrom || !Object.isFrozen(values)) {
    markerFree = values.some(hiddenMarker) ? Object.freeze(values.filter(value => !hiddenMarker(value))) : values;
    markerFreeFrom = values;
  }
  return markerFree;
}
/** @internal Irrecoverable transport discovery failure: future FI exports retain only identity/timing. */
export function markSecretDiscoveryFailed(): void {
  const holder = registry();
  if (holder.fail) { holder.fail(); return; }
  // A previously loaded copy may know only register/values. Replace its public
  // holder with a fail-closed adapter, preserving the one original bounded store.
  // Older getRegisteredSecrets implementations also look up this symbol each time.
  Object.defineProperty(globalThis, KEY, { configurable: true, value: Object.freeze({
    register(value: unknown) { holder.register(value); },
    values(): readonly string[] { throw new Error("Privacy credential discovery incomplete"); },
    fail() {},
  }) });
}
const SHORT_WORD = /(?<![a-z0-9])(?:pwd|pass|passphrase|passcode|pin)(?![a-z0-9])/gi;
const ENDS_IN_SHORT_WORD = /(?<![a-z0-9])(?:pwd|pass|passphrase|passcode|pin)$/i;
const PATH_START = /^(?:[\\/~.]|[A-Za-z]:[\\/])/;
/** A setting, whatever its name: a switch, the kind of environment, this machine, or a web address without user, path and query. */
const PLAIN_VALUE = /^(?:production|development|disabled|required|optional|undefined|(?:localhost|127\.0\.0\.1)(?::\d+)?|https?:\/\/[^\s\/\\?#@]+\/?)$/i;
/** A variable that names a file or folder, when it holds a path: SSH_AUTH_SOCK, SSL_KEY_FILE. */
const PLACE_NAME = /(?:_(?:sock|socket|file|dir|directory|folder)|^google_application_credentials)$/i;
/** Ordinary words with a credential pattern in them; the rest of the name decides (MONKEY_API_KEY is a secret). */
const ORDINARY_WORD = /(?<![a-z0-9])(?:keyboard|monkey|keywords?|tokenizers?|authors?|xauthority)(?![a-z0-9])/gi;
/** Whether the value of an environment variable is a secret. A short word counts only as the last word of the name, and never
 * for a path: DB_PASS and MYSQL_PWD hold a secret, SINGLE_PASS_MODE does not, and PWD is the name every shell gives the
 * current folder. */
function isSecretVariable(variable: string, value: string | undefined): boolean {
  if (PLAIN_VALUE.test(value ?? "") || PLACE_NAME.test(variable) && PATH_START.test(value ?? "")) return false;
  const name = variable.replace(ORDINARY_WORD, "");
  if (!isCredentialName(name, "environment")) return false;
  if (isCredentialName(name.replace(SHORT_WORD, ""), "environment")) return true; // another word of the name says so
  return ENDS_IN_SHORT_WORD.test(name) && !PATH_START.test(value ?? "");
}
/** @internal Seed once at agent initialization, including credentials passed as code options. */
export function seedSecrets(env: Record<string, string | undefined>, configured: readonly unknown[] = []): void {
  for (const value of configured) registerSecret(value);
  for (const [name, value] of Object.entries(env)) if (isSecretVariable(name, value)) registerSecret(value);
}
