// NFR-08. Runs once after every webServer has been stopped and all tests have
// finished. Removes this run's throwaway database file (and its -wal/-shm/-journal
// siblings) and the run-info.json e2e/prepare-run.mjs wrote for it -- reading the path
// from that same file rather than from process.env, since Playwright may run this
// hook in a process that never saw this run's in-memory values (see
// playwright.config.ts). On Windows, uvicorn may briefly still hold the db file open
// right as it's being stopped, so removal retries a few times with a short delay
// rather than failing the run over a file that clears a moment later (a future run's
// prepare-run.mjs sweep is the final backstop for anything left over regardless).
import { readFile, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const runInfoUrl = new URL("../.e2e/run-info.json", import.meta.url);

export default async function globalTeardown(): Promise<void> {
  let runInfo: { dbPath?: string };
  try {
    runInfo = JSON.parse(await readFile(runInfoUrl, "utf-8"));
  } catch {
    return; // Nothing to clean up if prepare-run.mjs never wrote it.
  }

  const dbPath = runInfo.dbPath;
  const paths = dbPath ? [dbPath, `${dbPath}-wal`, `${dbPath}-shm`, `${dbPath}-journal`] : [];
  paths.push(fileURLToPath(runInfoUrl));

  // Generous retries: on Windows, uvicorn's SQLite file handle can take a moment to
  // release after Playwright sends the termination signal, well after this hook
  // starts running.
  await Promise.all(
    paths.map((path) =>
      rm(path, { force: true, maxRetries: 20, retryDelay: 500 }).catch((err) => {
        console.error(`NFR-08 global-teardown: could not remove ${path}: ${err?.code ?? err}`);
      }),
    ),
  );
}
