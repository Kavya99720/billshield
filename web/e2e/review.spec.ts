// SYNTHETIC data only (POLICY §1). NFR-08: exercises FR-38 (upload), FR-39 (analyse),
// FR-36 (approve/reject) and FR-37 (draft letter) against the throwaway backend
// playwright.config.ts starts on :8001, using only the seeded synthetic accounts
// (scripts/seed_reviewers.py) and a synthetic sample bill
// (samples/bills/demo_private_bill.json). It reviews only the two cases it uploads for
// itself in this run. Both cases are uploaded and analysed through the browser itself,
// with a real logout-then-login-as-a-different-user step in between -- exercising the
// FR-36/SEC-17 CSRF-refresh-on-re-login fix (DECISIONS #38, #44) in a real browser, not
// just in Vitest's mocked environment.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { expect, request, test, type Page } from "@playwright/test";
import { formatPaise } from "../src/money";
import type { CaseDetailOut, MeOut } from "../src/api/types";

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

async function uiLogin(page: Page, username: string, password: string) {
  // After a logout, RequireAuth has already client-side-navigated to /login (with
  // {state: {from}} set to wherever the session died); re-navigating to the identical
  // URL via page.goto() reuses that same history entry rather than creating a fresh
  // one, so the stale `from` would survive and misroute this login. Only navigate here
  // when we're not already on /login.
  if (!page.url().endsWith("/login")) {
    await page.goto("/login");
  }
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  // Lands on /cases normally, or back on whatever protected route triggered an earlier
  // redirect to /login (e.g. after a logout) -- either way, session is established.
  await expect(page).not.toHaveURL(/\/login$/);
}

async function uiLogout(page: Page) {
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
}

// FR-38 + FR-39, driven entirely through the browser: picks the PRIVATE policy, uploads
// the synthetic sample bill, then clicks Analyse. No LLM is reachable (CLAUDE_BIN points
// nowhere), so analysis always ends in the FR-39 503 path and case status
// analysis_partial -- with the rules findings computed and kept regardless (AI-02,
// AI-06, §4), which is exactly what this test reviews.
async function uploadAndAnalyseViaUi(page: Page): Promise<number> {
  await page.goto("/upload");
  const privateOption = page.locator("#upload-policy option", { hasText: "PRIVATE" }).first();
  const policyValue = await privateOption.getAttribute("value");
  expect(policyValue, "no PRIVATE policy loaded by scripts/seed_samples.py").toBeTruthy();
  await page.locator("#upload-policy").selectOption(policyValue!);

  await page.locator("#upload-file").setInputFiles(BILL_PATH);
  await page.getByRole("button", { name: "Upload" }).click();

  await page.waitForURL(/\/cases\/\d+$/);
  await expect(page.getByText(/Status: extracted/)).toBeVisible();
  const caseId = Number(new URL(page.url()).pathname.split("/").pop());

  await page.getByRole("button", { name: "Analyse" }).click();
  await expect(page.getByText(/rules-only findings kept/)).toBeVisible();
  await expect(page.getByText(/Status: analysis_partial/)).toBeVisible();
  await expect(page.getByText("rules-only, no AI explanation")).toBeVisible();

  return caseId;
}

test(
  "nfr08 uploads and analyses via the UI, approves all findings and drafts a letter, and is refused on own upload",
  async ({ page }) => {
    expect(REVIEWER_PASSWORD, "SEED_PASSWORD_REVIEWER_1 must be set by playwright.config.ts").toBeTruthy();
    expect(UPLOADER_PASSWORD, "SEED_PASSWORD_UPLOADER_1 must be set by playwright.config.ts").toBeTruthy();

    // An independent, out-of-band context used only for DECISIONS #34's totals check
    // below -- never the browser session under test.
    const reviewerCtx = await request.newContext({ baseURL: BASE_URL });

    // ---- Sign in as uploader-1 and upload+analyse case A through the browser ------
    await uiLogin(page, "uploader-1", UPLOADER_PASSWORD);
    const caseA = await uploadAndAnalyseViaUi(page);

    // ---- Log out, then sign in as a *different* identity in the same tab, no reload
    // -- this is the exact sequence that used to send the previous user's stale CSRF
    // token (DECISIONS #38). If that regressed, the four-eyes check below on case B
    // (which reviewer-1 itself uploads) or the review actions on case A would fail
    // with a spurious 403 instead of the server's real answer.
    await uiLogout(page);
    await uiLogin(page, "reviewer-1", REVIEWER_PASSWORD);
    await apiLogin(reviewerCtx, "reviewer-1", REVIEWER_PASSWORD);

    // ---- reviewer-1 uploads+analyses case B for itself (so reviewing it is refused)
    const caseB = await uploadAndAnalyseViaUi(page);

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
  },
);
