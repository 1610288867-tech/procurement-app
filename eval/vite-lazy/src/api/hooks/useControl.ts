import { useQuery } from "@tanstack/react-query";

import { api, type ControlEvidence } from "../client";

const PREVIEW_ROOT = ["submission-preview"] as const;
const EVIDENCE_ROOT = ["control-evidence"] as const;

export function useSubmissionPreview(
  requestId: string | null,
  requestVersion: number | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: [...PREVIEW_ROOT, requestId, requestVersion],
    queryFn: () => api.submissionPreview(requestId as string),
    enabled: enabled && requestId !== null && typeof requestVersion === "number",
    staleTime: 0,
  });
}

export function useControlEvidence(requestId: string | null, enabled: boolean) {
  return useQuery<ControlEvidence>({
    queryKey: [...EVIDENCE_ROOT, requestId],
    queryFn: () => api.controlEvidence(requestId as string),
    enabled: enabled && requestId !== null,
    staleTime: 0,
  });
}
