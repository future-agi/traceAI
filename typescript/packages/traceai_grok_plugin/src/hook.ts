#!/usr/bin/env node
import { spawn } from "node:child_process";
import { resolveConfig, deliveryStatePath } from "@traceai/agent-core/config";
import { updateJson } from "@traceai/agent-core/files";
import type { DeliveryState, ResolvedConfig } from "@traceai/agent-core";
import { normalizeHook, record } from "./events.js";
import {
  abandonTurn,
  capture,
  finishTurn,
  type Guard,
} from "./capture.js";

const FINISH = "--finish-turn";
const HOOK_BUDGET_MS = 8000;
// Nobody waits for this process, and a busy machine needs most of this to load the SDK.
const FINISH_BUDGET_MS = 60000;

/** The hook exports the turn itself, because a container or job can end together with Grok.
 * Meanwhile a shell waits, which costs the hook almost no time. It reads the turn and then
 * each step of the hook. When Grok stops the hook, its stdin closes and the last step is not
 * "done"; only then it starts Node to finish the turn. Only paths, IDs and times cross stdin. */
const WAIT = `step=; IFS= read -r turn; while read -r next; do step=$next; done
[ "$step" = done ] || printf '%s' "$turn" | "$0" "$1" ${FINISH} "$step"`;
const guard = (cwd: unknown): Guard => (statePath, event) => {
  const child = spawn("/bin/sh", ["-c", WAIT, process.execPath, __filename], {
    detached: true,
    stdio: ["pipe", "ignore", "ignore"],
  });
  child.on("error", () => {});
  child.stdin.on("error", () => {});
  child.stdin.write(
    JSON.stringify({ statePath, event, cwd, pid: process.pid }) + "\n",
  );
  child.unref();
  return (step) => {
    child.stdin.write(step + "\n");
    if (step === "done") child.stdin.end();
  };
};

export async function main(): Promise<void> {
  const finishing = process.argv[2] === FINISH;
  let recordLoss = async (): Promise<void> => {};
  const deadline = setTimeout(
    () => {
      setTimeout(() => process.exit(0), finishing ? 10000 : 2000);
      void recordLoss().finally(() => process.exit(0));
    },
    finishing ? FINISH_BUDGET_MS : HOOK_BUDGET_MS,
  );
  deadline.unref();
  let size = 0;
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) {
    const b = Buffer.from(chunk);
    size += b.length;
    if (size > 256 * 1024) return;
    chunks.push(b);
  }
  const value = JSON.parse(Buffer.concat(chunks).toString("utf8")),
    cwd = record(value).cwd;
  const config = await resolveConfig({
    agent: "grok",
    projectDir:
      typeof cwd === "string" && cwd.startsWith("/") ? cwd : undefined,
  });
  const event = finishing ? value.event : normalizeHook(value, config);
  recordLoss = async () => {
    if (await abandonTurn()) await recordDrop(config, "TIMEOUT");
  };
  if (event)
    await (
      finishing
        ? finishTurn(value.statePath, event, config, {
            pid: value.pid,
            sending: process.argv[3] === "sending",
          })
        : capture(event, config, guard(cwd))
    ).catch(async (error) => {
      const code =
        error instanceof Error && /^[A-Z][A-Z0-9_]{0,80}$/.test(error.message)
          ? error.message
          : "LOCAL_CAPTURE_FAILED";
      await recordDrop(config, code);
    });
}
const recordDrop = (config: ResolvedConfig, code: string): Promise<void> =>
  updateJson<DeliveryState>(deliveryStatePath(config), (old) => ({
    binding: config.deliveryBinding,
    pending: 0,
    exported: old?.exported ?? 0,
    dropped: (old?.dropped ?? 0) + 1,
    activatedAt: old?.activatedAt,
    lastAcceptedAt: old?.lastAcceptedAt,
    lastError: code,
  })).catch(() => {});
if (require.main === module)
  main()
    .catch(() => {})
    .finally(() => {
      process.exitCode = 0;
    });
