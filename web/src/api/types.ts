// Mirrors app/schemas.py response models (SPEC §12). All `*_paise` fields are
// integers, formatted for display only via ../money.ts — never summed or computed
// here (FR-35, POLICY §2).

export type Role = "uploader" | "reviewer" | "admin";

export interface MeOut {
  username: string;
  display_name: string;
  role: Role;
  csrf_token: string;
  expires_at: string;
}

export type CaseStatus =
  | "uploaded"
  | "extraction_mismatch"
  | "extracted"
  | "analysed"
  | "analysis_partial"
  | "in_review"
  | "approved"
  | "closed_no_findings"
  | "letter_ready";

export interface CaseOut {
  id: number;
  patient_ref: string;
  scheme: "PMJAY" | "CGHS" | "PRIVATE";
  policy_id: number;
  package_code: string | null;
  admission_date: string;
  discharge_date: string;
  bill_total_paise: number;
  analysis_run: number;
  status: CaseStatus;
  uploaded_by: string;
  created_at: string;
  updated_at: string;
}

export type Confidence = "sure" | "needs_review";

export type FindingType =
  | "rate_above_schedule"
  | "package_overcharge"
  | "package_inclusion_billed_separately"
  | "package_match_needs_review"
  | "room_rent_cap_breach"
  | "estimated_proportionate_deduction"
  | "possible_duplicate"
  | "possible_non_payable"
  | "request_itemisation"
  | "not_checked"
  | "suspicious_instruction_in_document";

export type FindingStatus = "proposed" | "approved" | "rejected" | "superseded";

export interface FindingOut {
  id: number;
  case_id: number;
  analysis_run: number;
  bill_line_id: number | null;
  rate_entry_id: number | null;
  type: FindingType;
  confidence: Confidence;
  amount_paise: number | null;
  excluded_from_total: boolean;
  citation_document: string;
  citation_section: string;
  citation_version: string;
  citation_chunk: string | null;
  explanation: string | null;
  status: FindingStatus;
  created_at: string;
  updated_at: string;
}

export interface BillLineOut {
  id: number;
  case_id: number;
  line_no: number;
  description: string;
  code: string | null;
  quantity: number;
  rate_paise: number;
  amount_paise: number;
  service_date: string;
  category: string | null;
  corrected: boolean;
  corrected_at: string | null;
}

export interface TotalsOut {
  headline_paise: number;
  possibly_also_paise: number;
  proportionate_deduction_paise: number;
  itemisation_paise: number;
  not_checked_paise: number;
  not_checked_count: number;
}

export interface CaseDetailOut {
  case: CaseOut;
  bill_lines: BillLineOut[];
  findings: FindingOut[];
  totals: TotalsOut;
  gate_reasons: string[];
}

// FR-38: GET /policies (upload picker).
export interface PolicyOut {
  id: number;
  scheme: "PMJAY" | "CGHS" | "PRIVATE";
  title: string;
  version: string;
  effective_from: string;
  effective_to: string | null;
  source_file: string;
}

// FR-38: POST /cases. Exactly one of `bill` or `pdf_base64` is set -- enforced by the
// UploadPage form, never both.
export interface CaseUploadRequest {
  policy_id: number;
  bill?: Record<string, unknown>;
  pdf_base64?: string;
}

// FR-40: POST /cases/{id}/lines/{line_id}/correct. Only changed fields are sent
// alongside the required reason -- never all three paise fields unconditionally.
export interface LineCorrectionRequest {
  amount_paise?: number;
  quantity?: number;
  rate_paise?: number;
  reason: string;
}

export interface AuditEventOut {
  id: number;
  entity_type: string;
  entity_id: number;
  actor_id: string;
  action: string;
  old_value: unknown;
  new_value: unknown;
  created_at: string;
}

export interface CorrectionOut {
  bill_line: BillLineOut;
  audit_event: AuditEventOut;
  gate_passed: boolean;
  gate_reasons: string[];
}

// FR-36: POST /findings/{id}/review. No amount field -- reviewers may only approve,
// reject or edit the explanation text, and this UI never sends edited_explanation.
export type ReviewAction = "approve" | "reject";

export interface ReviewRequest {
  action: ReviewAction;
  reason?: string;
}

export interface ReviewOut {
  id: number;
  finding_id: number;
  reviewer_id: string;
  action: ReviewAction;
  reason: string | null;
  edited_explanation: string | null;
  created_at: string;
}

export interface ReviewResultOut {
  finding: FindingOut;
  review: ReviewOut;
}

// FR-37: POST/GET /cases/{id}/letter.
export interface LetterOut {
  id: number;
  case_id: number;
  finding_ids: number[];
  content: string;
  status: "draft";
  generated_at: string;
}
