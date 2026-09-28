import { useState, type ChangeEvent, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { usePolicies, useUploadCase } from "../api/queries";
import { ErrorMessage } from "../components/ErrorMessage";
import type { CaseUploadRequest } from "../api/types";

function readFileAsText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error ?? new Error("could not read the file"));
    reader.readAsText(file);
  });
}

function readFileAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      // dataURL looks like "data:application/pdf;base64,<data>" -- only the part after
      // the comma is the base64 payload the API expects (FR-38).
      const result = reader.result as string;
      const commaIndex = result.indexOf(",");
      resolve(commaIndex >= 0 ? result.slice(commaIndex + 1) : result);
    };
    reader.onerror = () => reject(reader.error ?? new Error("could not read the file"));
    reader.readAsDataURL(file);
  });
}

// FR-38: policy picker + a .json/.pdf file input. The bill's parsed/decoded content is
// never rendered here -- only the server's response (the new case's id, or an error) is
// shown, so unmasked bill text (possible PHI in a line description) never reaches the
// screen before the server has had a chance to process and mask it (DECISIONS #40).
export function UploadPage() {
  const { me } = useAuth();
  const navigate = useNavigate();
  const policies = usePolicies();
  const uploadCase = useUploadCase();

  const [policyId, setPolicyId] = useState<number | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    setLocalError(null);
    setFile(event.target.files?.[0] ?? null);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLocalError(null);
    if (policyId === null || !file) return;

    let body: CaseUploadRequest;
    if (file.name.toLowerCase().endsWith(".pdf")) {
      const pdf_base64 = await readFileAsBase64(file);
      body = { policy_id: policyId, pdf_base64 };
    } else {
      const text = await readFileAsText(file);
      try {
        body = { policy_id: policyId, bill: JSON.parse(text) as Record<string, unknown> };
      } catch {
        setLocalError("Could not parse the bill as JSON.");
        return;
      }
    }

    uploadCase.mutate(
      { body, csrfToken: me?.csrf_token ?? "" },
      { onSuccess: (created) => navigate(`/cases/${created.id}`) },
    );
  }

  if (policies.isLoading) return <p>Loading…</p>;
  if (policies.isError) return <ErrorMessage error={policies.error} />;

  const policyList = policies.data ?? [];

  return (
    <div>
      <h1>Upload a bill</h1>
      {policyList.length === 0 ? (
        <p>No policies loaded yet. Ask an admin to load one via POST /admin/policies.</p>
      ) : (
        <form onSubmit={(e) => void handleSubmit(e)}>
          <div className="field">
            <label htmlFor="upload-policy">Policy / scheme</label>
            <select
              id="upload-policy"
              value={policyId ?? ""}
              onChange={(e) => setPolicyId(e.target.value ? Number(e.target.value) : null)}
            >
              <option value="">Select a policy…</option>
              {policyList.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.scheme} · {p.title} · {p.version}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="upload-file">Bill file (.json or .pdf)</label>
            <input id="upload-file" type="file" accept=".json,.pdf" onChange={handleFileChange} />
          </div>
          <button type="submit" className="btn btn-primary" disabled={uploadCase.isPending || policyId === null || !file}>
            Upload
          </button>
          {localError && (
            <p role="alert" className="alert">
              {localError}
            </p>
          )}
          {uploadCase.isError && <ErrorMessage error={uploadCase.error} />}
        </form>
      )}
    </div>
  );
}
