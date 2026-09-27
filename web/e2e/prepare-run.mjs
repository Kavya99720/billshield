#!/usr/bin/env node
// NFR-08. Runs once, as a plain Node script, *before* `playwright test` starts (see
// package.json's "e2e" script) -- not as part of playwright.config.ts's own module
// body. Playwright re-evaluates playwright.config.ts independently in several
// processes (the root CLI, each test worker, and globalSetup/globalTeardown), so any
// random value generated inside that file would differ across them. Generating the
// run's secrets and throwaway-db path exactly once, here, and writing them to
// web/.e2e/run-info.json lets every one of those processes just read the same file
// back instead of trying to regenerate or share the value in-memory.
import { randomUUID } from "node:crypto";
import { mkdirSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const e2eDir = fileURLToPath(new URL("../.e2e/", import.meta.url)).replace(/[\\/]$/, "");
mkdirSync(e2eDir, { recursive: true });

// Best-effort sweep of anything left behind by an earlier, interrupted run (its own
// global-teardown never ran). A file still locked by an orphaned process is skipped,
// not fatal -- it will be swept again next time. Never touches anything outside
// web/.e2e/.
for (const name of readdirSync(e2eDir)) {
  if (/^e2e-.*\.db(-wal|-shm|-journal)?$/.test(name) || name === "run-info.json") {
    try {
      rmSync(`${e2eDir}/${name}`, { force: true });
    } catch {
      // Leave it for a future sweep.
    }
  }
}

function randomSecret() {
  // Well over SEC-20's 12-character minimum; never derived from or written to the
  // developer's .env.
  return `${randomUUID()}${randomUUID()}`;
}

const runId = randomUUID();
const dbPath = `${e2eDir.replace(/\\/g, "/")}/e2e-${runId}.db`;

const runInfo = {
  dbPath,
  dbUrl: `sqlite:///${dbPath}`,
  sessionSecret: randomSecret(),
  seedPasswordReviewer1: randomSecret(),
  seedPasswordReviewer2: randomSecret(),
  seedPasswordUploader1: randomSecret(),
  claudeBin: `${e2eDir.replace(/\\/g, "/")}/no-such-claude.exe`,
};

writeFileSync(`${e2eDir}/run-info.json`, JSON.stringify(runInfo, null, 2));
console.log(`NFR-08: wrote ${e2eDir}/run-info.json for this run`);
