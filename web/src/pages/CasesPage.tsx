import { Link } from "react-router-dom";
import { useCaseDetail, useReviewQueue } from "../api/queries";
import { formatPaise } from "../money";
import { ErrorMessage } from "../components/ErrorMessage";
import type { CaseOut } from "../api/types";

// DECISIONS #30: the list is the review queue (analysed/analysis_partial/in_review),
// plus one GET /cases/{id} per row for its headline_paise -- CaseOut itself carries
// no totals, and there is no "list cases with totals" endpoint. A case in some other
// status (uploaded, extracted, approved, letter_ready) won't appear here, but is
// still reachable directly at /cases/:id.
export function CasesPage() {
  const queue = useReviewQueue();

  if (queue.isLoading) return <p>Loading…</p>;
  if (queue.isError) return <ErrorMessage error={queue.error} />;

  const cases = queue.data ?? [];
  if (cases.length === 0) return <p>No cases are awaiting review.</p>;

  return (
    <div>
      <h1>Review queue</h1>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Patient ref</th>
              <th>Scheme</th>
              <th>Status</th>
              <th className="num">You may be overcharged</th>
            </tr>
          </thead>
          <tbody>
            {cases.map((c) => (
              <CaseRow key={c.id} caseOut={c} />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function CaseRow({ caseOut }: { caseOut: CaseOut }) {
  const detail = useCaseDetail(caseOut.id);

  return (
    <tr>
      <td>
        <Link to={`/cases/${caseOut.id}`}>{caseOut.patient_ref}</Link>
      </td>
      <td>{caseOut.scheme}</td>
      <td>{caseOut.status}</td>
      <td className="num">
        {detail.isLoading && "…"}
        {detail.isError && "—"}
        {detail.data && formatPaise(detail.data.totals.headline_paise)}
      </td>
    </tr>
  );
}
