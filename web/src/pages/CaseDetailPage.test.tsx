import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { server } from "../test/server";
import { renderWithProviders } from "../test/render";
import { CaseDetailPage } from "./CaseDetailPage";
import { SYNTHETIC_CASE_DETAIL } from "../test/handlers";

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
});
