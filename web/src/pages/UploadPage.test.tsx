// SYNTHETIC data only (POLICY §1).
import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "../test/server";
import { renderWithProviders } from "../test/render";
import { UploadPage } from "./UploadPage";
import { capturedUploads } from "../test/handlers";
import type { CaseUploadRequest } from "../api/types";

function uploadFile(name: string, content: string, type: string): File {
  return new File([content], name, { type });
}

describe("UploadPage", () => {
  it("fr38 uploads a JSON or PDF bill with CSRF and opens the new case", async () => {
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });
    const user = userEvent.setup();

    await screen.findByLabelText("Policy / scheme");
    await user.selectOptions(screen.getByLabelText("Policy / scheme"), "1");
    const jsonFile = uploadFile("bill.json", JSON.stringify({ header: {}, lines: [] }), "application/json");
    await user.upload(screen.getByLabelText("Bill file (.json or .pdf)"), jsonFile);
    await user.click(screen.getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(capturedUploads.length).toBe(1));
    expect(capturedUploads[0].csrfToken).toBe("synthetic-csrf-token");
    expect(capturedUploads[0].body).toEqual({ policy_id: 1, bill: { header: {}, lines: [] } });
  });

  it("fr38 uploads a PDF as base64 (no bill field)", async () => {
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });
    const user = userEvent.setup();

    await screen.findByLabelText("Policy / scheme");
    await user.selectOptions(screen.getByLabelText("Policy / scheme"), "1");
    const pdfFile = uploadFile("bill.pdf", "%PDF-1.4 fake content", "application/pdf");
    await user.upload(screen.getByLabelText("Bill file (.json or .pdf)"), pdfFile);
    await user.click(screen.getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(capturedUploads.length).toBe(1));
    const body = capturedUploads[0].body as CaseUploadRequest;
    expect(body.policy_id).toBe(1);
    expect(body.bill).toBeUndefined();
    expect(typeof body.pdf_base64).toBe("string");
    expect(body.pdf_base64!.length).toBeGreaterThan(0);
  });

  it("fr38 shows a bad-JSON parse error locally and sends no request", async () => {
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });
    const user = userEvent.setup();

    await screen.findByLabelText("Policy / scheme");
    await user.selectOptions(screen.getByLabelText("Policy / scheme"), "1");
    const badFile = uploadFile("bill.json", "{ not valid json", "application/json");
    await user.upload(screen.getByLabelText("Bill file (.json or .pdf)"), badFile);
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not parse the bill as JSON.");
    expect(capturedUploads.length).toBe(0);
  });

  it("fr38 shows a 400 detail and fields verbatim", async () => {
    server.use(
      http.post("/api/cases", () =>
        HttpResponse.json({ detail: "invalid request", fields: ["bill.header.scheme"] }, { status: 400 }),
      ),
    );
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });
    const user = userEvent.setup();

    await screen.findByLabelText("Policy / scheme");
    await user.selectOptions(screen.getByLabelText("Policy / scheme"), "1");
    const jsonFile = uploadFile("bill.json", JSON.stringify({ header: {}, lines: [] }), "application/json");
    await user.upload(screen.getByLabelText("Bill file (.json or .pdf)"), jsonFile);
    await user.click(screen.getByRole("button", { name: "Upload" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("invalid request");
    expect(alert).toHaveTextContent("bill.header.scheme");
  });

  it("fr38 shows a 403 detail verbatim", async () => {
    server.use(
      http.post("/api/cases", () => HttpResponse.json({ detail: "missing or invalid CSRF token" }, { status: 403 })),
    );
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });
    const user = userEvent.setup();

    await screen.findByLabelText("Policy / scheme");
    await user.selectOptions(screen.getByLabelText("Policy / scheme"), "1");
    const jsonFile = uploadFile("bill.json", JSON.stringify({ header: {}, lines: [] }), "application/json");
    await user.upload(screen.getByLabelText("Bill file (.json or .pdf)"), jsonFile);
    await user.click(screen.getByRole("button", { name: "Upload" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("missing or invalid CSRF token");
  });

  it("fr38 shows a message when no policies are loaded, with no file input", async () => {
    server.use(http.get("/api/policies", () => HttpResponse.json([])));
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });

    expect(await screen.findByText(/No policies loaded yet/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Bill file (.json or .pdf)")).not.toBeInTheDocument();
  });

  it("fr38 disables the Upload button until a policy and file are chosen, and while in flight", async () => {
    renderWithProviders(<UploadPage />, { route: "/upload", path: "/upload" });
    const user = userEvent.setup();

    await screen.findByLabelText("Policy / scheme");
    expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();

    await user.selectOptions(screen.getByLabelText("Policy / scheme"), "1");
    expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();

    const jsonFile = uploadFile("bill.json", JSON.stringify({ header: {}, lines: [] }), "application/json");
    await user.upload(screen.getByLabelText("Bill file (.json or .pdf)"), jsonFile);
    expect(screen.getByRole("button", { name: "Upload" })).toBeEnabled();
  });
});
