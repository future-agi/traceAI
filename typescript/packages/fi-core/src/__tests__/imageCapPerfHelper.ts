import { capBase64Images } from "../trace/trace-config/imageCap";

const MB = 1024 * 1024;
const SLASH = String.fromCharCode(92);

/**
 * Deterministic single-pass escape-scan over 1 MB used to calibrate CPU speed
 * on the current runner so performance assertions do not depend on a fixed
 * millisecond constant.
 */
export function runReferenceScan(input: string): string {
  const parts: string[] = [];
  let start = 0;
  for (let i = 0; i < input.length; i++) {
    if (input.charCodeAt(i) === 92 && i + 1 < input.length) {
      if (i > start) parts.push(input.slice(start, i));
      parts.push(input[i + 1]);
      i += 1;
      start = i + 1;
    }
  }
  if (start < input.length) parts.push(input.slice(start));
  return parts.join("");
}

/**
 * Best CPU time (user + system, ms) across `runs` executions after one warmup
 * execution so cold JIT compilation does not skew the sample.
 */
export function bestCpuMs(fn: () => void, runs = 5): number {
  fn();
  let best = Infinity;
  for (let run = 0; run < runs; run++) {
    const before = process.cpuUsage();
    fn();
    const used = process.cpuUsage(before);
    best = Math.min(best, (used.user + used.system) / 1000);
  }
  return best;
}

/**
 * Warm up V8 JIT for both `capBase64Images` and `runReferenceScan` on small
 * inputs, then measure the runner's 1 MB reference scan cost once per suite.
 */
export function calibrateReferencePassMs(): number {
  const unit = SLASH + "u0041B" + SLASH + "/" + SLASH + "r" + SLASH + "n";
  const small = unit.repeat(4096);
  for (let i = 0; i < 4; i++) {
    runReferenceScan(small);
    capBase64Images("data:image/png;base64," + small, 1000);
    capBase64Images("ordinary " + small + " end", 1000);
  }
  const refInput = unit.repeat(Math.floor((MB - 64) / unit.length));
  return Math.max(1, bestCpuMs(() => {
    runReferenceScan(refInput);
  }, 5));
}
