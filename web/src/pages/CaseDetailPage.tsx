import { useParams } from "react-router-dom";
import { useCaseDetail } from "../api/queries";
import { formatPaise } from "../money";
import { ErrorMessage } from "../components/ErrorMessage";
import type { FindingOut, FindingType } from "../api/types";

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

  const { case: caseOut, findings, totals } = detail.data;
  const sure = findings.filter((f) => f.confidence === "sure");
  const needsReview = findings.filter((f) => f.confidence === "needs_review");

  return (
    <div>
      <h1>
        Case {caseOut.id} — {caseOut.patient_ref}
      </h1>
      <p>
        Scheme: {caseOut.scheme} · Status: {caseOut.status}
      </p>

      {/* Every figure below is the API's totals.*_paise, formatted only -- never
          summed or recomputed here (FR-35, FR-31). */}
      <h2>You may be overcharged {formatPaise(totals.headline_paise)}</h2>
      <p>Possibly also {formatPaise(totals.possibly_also_paise)} — needs review</p>
      <p>Estimated proportionate deduction: {formatPaise(totals.proportionate_deduction_paise)}</p>
      <p>Itemisation requested: {formatPaise(totals.itemisation_paise)}</p>
      <p>
        not_checked: {totals.not_checked_count} items, {formatPaise(totals.not_checked_paise)}
      </p>

      <section aria-label="sure findings">
        <h3>Sure</h3>
        {sure.length === 0 ? <p>None.</p> : sure.map((f) => <FindingCard key={f.id} finding={f} />)}
      </section>

      <section aria-label="needs review findings">
        <h3>Needs review</h3>
        {needsReview.length === 0 ? (
          <p>None.</p>
        ) : (
          needsReview.map((f) => <FindingCard key={f.id} finding={f} />)
        )}
      </section>
    </div>
  );
}

function FindingCard({ finding }: { finding: FindingOut }) {
  const citation = [finding.citation_document, finding.citation_section, finding.citation_version]
    .filter(Boolean)
    .join(" / ");

  return (
    <article>
      {/* Every field here is plain JSX text -- never React's raw-HTML injection
          escape hatch (SEC-22). Citation and explanation text is untrusted document
          content. */}
      <h4>{TYPE_LABELS[finding.type] ?? finding.type}</h4>
      <p>{formatPaise(finding.amount_paise)}</p>
      <p>
        {finding.confidence === "needs_review" ? "🟡 needs review" : "🟢 sure"} · status: {finding.status}
      </p>
      <p>{finding.explanation ?? "No AI explanation."}</p>
      <p>
        Citation: {citation}
        {finding.citation_chunk ? ` / ${finding.citation_chunk}` : ""}
      </p>
    </article>
  );
}
