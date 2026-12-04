import type { ControlEvidence } from "../api/client";

export function evidenceFilename(requestCode: string): string {
  return `${requestCode}-control-evidence.json`;
}

export function evidenceJson(evidence: ControlEvidence): string {
  return JSON.stringify(evidence, null, 2);
}

export function downloadControlEvidence(
  evidence: ControlEvidence,
  requestCode: string,
): void {
  const blob = new Blob([evidenceJson(evidence)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = evidenceFilename(requestCode);
  link.rel = "noopener";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}
