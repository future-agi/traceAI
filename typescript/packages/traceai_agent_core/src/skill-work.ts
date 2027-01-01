/**
 * Internal test seam, not public API: this module is not re-exported from index.ts
 * and has no entry in the package exports map. It counts the owned-file work done by
 * recognition (SKILL-LOAD-EMITTER §3.2.3) so the required test suite can assert the
 * cost of a cache hit and a cache miss by counting work instead of wall time.
 * Counters only grow; tests read a before/after difference.
 */
export const skillWork = {
  /** Owned files whose stat was checked against the receipt. */
  checked: 0,
  /** Owned files read from disk and hashed (a cache miss or an untrusted entry). */
  hashed: 0,
};
