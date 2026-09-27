import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "./client";
import type { CaseDetailOut, CaseOut, LetterOut, ReviewRequest, ReviewResultOut } from "./types";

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
