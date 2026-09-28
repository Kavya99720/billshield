import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "./client";
import type {
  CaseDetailOut,
  CaseOut,
  CaseUploadRequest,
  CorrectionOut,
  LetterOut,
  LineCorrectionRequest,
  PolicyOut,
  ReviewRequest,
  ReviewResultOut,
} from "./types";

// Shared query keys/fns so the cases list and the case detail page (DECISIONS #30)
// read from the same cache entry for a given case id.

export function useReviewQueue() {
  return useQuery({
    queryKey: ["review-queue"],
    queryFn: () => apiFetch<CaseOut[]>("/review-queue"),
  });
}

export function useCaseDetail(caseId: number) {
  return useQuery({
    queryKey: ["case", caseId],
    queryFn: () => apiFetch<CaseDetailOut>(`/cases/${caseId}`),
  });
}

// FR-36: approve/reject a proposed finding. The caller supplies the CSRF token from
// the signed-in session (AuthProvider's in-memory state, SEC-22) -- never read from
// storage here. On success, both the case detail and the review queue are refetched
// so every displayed status comes from the server, never computed client-side.
export function useReviewFinding(caseId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ findingId, body, csrfToken }: { findingId: number; body: ReviewRequest; csrfToken: string }) =>
      apiFetch<ReviewResultOut>(`/findings/${findingId}/review`, { method: "POST", body, csrfToken }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
    },
  });
}

// FR-37: generate the draft letter (only valid once case.status === "approved") and
// view it (only once case.status === "letter_ready"). Generation refetches the case so
// the page picks up the new status from the server.
export function useGenerateLetter(caseId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (csrfToken: string) =>
      apiFetch<LetterOut>(`/cases/${caseId}/letter`, { method: "POST", csrfToken }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
      void queryClient.invalidateQueries({ queryKey: ["letter", caseId] });
    },
  });
}

export function useLetter(caseId: number, enabled: boolean) {
  return useQuery({
    queryKey: ["letter", caseId],
    queryFn: () => apiFetch<LetterOut>(`/cases/${caseId}/letter`),
    enabled,
  });
}

// FR-38: GET /policies for the upload picker.
export function usePolicies() {
  return useQuery({
    queryKey: ["policies"],
    queryFn: () => apiFetch<PolicyOut[]>("/policies"),
  });
}

// FR-38: POST /cases. On success, the caller navigates to /cases/{id}; the review
// queue is invalidated since a case can move straight into it later.
export function useUploadCase() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ body, csrfToken }: { body: CaseUploadRequest; csrfToken: string }) =>
      apiFetch<CaseOut>("/cases", { method: "POST", body, csrfToken }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
    },
  });
}

// FR-39: POST /cases/{id}/analyse. Refetches on both success and the 503
// analysis_partial path (AI-06) -- the case has already moved server-side either way,
// and the 503 body itself carries no CaseDetailOut for the page to use directly.
export function useAnalyseCase(caseId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (csrfToken: string) => apiFetch<CaseDetailOut>(`/cases/${caseId}/analyse`, { method: "POST", csrfToken }),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
    },
  });
}

// FR-40: POST /cases/{id}/lines/{line_id}/correct.
export function useCorrectLine(caseId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      lineId,
      body,
      csrfToken,
    }: {
      lineId: number;
      body: LineCorrectionRequest;
      csrfToken: string;
    }) => apiFetch<CorrectionOut>(`/cases/${caseId}/lines/${lineId}/correct`, { method: "POST", body, csrfToken }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["case", caseId] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
    },
  });
}
