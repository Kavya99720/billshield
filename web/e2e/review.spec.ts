// SYNTHETIC data only (POLICY §1). NFR-08: exercises FR-36 (approve/reject) and FR-37
// (draft letter) against the throwaway backend playwright.config.ts starts on :8001,
// using only the seeded synthetic accounts (scripts/seed_reviewers.py) and a synthetic
// sample bill (samples/bills/demo_private_bill.json). It reviews only the two cases it
// uploads for itself in this run.
import { readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { expect, request, test } from "@playwright/test";
import { formatPaise } from "../src/money";
import type { CaseDetailOut, MeOut, PolicyOut } from "../src/api/types";

const BASE_URL = "http://localhost:5174";
const BILL_PATH = fileURLToPath(new URL("../../samples/bills/demo_private_bill.json", import.meta.url));

// Read back from web/.e2e/run-info.json, written once by e2e/prepare-run.mjs before
// Playwright starts (see playwright.config.ts's header comment for why this is a file
// on disk rather than a shared in-memory value or an inherited process.env var).
const runInfo = JSON.parse(readFileSync(fileURLToPath(new URL("../.e2e/run-info.json", import.meta.url)), "utf-8")) as {
  seedPasswordReviewer1: string;
  seedPasswordUploader1: string;
};
const REVIEWER_PASSWORD = runInfo.seedPasswordReviewer1;
const UPLOADER_PASSWORD = runInfo.seedPasswordUploader1;

async function apiLogin(ctx: Awaited<ReturnType<typeof request.newContext>>, username: string, password: string) {
  const response = await ctx.post("/api/auth/login", { data: { username, password } });
  expect(response.ok(), `login as ${username} failed: ${await response.text()}`).toBeTruthy();
  return (await response.json()) as MeOut;
}

async function uploadAndAnalyse(
  ctx: Awaited<ReturnType<typeof request.newContext>>,
  csrfToken: string,
): Promise<number> {
  const policiesResponse = await ctx.get("/api/policies");
  expect(policiesResponse.ok()).toBeTruthy();
  const policies = (await policiesResponse.json()) as PolicyOut[];
  const privatePolicy = policies.find((p) => p.scheme === "PRIVATE");
  expect(privatePolicy, "no PRIVATE policy loaded by scripts/seed_samples.py").toBeTruthy();

  const bill = JSON.parse(await readFile(BILL_PATH, "utf-8"));
  const createResponse = await ctx.post("/api/cases", {
    headers: { "X-CSRF-Token": csrfToken },
    data: { policy_id: privatePolicy!.id, bill },
  });
  expect(createResponse.status(), await createResponse.text()).toBe(201);
  const created = (await createResponse.json()) as { id: number };

  // No LLM is reachable (CLAUDE_BIN points nowhere), so this always ends in a 503 and
  // case status analysis_partial -- with the rules findings computed and kept
  // regardless (AI-02, AI-06, §4), which is exactly what this test reviews.
  const analyseResponse = await ctx.post(`/api/cases/${created.id}/analyse`, {
    headers: { "X-CSRF-Token": csrfToken },
  });
  expect(analyseResponse.status()).toBe(503);

  return created.id;
}

test("nfr08 reviewer approves all findings and drafts a letter, and is refused on own upload", async ({ page }) => {
  expect(REVIEWER_PASSWORD, "SEED_PASSWORD_REVIEWER_1 must be set by playwright.config.ts").toBeTruthy();
  expect(UPLOADER_PASSWORD, "SEED_PASSWORD_UPLOADER_1 must be set by playwright.config.ts").toBeTruthy();

  // ---- Fixtures, via the API, as two distinct seeded identities -----------------
  const uploaderCtx = await request.newContext({ baseURL: BASE_URL });
  const reviewerCtx = await request.newContext({ baseURL: BASE_URL });

  const uploaderMe = await apiLogin(uploaderCtx, "uploader-1", UPLOADER_PASSWORD);
  const caseA = await uploadAndAnalyse(uploaderCtx, uploaderMe.csrf_token);

  const reviewerMeForFixture = await apiLogin(reviewerCtx, "reviewer-1", REVIEWER_PASSWORD);
  const caseB = await uploadAndAnalyse(reviewerCtx, reviewerMeForFixture.csrf_token);

  // ---- UI: sign in as reviewer-1 (a different identity from case A's uploader) --
  await page.goto("/login");
  await page.getByLabel("Username").fill("reviewer-1");
  await page.getByLabel("Password").fill(REVIEWER_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/cases$/);

  // ---- Case A: approve every proposed finding, watching totals never move ------
  await page.goto(`/cases/${caseA}`);
  await expect(page.getByText(/You may be overcharged/)).toBeVisible();

  const freshTotals = async () => {
    const response = await reviewerCtx.get(`/api/cases/${caseA}`);
    return ((await response.json()) as CaseDetailOut).totals;
  };

  let approveButtons = page.getByRole("button", { name: "Approve" });
  let remaining = await approveButtons.count();
  expect(remaining, "the fixture bill produced no proposed findings to review").toBeGreaterThan(0);

  while (remaining > 0) {
    await approveButtons.first().click();
    await page.getByRole("button", { name: "Confirm approve" }).first().click();
    await expect(approveButtons).toHaveCount(remaining - 1, { timeout: 10_000 });
    remaining -= 1;

    // DECISIONS #34: approving a finding never changes the totals -- the UI's
    // on-screen figures, after this refetch, must still match a totals fetch made
    // independently through the API.
    const totals = await freshTotals();
    await expect(page.getByText(/You may be overcharged/)).toHaveText(
      `You may be overcharged ${formatPaise(totals.headline_paise)}`,
    );
    await expect(page.getByText(/Possibly also/)).toHaveText(
      `Possibly also ${formatPaise(totals.possibly_also_paise)} — needs review`,
    );
  }

  await expect(page.getByText(/Status: approved/)).toBeVisible();

  // ---- FR-37: generate and view the draft letter --------------------------------
  await page.getByRole("button", { name: "Generate letter" }).click();
  await expect(
    page.getByText("Draft only — BillShield never sends this letter; you send it yourself."),
  ).toBeVisible();
  await expect(page.locator("pre")).toBeVisible();
  const letterText = await page.locator("pre").innerText();
  expect(letterText.trim().length).toBeGreaterThan(0);

  // ---- Case B: reviewer-1 uploaded it too, so reviewing it is refused (four-eyes)
  await page.goto(`/cases/${caseB}`);
  await page.getByRole("button", { name: "Approve" }).first().click();
  await page.getByRole("button", { name: "Confirm approve" }).first().click();

  await expect(page.getByRole("alert")).toHaveText(
    "Four-eyes rule: the case uploader cannot review its own findings",
  );
  await expect(page.getByText(/status: proposed/).first()).toBeVisible();
});
