// SYNTHETIC fixtures only (POLICY §1) -- no real patient data.
import { http, HttpResponse } from "msw";
import type {
  CaseDetailOut,
  CaseOut,
  CaseUploadRequest,
  CorrectionOut,
  LetterOut,
  LineCorrectionRequest,
  MeOut,
  PolicyOut,
  ReviewAction,
  ReviewOut,
} from "../api/types";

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

export const SYNTHETIC_LETTER: LetterOut = {
  id: 1,
  case_id: 1,
  finding_ids: [101],
  content: "Dear Hospital,\n\nRe: [PATIENT], UHID [UHID]\n\nThis is a draft dispute letter.",
  status: "draft",
  generated_at: "2026-06-05T00:00:00Z",
};

// A mutable working copy of the case detail, reset between tests (see
// resetMutableCaseDetail, called from test/setup.ts's afterEach). The default
// POST /findings/:id/review handler below updates this copy and the default
// GET /cases/:id handler serves it, so a test can approve/reject through the real
// UI flow and see the change reflected on refetch without re-mocking every case.
let mutableCaseDetail: CaseDetailOut = structuredClone(SYNTHETIC_CASE_DETAIL);

export function resetMutableCaseDetail(): void {
  mutableCaseDetail = structuredClone(SYNTHETIC_CASE_DETAIL);
}

export function getMutableCaseDetail(): CaseDetailOut {
  return mutableCaseDetail;
}

// Lets a test pick the case's status/bill_lines/gate_reasons before rendering, e.g. to
// show the FR-39 analyse button (status "extracted") or the FR-40 correction form.
export function setMutableCaseDetail(patch: Partial<CaseDetailOut>): void {
  mutableCaseDetail = { ...mutableCaseDetail, ...patch, case: { ...mutableCaseDetail.case, ...patch.case } };
}

export const SYNTHETIC_POLICIES: PolicyOut[] = [
  {
    id: 1,
    scheme: "PRIVATE",
    title: "SYNTHETIC Private Policy",
    version: "1",
    effective_from: "2026-01-01",
    effective_to: null,
    source_file: "synthetic_private_policy.md",
  },
  {
    id: 2,
    scheme: "PMJAY",
    title: "SYNTHETIC PMJAY Package Rates",
    version: "2026.1",
    effective_from: "2026-01-01",
    effective_to: null,
    source_file: "synthetic_pmjay_rates.csv",
  },
];

// Shared by the default review handler and any test that needs to simulate a slow
// response (e.g. an in-flight/double-submit test) while still reflecting the change
// on the next GET /cases/:id, exactly as the real API would.
export function applyReview(findingId: number, action: ReviewAction, reason?: string): ReviewOut | null {
  const finding = mutableCaseDetail.findings.find((f) => f.id === findingId);
  if (!finding) return null;
  const updatedFinding = { ...finding, status: action === "approve" ? ("approved" as const) : ("rejected" as const) };
  mutableCaseDetail = {
    ...mutableCaseDetail,
    findings: mutableCaseDetail.findings.map((f) => (f.id === findingId ? updatedFinding : f)),
  };
  return {
    id: findingId * 10,
    finding_id: findingId,
    reviewer_id: SYNTHETIC_ME.username,
    action,
    reason: reason ?? null,
    edited_explanation: null,
    created_at: "2026-06-02T00:00:00Z",
  };
}

// Every POST /findings/:id/review call this test run has made, in order -- so a test
// can assert exactly what was sent (CSRF header, body shape) and how many requests
// actually fired (e.g. that a disabled button never double-submits).
export interface CapturedReview {
  findingId: number;
  csrfToken: string | null;
  body: { action: ReviewAction; reason?: string };
}

export const capturedReviews: CapturedReview[] = [];

export function resetCapturedReviews(): void {
  capturedReviews.length = 0;
}

// Every POST /cases/:id/letter call this test run has made (FR-37).
export interface CapturedLetterGenerate {
  caseId: number;
  csrfToken: string | null;
}

export const capturedLetterGenerate: CapturedLetterGenerate[] = [];

export function resetCapturedLetterGenerate(): void {
  capturedLetterGenerate.length = 0;
}

// Every POST /cases call this test run has made (FR-38).
export interface CapturedUpload {
  csrfToken: string | null;
  body: CaseUploadRequest;
}

export const capturedUploads: CapturedUpload[] = [];

export function resetCapturedUploads(): void {
  capturedUploads.length = 0;
}

// Every POST /cases/:id/analyse call this test run has made (FR-39).
export interface CapturedAnalyse {
  caseId: number;
  csrfToken: string | null;
}

export const capturedAnalyses: CapturedAnalyse[] = [];

export function resetCapturedAnalyses(): void {
  capturedAnalyses.length = 0;
}

// Every POST /cases/:id/lines/:lineId/correct call this test run has made (FR-40).
export interface CapturedCorrection {
  caseId: number;
  lineId: number;
  csrfToken: string | null;
  body: LineCorrectionRequest;
}

export const capturedCorrections: CapturedCorrection[] = [];

export function resetCapturedCorrections(): void {
  capturedCorrections.length = 0;
}

export const handlers = [
  http.get("/api/auth/me", () => HttpResponse.json(SYNTHETIC_ME)),
  http.get("/api/review-queue", () => HttpResponse.json([SYNTHETIC_CASE])),
  http.get("/api/cases/:id", () => HttpResponse.json(mutableCaseDetail)),
  http.get("/api/policies", () => HttpResponse.json(SYNTHETIC_POLICIES)),

  // FR-38
  http.post("/api/cases", async ({ request }) => {
    const body = (await request.json()) as CaseUploadRequest;
    capturedUploads.push({ csrfToken: request.headers.get("X-CSRF-Token"), body });
    const newCase: CaseOut = {
      ...SYNTHETIC_CASE,
      id: 2,
      status: "extracted",
      uploaded_by: SYNTHETIC_ME.username,
    };
    return HttpResponse.json(newCase, { status: 201 });
  }),

  // FR-39
  http.post("/api/cases/:id/analyse", ({ request, params }) => {
    const caseId = Number(params.id);
    capturedAnalyses.push({ caseId, csrfToken: request.headers.get("X-CSRF-Token") });
    return HttpResponse.json(mutableCaseDetail);
  }),

  // FR-40
  http.post("/api/cases/:id/lines/:lineId/correct", async ({ request, params }) => {
    const caseId = Number(params.id);
    const lineId = Number(params.lineId);
    const body = (await request.json()) as LineCorrectionRequest;
    capturedCorrections.push({ caseId, lineId, csrfToken: request.headers.get("X-CSRF-Token"), body });
    const line = mutableCaseDetail.bill_lines.find((l) => l.id === lineId);
    const updatedLine = line
      ? { ...line, ...body, corrected: true, corrected_at: "2026-06-02T00:00:00Z" }
      : { ...mutableCaseDetail.bill_lines[0], id: lineId, ...body, corrected: true, corrected_at: "2026-06-02T00:00:00Z" };
    const result: CorrectionOut = {
      bill_line: updatedLine,
      audit_event: {
        id: 1,
        entity_type: "bill_line",
        entity_id: lineId,
        actor_id: SYNTHETIC_ME.username,
        action: "correct_line",
        old_value: null,
        new_value: null,
        created_at: "2026-06-02T00:00:00Z",
      },
      gate_passed: true,
      gate_reasons: [],
    };
    return HttpResponse.json(result);
  }),
  http.post("/api/auth/login", async ({ request }) => {
    const body = (await request.json()) as { username: string; password: string };
    if (body.username === SYNTHETIC_ME.username && body.password === "correct-password") {
      return HttpResponse.json(SYNTHETIC_ME);
    }
    return HttpResponse.json({ detail: "invalid username or password" }, { status: 401 });
  }),
  http.post("/api/auth/logout", () => new HttpResponse(null, { status: 204 })),

  // FR-36
  http.post("/api/findings/:id/review", async ({ request, params }) => {
    const findingId = Number(params.id);
    const body = (await request.json()) as { action: ReviewAction; reason?: string };
    capturedReviews.push({ findingId, csrfToken: request.headers.get("X-CSRF-Token"), body });

    const review = applyReview(findingId, body.action, body.reason);
    if (!review) return HttpResponse.json({ detail: `finding ${findingId} not found` }, { status: 404 });

    const updatedFinding = mutableCaseDetail.findings.find((f) => f.id === findingId)!;
    return HttpResponse.json({ finding: updatedFinding, review });
  }),

  // FR-37
  http.post("/api/cases/:id/letter", ({ request, params }) => {
    capturedLetterGenerate.push({ caseId: Number(params.id), csrfToken: request.headers.get("X-CSRF-Token") });
    return HttpResponse.json(SYNTHETIC_LETTER, { status: 201 });
  }),
  http.get("/api/cases/:id/letter", () => HttpResponse.json(SYNTHETIC_LETTER)),
];
