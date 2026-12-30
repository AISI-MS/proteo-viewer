import { api } from "@/api/client";
import type { AgentImportCaseOut } from "@/api/types";

export type CandidateSection = "matches" | "peptides" | "proteins" | "spectra";
export type CandidateRecord = Record<string, unknown> & { id: string };

export interface CandidatePreviewData {
  case_id: string;
  version: number;
  candidate_sha256: string;
  read_only: true;
  analysis_category: string;
  source_profile: string;
  semantic_available: boolean;
  section: CandidateSection;
  counts: Record<CandidateSection, number | null>;
  items: CandidateRecord[];
  total: number;
  page: number;
  page_size: number;
  warnings: string[];
}

export interface CandidateSpectrum {
  case_id: string;
  version: number;
  candidate_sha256: string;
  spectrum_id: string;
  run_id: string;
  ms_level: number;
  scan: number;
  native_id: string;
  rt_seconds: number;
  mz: number[];
  intensity: number[];
  total_peak_count: number;
  displayed_peak_count: number;
}

export function candidatePreviewKey(item: AgentImportCaseOut): string {
  return `${item.case_id}:${item.version}:${item.candidate_zp_sha256 ?? ""}`;
}

export async function fetchCandidatePreview(item: AgentImportCaseOut, section: CandidateSection, page: number, search: string): Promise<CandidatePreviewData> {
  const { data } = await api.get<CandidatePreviewData>(`/agent-import-cases/${item.case_id}/preview`, {
    params: { version: item.version, candidate_sha256: item.candidate_zp_sha256, section, page, page_size: 25, search },
  });
  if (data.read_only !== true || !Array.isArray(data.items) || !data.counts || !Array.isArray(data.warnings)
    || !["matches", "peptides", "proteins", "spectra"].every(section => data.counts[section as CandidateSection] === null || Number.isInteger(data.counts[section as CandidateSection]))) {
    throw new Error("The server returned an invalid candidate preview. Approval remains disabled.");
  }
  return data;
}

export async function fetchCandidateSpectrum(item: AgentImportCaseOut, spectrumId: string): Promise<CandidateSpectrum> {
  const { data } = await api.get<CandidateSpectrum>(`/agent-import-cases/${item.case_id}/preview/spectrum`, {
    params: { version: item.version, candidate_sha256: item.candidate_zp_sha256, spectrum_id: spectrumId },
  });
  return data;
}
