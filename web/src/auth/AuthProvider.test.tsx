// SYNTHETIC users only (POLICY §1). Regression test for the live bug: logging out and
// back in as a different user in the same tab (no reload) sent the *previous* user's
// CSRF token on the next write, because logout() detached the ["me"] query observer
// instead of updating it (FR-36, SEC-17). See DECISIONS #38.
import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { server } from "../test/server";
import { AuthProvider } from "./AuthProvider";
import { AppRoutes } from "../App";
import { capturedReviews } from "../test/handlers";
import type { MeOut } from "../api/types";

const USERS: Record<string, { password: string; me: MeOut }> = {
  "user-a": {
    password: "pw-a",
    me: {
      username: "user-a",
      display_name: "User A",
      role: "reviewer",
      csrf_token: "csrf-a",
      expires_at: "2026-12-31T00:00:00Z",
    },
  },
  "user-b": {
    password: "pw-b",
    me: {
      username: "user-b",
      display_name: "User B",
      role: "reviewer",
      csrf_token: "csrf-b",
      expires_at: "2026-12-31T00:00:00Z",
    },
  },
};

function installSwitchableAuth() {
  let current: MeOut | null = null;
  let caseFetchCount = 0;

  server.use(
    http.get("/api/auth/me", () => {
      if (!current) return HttpResponse.json({ detail: "not signed in" }, { status: 401 });
      return HttpResponse.json(current);
    }),
    http.post("/api/auth/login", async ({ request }) => {
      const body = (await request.json()) as { username: string; password: string };
      const entry = USERS[body.username];
      if (!entry || entry.password !== body.password) {
        return HttpResponse.json({ detail: "invalid username or password" }, { status: 401 });
      }
      current = entry.me;
      return HttpResponse.json(entry.me);
    }),
    http.post("/api/auth/logout", () => {
      current = null;
      return new HttpResponse(null, { status: 204 });
    }),
    http.get("/api/cases/:id", () => {
      caseFetchCount += 1;
      return HttpResponse.json({
        case: {
          id: 1,
          patient_ref: "SYNTH-PT-001",
          scheme: "PRIVATE",
          policy_id: 1,
          package_code: null,
          admission_date: "2026-06-01",
          discharge_date: "2026-06-03",
          bill_total_paise: 15_000_000,
          analysis_run: 1,
          status: "in_review",
          uploaded_by: "someone-else",
          created_at: "2026-06-01T00:00:00Z",
          updated_at: "2026-06-01T00:00:00Z",
        },
        bill_lines: [],
        findings: [
          {
            id: 101,
            case_id: 1,
            analysis_run: 1,
            bill_line_id: 1,
            rate_entry_id: null,
            type: "rate_above_schedule",
            confidence: "sure",
            amount_paise: 15_000_000,
            excluded_from_total: false,
            citation_document: "SYNTHETIC Private Rate Table",
            citation_section: "PROC1",
            citation_version: "2026.1",
            citation_chunk: null,
            explanation: "Billed rate exceeds the scheduled rate.",
            status: "proposed",
            created_at: "2026-06-01T00:00:00Z",
            updated_at: "2026-06-01T00:00:00Z",
          },
        ],
        totals: {
          headline_paise: 15_000_000,
          possibly_also_paise: 0,
          proportionate_deduction_paise: 0,
          itemisation_paise: 0,
          not_checked_paise: 0,
          not_checked_count: 0,
        },
        gate_reasons: [],
      });
    }),
    http.post("/api/findings/:id/review", async ({ request, params }) => {
      const findingId = Number(params.id);
      const body = (await request.json()) as { action: "approve" | "reject"; reason?: string };
      capturedReviews.push({ findingId, csrfToken: request.headers.get("X-CSRF-Token"), body });
      return HttpResponse.json({
        finding: { id: findingId, status: body.action === "approve" ? "approved" : "rejected" },
        review: { id: findingId * 10, finding_id: findingId, reviewer_id: current?.username ?? "?", action: body.action, reason: body.reason ?? null, edited_explanation: null, created_at: "2026-06-02T00:00:00Z" },
      });
    }),
  );

  return { getCaseFetchCount: () => caseFetchCount };
}

function renderApp(initialRoute: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialRoute]}>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function login(user: ReturnType<typeof userEvent.setup>, username: string, password: string) {
  await user.type(screen.getByLabelText("Username"), username);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("AuthProvider re-login CSRF refresh", () => {
  it("fr36 sends the newly signed-in user's CSRF token, not the previous user's (SEC-17)", async () => {
    installSwitchableAuth();
    renderApp("/cases/1");
    const user = userEvent.setup();

    // Redirected to /login (no session yet); sign in as A.
    await screen.findByRole("button", { name: "Sign in" });
    await login(user, "user-a", "pw-a");

    // Lands back on the case it originally asked for.
    await screen.findByText(/Case 1/);
    await screen.findByText(/Signed in as/);
    expect(screen.getByText("User A")).toBeInTheDocument();

    // Log out -- RequireAuth should redirect to /login on its own once the session
    // query goes to "signed out", with no manual navigation needed.
    await user.click(screen.getByRole("button", { name: "Log out" }));
    await screen.findByRole("button", { name: "Sign in" });

    // Sign in as a different user, in the same tab, no reload.
    await login(user, "user-b", "pw-b");
    await screen.findByText(/Case 1/);
    expect(screen.getByText("User B")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Approve" }));
    await user.click(screen.getByRole("button", { name: "Confirm approve" }));

    await waitFor(() => expect(capturedReviews.length).toBeGreaterThan(0));
    const lastReview = capturedReviews[capturedReviews.length - 1];
    expect(lastReview.csrfToken).toBe("csrf-b");
  });

  it("logging out returns to sign-in and refetches case data fresh on the next login", async () => {
    const { getCaseFetchCount } = installSwitchableAuth();
    renderApp("/cases/1");
    const user = userEvent.setup();

    await screen.findByRole("button", { name: "Sign in" });
    await login(user, "user-a", "pw-a");
    await screen.findByText(/Case 1/);
    const fetchesBeforeLogout = getCaseFetchCount();
    expect(fetchesBeforeLogout).toBeGreaterThan(0);

    await user.click(screen.getByRole("button", { name: "Log out" }));
    await screen.findByRole("button", { name: "Sign in" });

    await login(user, "user-a", "pw-a");
    await screen.findByText(/Case 1/);

    // A fresh fetch happened after re-login rather than serving stale cached data
    // left over from before logout.
    expect(getCaseFetchCount()).toBeGreaterThan(fetchesBeforeLogout);
  });
});
