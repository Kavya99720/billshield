import { useState, type FormEvent } from "react";
import { useParams } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import {
  useAnalyseCase,
  useCaseDetail,
  useCorrectLine,
  useGenerateLetter,
  useLetter,
  useReviewFinding,
} from "../api/queries";
import { formatPaise } from "../money";
import { ErrorMessage } from "../components/ErrorMessage";
import type { BillLineOut, CaseStatus, FindingOut, FindingType } from "../api/types";

const TYPE_LABELS: Record<FindingType, string> = {
  package_overcharge: "Package overcharge",
  package_inclusion_billed_separately: "Package inclusion billed separately",
  package_match_needs_review: "Package match needs review",
  room_rent_cap_breach: "Room rent cap breach",
  estimated_proportionate_deduction: "Estimated proportionate deduction",
  possible_duplicate: "Possible duplicate charge",
  possible_non_payable: "Possibly not payable",
  request_itemisation: "Itemisation requested",
  not_checked: "Not checked",
  rate_above_schedule: "Rate above schedule",
  suspicious_instruction_in_document: "Suspicious instruction detected in document",
};

export function CaseDetailPage() {
  const params = useParams<{ id: string }>();
  const caseId = Number(params.id);
  const detail = useCaseDetail(caseId);

  if (detail.isLoading) return <p>Loading…</p>;
  if (detail.isError) return <ErrorMessage error={detail.error} />;
  if (!detail.data) return null;

  const { case: caseOut, bill_lines: billLines, findings, totals, gate_reasons: gateReasons } = detail.data;
  const sure = findings.filter((f) => f.confidence === "sure");
  const needsReview = findings.filter((f) => f.confidence === "needs_review");

  return (
    <div>
      <h1>
        Case {caseOut.id} — {caseOut.patient_ref}
      </h1>
      <p className="case-meta">
        Scheme: {caseOut.scheme} · Status: {caseOut.status}
      </p>

      <AnalyseSection caseId={caseId} status={caseOut.status} />
      <LineCorrectionSection
        caseId={caseId}
        status={caseOut.status}
        billLines={billLines}
        gateReasons={gateReasons}
      />

      {/* Every figure below is the API's totals.*_paise, formatted only -- never
          summed or recomputed here (FR-35, FR-31). */}
      <div className="totals card">
        <h2>You may be overcharged {formatPaise(totals.headline_paise)}</h2>
        <div className="totals-secondary">
          <p>Possibly also {formatPaise(totals.possibly_also_paise)} — needs review</p>
          <p>Estimated proportionate deduction: {formatPaise(totals.proportionate_deduction_paise)}</p>
          <p>Itemisation requested: {formatPaise(totals.itemisation_paise)}</p>
          <p>
            not_checked: {totals.not_checked_count} items, {formatPaise(totals.not_checked_paise)}
          </p>
        </div>
      </div>

      <section aria-label="sure findings" className="findings-group">
        <h3>Sure</h3>
        {sure.length === 0 ? (
          <p>None.</p>
        ) : (
          sure.map((f) => <FindingCard key={f.id} caseId={caseId} finding={f} />)
        )}
      </section>

      <section aria-label="needs review findings" className="findings-group">
        <h3>Needs review</h3>
        {needsReview.length === 0 ? (
          <p>None.</p>
        ) : (
          needsReview.map((f) => <FindingCard key={f.id} caseId={caseId} finding={f} />)
        )}
      </section>

      <LetterSection caseId={caseId} status={caseOut.status} />
    </div>
  );
}

function FindingCard({ caseId, finding }: { caseId: number; finding: FindingOut }) {
  const citation = [finding.citation_document, finding.citation_section, finding.citation_version]
    .filter(Boolean)
    .join(" / ");

  const cardClass =
    finding.type === "suspicious_instruction_in_document"
      ? `finding finding-${finding.confidence} finding-alert`
      : `finding finding-${finding.confidence}`;

  return (
    <article className={cardClass}>
      {/* Every field here is plain JSX text -- never React's raw-HTML injection
          escape hatch (SEC-22). Citation and explanation text is untrusted document
          content. */}
      <div className="finding-header">
        <h4>{TYPE_LABELS[finding.type] ?? finding.type}</h4>
        <p className="finding-amount">{formatPaise(finding.amount_paise)}</p>
      </div>
      <p className={`finding-status finding-status-${finding.status}`}>
        {finding.confidence === "needs_review" ? "🟡 needs review" : "🟢 sure"} · status: {finding.status}
      </p>
      <p>{finding.explanation ?? "No AI explanation."}</p>
      <p className="citation">
        Citation: {citation}
        {finding.citation_chunk ? ` / ${finding.citation_chunk}` : ""}
      </p>
      {finding.status === "proposed" && <ReviewControls caseId={caseId} findingId={finding.id} />}
    </article>
  );
}

// FR-36. The server's response is the sole authority on whether a review is allowed --
// this component never predicts four-eyes eligibility, reviewer role, or a valid state
// transition; it just sends the request and shows whatever `detail` comes back.
function ReviewControls({ caseId, findingId }: { caseId: number; findingId: number }) {
  const { me } = useAuth();
  const reviewFinding = useReviewFinding(caseId);
  const [confirmingApprove, setConfirmingApprove] = useState(false);
  const [reason, setReason] = useState("");

  const csrfToken = me?.csrf_token ?? "";
  const busy = reviewFinding.isPending;

  function submit(action: "approve" | "reject", reviewReason?: string) {
    reviewFinding.mutate(
      { findingId, body: reviewReason ? { action, reason: reviewReason } : { action }, csrfToken },
      { onSuccess: () => setConfirmingApprove(false) },
    );
  }

  function handleApproveClick() {
    if (!confirmingApprove) {
      setConfirmingApprove(true);
      return;
    }
    submit("approve");
  }

  const trimmedReason = reason.trim();

  return (
    <div className="review-controls">
      <div className="button-row">
        {confirmingApprove ? (
          <>
            <button type="button" className="btn btn-primary" onClick={handleApproveClick} disabled={busy}>
              Confirm approve
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirmingApprove(false)}
              disabled={busy}
            >
              Cancel
            </button>
          </>
        ) : (
          <button type="button" className="btn btn-primary" onClick={handleApproveClick} disabled={busy}>
            Approve
          </button>
        )}
      </div>

      <div className="field">
        <label htmlFor={`reject-reason-${findingId}`}>Reject reason</label>
        <textarea
          id={`reject-reason-${findingId}`}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          disabled={busy}
          placeholder="Do not include patient names, IDs or other identifying details -- reasons are masked before storage, but keep them free of PHI as a matter of habit."
        />
        <button
          type="button"
          className="btn btn-danger"
          onClick={() => submit("reject", trimmedReason)}
          disabled={busy || !trimmedReason}
        >
          Reject
        </button>
      </div>

      {reviewFinding.isError && <ErrorMessage error={reviewFinding.error} />}
    </div>
  );
}

// FR-37. "Generate letter" appears only once the case has reached `approved` (§4) --
// the one state where POST /cases/{id}/letter succeeds -- and the letter view appears
// only once the case has reached `letter_ready`. Neither state is guessed here: both
// come straight from the case status the API already returned.
function LetterSection({ caseId, status }: { caseId: number; status: string }) {
  const { me } = useAuth();
  const generateLetter = useGenerateLetter(caseId);
  const letter = useLetter(caseId, status === "letter_ready");

  if (status === "approved") {
    return (
      <section aria-label="letter">
        <h3>Dispute letter</h3>
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => generateLetter.mutate(me?.csrf_token ?? "")}
          disabled={generateLetter.isPending}
        >
          Generate letter
        </button>
        {generateLetter.isError && <ErrorMessage error={generateLetter.error} />}
      </section>
    );
  }

  if (status === "letter_ready") {
    return (
      <section aria-label="letter" className="letter">
        <h3>Dispute letter</h3>
        <p className="notice notice-info">Draft only — BillShield never sends this letter; you send it yourself.</p>
        {letter.isLoading && <p>Loading…</p>}
        {letter.isError && <ErrorMessage error={letter.error} />}
        {letter.data && <pre>{letter.data.content}</pre>}
      </section>
    );
  }

  return null;
}

// FR-39. The button's visibility follows the server's own state machine exactly --
// only "extracted" and "analysis_partial" are statuses POST /cases/{id}/analyse
// accepts (§4); every other status shows neither the button nor the badge. On a 503
// the case has already moved to analysis_partial server-side with the rules findings
// kept (AI-06), so this refetches on both success and failure (useAnalyseCase's
// onSettled) rather than only on success.
function AnalyseSection({ caseId, status }: { caseId: number; status: CaseStatus }) {
  const { me } = useAuth();
  const analyseCase = useAnalyseCase(caseId);

  if (status !== "extracted" && status !== "analysis_partial") return null;

  return (
    <section aria-label="analyse">
      {status === "analysis_partial" && <p className="badge badge-partial">rules-only, no AI explanation</p>}
      <div className="button-row">
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => analyseCase.mutate(me?.csrf_token ?? "")}
          disabled={analyseCase.isPending}
        >
          {status === "analysis_partial" ? "Retry analysis" : "Analyse"}
        </button>
      </div>
      <p className="notice notice-info">This can take a few minutes.</p>
      {analyseCase.isError && <ErrorMessage error={analyseCase.error} />}
    </section>
  );
}

const PAISE_FIELDS = ["amount_paise", "quantity", "rate_paise"] as const;
type PaiseField = (typeof PAISE_FIELDS)[number];

const SUPERSEDE_STATUSES: CaseStatus[] = ["extracted", "analysed", "analysis_partial", "in_review"];
const CORRECTABLE_STATUSES: CaseStatus[] = ["extraction_mismatch", ...SUPERSEDE_STATUSES];

// FR-40. Shown on every status the server allows a correction from (§4, FR-04) -- a
// superset of Streamlit's "only right after a failed gate" behaviour. Blank means
// "leave this field unchanged" (replacing Streamlit's -1 sentinel); only digits are
// accepted since these are integer paise, never a rupee value (POLICY §2). The server's
// 409 ("an approved finding exists in this run") is shown verbatim rather than
// predicted client-side, the same pattern as FR-36.
function LineCorrectionSection({
  caseId,
  status,
  billLines,
  gateReasons,
}: {
  caseId: number;
  status: CaseStatus;
  billLines: BillLineOut[];
  gateReasons: string[];
}) {
  const { me } = useAuth();
  const correctLine = useCorrectLine(caseId);
  const [lineId, setLineId] = useState<number | null>(billLines[0]?.id ?? null);
  const [fields, setFields] = useState<Record<PaiseField, string>>({
    amount_paise: "",
    quantity: "",
    rate_paise: "",
  });
  const [reason, setReason] = useState("");

  if (!CORRECTABLE_STATUSES.includes(status) || billLines.length === 0) return null;

  const trimmedReason = reason.trim();
  const changedFields = PAISE_FIELDS.filter((f) => fields[f] !== "");
  const allDigits = changedFields.every((f) => /^\d+$/.test(fields[f]));
  const canSubmit = lineId !== null && trimmedReason !== "" && changedFields.length > 0 && allDigits;

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit || lineId === null) return;
    const body: { amount_paise?: number; quantity?: number; rate_paise?: number; reason: string } = {
      reason: trimmedReason,
    };
    for (const f of changedFields) body[f] = Number(fields[f]);
    correctLine.mutate({ lineId, body, csrfToken: me?.csrf_token ?? "" });
  }

  return (
    <section aria-label="line correction">
      <h3>Correct a line</h3>
      <BillLinesTable billLines={billLines} />
      {SUPERSEDE_STATUSES.includes(status) && (
        <p className="notice notice-warning">
          Submitting a correction here will supersede this run&apos;s proposed findings and start a new analysis
          run.
        </p>
      )}
      <form onSubmit={handleSubmit}>
        <div className="field">
          <label htmlFor="correction-line">Line to correct</label>
          <select
            id="correction-line"
            value={lineId ?? ""}
            onChange={(e) => setLineId(e.target.value ? Number(e.target.value) : null)}
          >
            {billLines.map((line) => (
              <option key={line.id} value={line.id}>
                Line {line.line_no}: {line.description}
              </option>
            ))}
          </select>
        </div>
        <div className="form-grid">
          {PAISE_FIELDS.map((f) => (
            <div className="field" key={f}>
              <label htmlFor={`correction-${f}`}>{f} (blank = unchanged)</label>
              <input
                id={`correction-${f}`}
                value={fields[f]}
                onChange={(e) => setFields((prev) => ({ ...prev, [f]: e.target.value }))}
              />
            </div>
          ))}
        </div>
        <div className="field">
          <label htmlFor="correction-reason">Reason</label>
          <input id="correction-reason" value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
        <button type="submit" className="btn btn-primary" disabled={!canSubmit || correctLine.isPending}>
          Submit correction
        </button>
      </form>
      {gateReasons.length > 0 && (
        <div className="notice notice-warning">
          <ul>
            {gateReasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
      {correctLine.isSuccess && (
        <p className={correctLine.data.gate_passed ? "notice notice-success" : "notice notice-warning"}>
          {correctLine.data.gate_passed
            ? "Correction applied — the extraction gate now passes."
            : "Correction applied, but the gate still fails."}
        </p>
      )}
      {correctLine.isSuccess && !correctLine.data.gate_passed && correctLine.data.gate_reasons.length > 0 && (
        <div className="notice notice-warning">
          <ul>
            {correctLine.data.gate_reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
      {correctLine.isError && <ErrorMessage error={correctLine.error} />}
    </section>
  );
}

// Display-only: lists the case's bill lines (FR-40) via the existing `formatPaise`
// formatter. Never sums or edits an amount -- purely a read view of data the page
// already fetched (FR-35).
function BillLinesTable({ billLines }: { billLines: BillLineOut[] }) {
  if (billLines.length === 0) return null;

  return (
    <div className="table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Description</th>
            <th>Code</th>
            <th className="num">Qty</th>
            <th className="num">Rate</th>
            <th className="num">Amount</th>
          </tr>
        </thead>
        <tbody>
          {billLines.map((line) => (
            <tr key={line.id}>
              <td>{line.line_no}</td>
              <td>
                {line.description}
                {line.corrected ? " (corrected)" : ""}
              </td>
              <td>{line.code ?? "—"}</td>
              <td className="num">{line.quantity}</td>
              <td className="num">{formatPaise(line.rate_paise)}</td>
              <td className="num">{formatPaise(line.amount_paise)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
