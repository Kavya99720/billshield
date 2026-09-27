// NFR-08: one browser end-to-end test, run against a throwaway backend on its own
// port and its own gitignored SQLite database -- never billshield.db, never the
// developer's .env.
//
// The run's secrets and db path are generated once by e2e/prepare-run.mjs (run first
// by the "e2e" npm script, before this config is loaded) and written to
// web/.e2e/run-info.json. This file only *reads* that file rather than generating
// values itself, because Playwright independently re-evaluates this module in several
// separate processes (the root CLI, each test worker, and globalSetup/globalTeardown)
// -- a value generated here would come out different in each of them.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig, devices } from "@playwright/test";

const webRoot = import.meta.dirname;
const repoRoot = fileURLToPath(new URL("..", import.meta.url)).replace(/[\\/]$/, "");
const e2eDir = `${webRoot.replace(/\\/g, "/")}/.e2e`;

const runInfo = JSON.parse(readFileSync(`${e2eDir}/run-info.json`, "utf-8"));

const pythonBin =
  process.platform === "win32"
    ? `${repoRoot}/.venv/Scripts/python.exe`
    : `${repoRoot}/.venv/bin/python`;

const backendEnv = {
  ...process.env,
  PYTHONPATH: repoRoot,
  DATABASE_URL: runInfo.dbUrl,
  SESSION_SECRET: runInfo.sessionSecret,
  SESSION_TTL_MINUTES: "480",
  SESSION_COOKIE_SECURE: "false",
  LOGIN_MAX_FAILURES: "5",
  LOGIN_WINDOW_MINUTES: "15",
  SEED_PASSWORD_REVIEWER_1: runInfo.seedPasswordReviewer1,
  SEED_PASSWORD_REVIEWER_2: runInfo.seedPasswordReviewer2,
  SEED_PASSWORD_UPLOADER_1: runInfo.seedPasswordUploader1,
  // A path that does not exist: ClaudeCliProvider.complete() fails immediately
  // (FileNotFoundError), so POST /cases/{id}/analyse fails fast into
  // analysis_partial (AI-06) with no network call and no real LLM (NFR-08).
  CLAUDE_BIN: runInfo.claudeBin,
};

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 30_000,
  globalTeardown: "./e2e/global-teardown.ts",
  use: {
    baseURL: "http://localhost:5174",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      // Both `-m scripts...` invocations (not `python scripts/seed_reviewers.py`)
      // and PYTHONPATH=<repo root> above so the backend resolves `app` and `scripts`
      // the same way regardless of the caller's shell or cwd (verified by running
      // once with PYTHONPATH unset in the ambient environment).
      command: [
        `"${pythonBin}" -m scripts.seed_reviewers`,
        `"${pythonBin}" -m scripts.seed_samples`,
        `"${pythonBin}" -m uvicorn app.main:app --port 8001`,
      ].join(" && "),
      cwd: repoRoot,
      env: backendEnv,
      url: "http://localhost:8001/health",
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      // Direct path to vite's bin, not `npx vite`: npx wraps the actual vite process
      // in an extra layer that Windows' taskkill-based tree-kill has been observed to
      // leave behind, which then keeps this webServer alive well past the point
      // Playwright believes it has stopped (see the teardown retry comment above).
      command: `"${process.execPath}" ${webRoot}/node_modules/vite/bin/vite.js --port 5174 --strictPort`,
      cwd: webRoot,
      env: { ...process.env, BILLSHIELD_API_PROXY_TARGET: "http://localhost:8001" },
      url: "http://localhost:5174",
      reuseExistingServer: false,
      timeout: 30_000,
    },
  ],
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
