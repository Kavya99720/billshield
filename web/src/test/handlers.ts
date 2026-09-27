// SYNTHETIC fixtures only (POLICY §1) -- no real patient data.
import { http, HttpResponse } from "msw";
import type { CaseDetailOut, CaseOut, MeOut } from "../api/types";

export const SYNTHETIC_ME: MeOut = {
  username: "test-reviewer-1",
  display_name: "Synthetic Reviewer One",
  role: "reviewer",
  csrf_token: "synthetic-csrf-token",
  expires_at: "2026-12-31T00:00:00Z",
};

export const SYNTHETIC_CASE: CaseOut = {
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
  uploaded_by: "test-uploader-1",
  created_at: "2026-06-01T00:00:00Z",
  updated_at: "2026-06-01T00:00:00Z",
};

export const SYNTHETIC_CASE_DETAIL: CaseDetailOut = {
  case: SYNTHETIC_CASE,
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
    {
      id: 102,
      case_id: 1,
      analysis_run: 1,
      bill_line_id: 2,
      rate_entry_id: null,
      type: "possible_non_payable",
      confidence: "needs_review",
      amount_paise: 500_000,
      excluded_from_total: false,
      citation_document: "SYNTHETIC Private Policy",
      citation_section: "Exclusions",
      citation_version: "1",
      citation_chunk: "Consumables are not payable under this policy.",
      explanation: "Matches a policy exclusion clause.",
      status: "proposed",
      created_at: "2026-06-01T00:00:00Z",
      updated_at: "2026-06-01T00:00:00Z",
    },
  ],
  totals: {
    headline_paise: 15_000_000,
    possibly_also_paise: 500_000,
    proportionate_deduction_paise: 0,
    itemisation_paise: 0,
    not_checked_paise: 0,
    not_checked_count: 0,
  },
  gate_reasons: [],
};

export const handlers = [
  http.get("/api/auth/me", () => HttpResponse.json(SYNTHETIC_ME)),
  http.get("/api/review-queue", () => HttpResponse.json([SYNTHETIC_CASE])),
  http.get("/api/cases/:id", () => HttpResponse.json(SYNTHETIC_CASE_DETAIL)),
  http.post("/api/auth/login", async ({ request }) => {
    const body = (await request.json()) as { username: string; password: string };
    if (body.username === SYNTHETIC_ME.username && body.password === "correct-password") {
      return HttpResponse.json(SYNTHETIC_ME);
    }
    return HttpResponse.json({ detail: "invalid username or password" }, { status: 401 });
  }),
  http.post("/api/auth/logout", () => new HttpResponse(null, { status: 204 })),
];
