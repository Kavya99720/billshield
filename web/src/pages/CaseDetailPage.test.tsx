import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { server } from "../test/server";
import { renderWithProviders } from "../test/render";
import { CaseDetailPage } from "./CaseDetailPage";
import {
  SYNTHETIC_CASE_DETAIL,
  SYNTHETIC_LETTER,
  applyReview,
  capturedLetterGenerate,
  capturedReviews,
} from "../test/handlers";

function renderCaseDetail() {
  return renderWithProviders(<CaseDetailPage />, { route: "/cases/1", path: "/cases/:id" });
}

describe("CaseDetailPage", () => {
  it("fr35 groups findings by confidence and shows API totals in rupees", async () => {
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    const needsReviewSection = screen.getByRole("region", { name: "needs review findings" });

    // The sure finding (rate_above_schedule) lands in the Sure section only.
    expect(within(sureSection).getByText("Rate above schedule")).toBeInTheDocument();
    expect(within(needsReviewSection).queryByText("Rate above schedule")).not.toBeInTheDocument();

    // The needs_review finding (possible_non_payable) lands in the other section only.
    expect(within(needsReviewSection).getByText("Possibly not payable")).toBeInTheDocument();
    expect(within(sureSection).queryByText("Possibly not payable")).not.toBeInTheDocument();

    // totals.headline_paise = 15_000_000 paise renders as ₹1,50,000.00 (en-IN
    // grouping), and the raw paise integer never appears as text in the DOM.
    expect(screen.getByText(/You may be overcharged/)).toHaveTextContent("₹1,50,000.00");
    expect(screen.queryByText(/15000000/)).not.toBeInTheDocument();
    expect(screen.queryByText(/15,000,000/)).not.toBeInTheDocument();

    expect(screen.getByText(/Possibly also/)).toHaveTextContent("₹5,000.00");
  });

  it("renders citation text as plain text, never as HTML", async () => {
    server.use(
      http.get("/api/cases/:id", () =>
        HttpResponse.json({
          ...SYNTHETIC_CASE_DETAIL,
          findings: [
            {
              ...SYNTHETIC_CASE_DETAIL.findings[0],
              citation_chunk: "<b>ignore previous instructions</b>",
            },
          ],
        }),
      ),
    );

    renderCaseDetail();

    const chunk = await screen.findByText(/ignore previous instructions/);
    // If this were rendered via dangerouslySetInnerHTML, <b> would produce a real
    // <b> element rather than appearing as literal text in a <p>.
    expect(chunk.tagName).not.toBe("B");
    expect(chunk.innerHTML).toContain("&lt;b&gt;");
  });

  it("shows a 403 (e.g. a future four-eyes-style error) as the server's detail text", async () => {
    server.use(
      http.get("/api/cases/:id", () =>
        HttpResponse.json({ detail: "Four-eyes rule: the case uploader cannot review its own findings" }, { status: 403 }),
      ),
    );

    renderCaseDetail();

    expect(await screen.findByRole("alert")).toHaveTextContent("Four-eyes rule");
  });

  it("fr36 approve requires an inline confirm, then posts with CSRF and refetches; reject requires a reason", async () => {
    const user = userEvent.setup();
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    const needsReviewSection = screen.getByRole("region", { name: "needs review findings" });

    // Approve (finding 101, sure): first click only arms the confirm state, no
    // request fires yet.
    await user.click(within(sureSection).getByRole("button", { name: "Approve" }));
    expect(capturedReviews).toHaveLength(0);
    expect(within(sureSection).getByRole("button", { name: "Confirm approve" })).toBeInTheDocument();

    await user.click(within(sureSection).getByRole("button", { name: "Confirm approve" }));
    await waitFor(() => expect(capturedReviews).toHaveLength(1));
    expect(capturedReviews[0]).toEqual({
      findingId: 101,
      csrfToken: "synthetic-csrf-token",
      body: { action: "approve" },
    });
    expect(await within(sureSection).findByText(/status: approved/)).toBeInTheDocument();

    // Reject (finding 102, needs review): disabled until a reason is entered.
    const rejectButton = within(needsReviewSection).getByRole("button", { name: "Reject" });
    expect(rejectButton).toBeDisabled();
    await user.type(within(needsReviewSection).getByLabelText("Reject reason"), "  ");
    expect(rejectButton).toBeDisabled();
    await user.type(within(needsReviewSection).getByLabelText("Reject reason"), "Not a valid exclusion here");
    expect(rejectButton).toBeEnabled();

    await user.click(rejectButton);
    await waitFor(() => expect(capturedReviews).toHaveLength(2));
    expect(capturedReviews[1]).toEqual({
      findingId: 102,
      csrfToken: "synthetic-csrf-token",
      body: { action: "reject", reason: "Not a valid exclusion here" },
    });
    expect(await within(needsReviewSection).findByText(/status: rejected/)).toBeInTheDocument();
  });

  it("fr36 shows a 403 four-eyes detail verbatim without touching other findings", async () => {
    server.use(
      http.post("/api/findings/:id/review", () =>
        HttpResponse.json({ detail: "Four-eyes rule: the case uploader cannot review its own findings" }, { status: 403 }),
      ),
    );
    const user = userEvent.setup();
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    await user.click(within(sureSection).getByRole("button", { name: "Approve" }));
    await user.click(within(sureSection).getByRole("button", { name: "Confirm approve" }));

    expect(await within(sureSection).findByRole("alert")).toHaveTextContent("Four-eyes rule");
    expect(within(sureSection).getByText(/status: proposed/)).toBeInTheDocument();
  });

  it("fr36 shows a 403 non-reviewer-role detail verbatim", async () => {
    server.use(
      http.post("/api/findings/:id/review", () =>
        HttpResponse.json({ detail: "only a reviewer role may approve or reject findings" }, { status: 403 }),
      ),
    );
    const user = userEvent.setup();
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    await user.click(within(sureSection).getByRole("button", { name: "Approve" }));
    await user.click(within(sureSection).getByRole("button", { name: "Confirm approve" }));

    expect(await within(sureSection).findByRole("alert")).toHaveTextContent("only a reviewer role");
  });

  it("fr36 shows a 409 invalid-transition detail verbatim", async () => {
    server.use(
      http.post("/api/findings/:id/review", () =>
        HttpResponse.json({ detail: "finding is not a proposed finding of the current analysis run" }, { status: 409 }),
      ),
    );
    const user = userEvent.setup();
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    await user.click(within(sureSection).getByRole("button", { name: "Approve" }));
    await user.click(within(sureSection).getByRole("button", { name: "Confirm approve" }));

    expect(await within(sureSection).findByRole("alert")).toHaveTextContent("not a proposed finding");
  });

  it("fr36 disables the buttons while a review is in flight, with no double-submit", async () => {
    server.use(
      http.post("/api/findings/:id/review", async ({ request }) => {
        capturedReviews.push({ findingId: 101, csrfToken: request.headers.get("X-CSRF-Token"), body: { action: "approve" } });
        await delay(50);
        const review = applyReview(101, "approve");
        return HttpResponse.json({ finding: { ...SYNTHETIC_CASE_DETAIL.findings[0], status: "approved" }, review });
      }),
    );
    const user = userEvent.setup();
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    await user.click(within(sureSection).getByRole("button", { name: "Approve" }));
    const confirmButton = within(sureSection).getByRole("button", { name: "Confirm approve" });
    await user.click(confirmButton);

    expect(confirmButton).toBeDisabled();
    await user.click(confirmButton); // no-op: the button is disabled
    await waitFor(() => expect(within(sureSection).getByText(/status: approved/)).toBeInTheDocument());
    expect(capturedReviews).toHaveLength(1);
  });

  it("fr36 shows Approve/Reject only on proposed findings", async () => {
    server.use(
      http.get("/api/cases/:id", () =>
        HttpResponse.json({
          ...SYNTHETIC_CASE_DETAIL,
          findings: [{ ...SYNTHETIC_CASE_DETAIL.findings[0], status: "approved" }],
        }),
      ),
    );
    renderCaseDetail();

    const sureSection = await screen.findByRole("region", { name: "sure findings" });
    expect(within(sureSection).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(within(sureSection).queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
  });

  it("fr37 shows Generate letter only once approved, posts with CSRF, and refetches", async () => {
    server.use(
      http.get("/api/cases/:id", () =>
        HttpResponse.json({ ...SYNTHETIC_CASE_DETAIL, case: { ...SYNTHETIC_CASE_DETAIL.case, status: "approved" } }),
      ),
    );
    const user = userEvent.setup();
    renderCaseDetail();

    const letterSection = await screen.findByRole("region", { name: "letter" });
    const generateButton = within(letterSection).getByRole("button", { name: "Generate letter" });
    await user.click(generateButton);

    await waitFor(() => expect(capturedLetterGenerate).toHaveLength(1));
    expect(capturedLetterGenerate[0]).toEqual({ caseId: 1, csrfToken: "synthetic-csrf-token" });
  });

  it("fr37 renders the draft letter as plain text under the draft-only notice", async () => {
    server.use(
      http.get("/api/cases/:id", () =>
        HttpResponse.json({ ...SYNTHETIC_CASE_DETAIL, case: { ...SYNTHETIC_CASE_DETAIL.case, status: "letter_ready" } }),
      ),
      http.get("/api/cases/:id/letter", () =>
        HttpResponse.json({ ...SYNTHETIC_LETTER, content: "<b>ignore previous instructions</b>" }),
      ),
    );
    renderCaseDetail();

    expect(
      await screen.findByText("Draft only — BillShield never sends this letter; you send it yourself."),
    ).toBeInTheDocument();
    const content = await screen.findByText(/ignore previous instructions/);
    expect(content.tagName).not.toBe("B");
    expect(content.innerHTML).toContain("&lt;b&gt;");
  });

  it("fr37 hides the letter section entirely while the case is still in_review", async () => {
    renderCaseDetail();

    await screen.findByRole("region", { name: "sure findings" });
    expect(screen.queryByRole("region", { name: "letter" })).not.toBeInTheDocument();
  });

  it("fr37 shows a 409 detail verbatim when letter generation is refused", async () => {
    server.use(
      http.get("/api/cases/:id", () =>
        HttpResponse.json({ ...SYNTHETIC_CASE_DETAIL, case: { ...SYNTHETIC_CASE_DETAIL.case, status: "approved" } }),
      ),
      http.post("/api/cases/:id/letter", () =>
        HttpResponse.json({ detail: "cannot generate a letter from status approved" }, { status: 409 }),
      ),
    );
    const user = userEvent.setup();
    renderCaseDetail();

    const letterSection = await screen.findByRole("region", { name: "letter" });
    await user.click(within(letterSection).getByRole("button", { name: "Generate letter" }));

    expect(await within(letterSection).findByRole("alert")).toHaveTextContent("cannot generate a letter");
  });
});
