import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "./client";
import type { CaseDetailOut, CaseOut } from "./types";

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
