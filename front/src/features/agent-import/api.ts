import { api } from "@/api/client";
import type {
  AgentImportArtifactOut,
  AgentImportAttemptOut,
  AgentImportCaseOut,
  AgentImportMessageOut,
} from "@/api/types";

function mutationHeaders(version: number, includeIdempotency = false): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "If-Match": `"${version}"`,
  };
  if (includeIdempotency) {
    headers["Idempotency-Key"] = typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }
  return headers;
}

export async function fetchAgentImportCases(): Promise<AgentImportCaseOut[]> {
  const { data } = await api.get<AgentImportCaseOut[]>("/agent-import-cases");
  return data;
}

export async function fetchAgentImportCase(caseId: string): Promise<AgentImportCaseOut> {
  const { data } = await api.get<AgentImportCaseOut>(`/agent-import-cases/${caseId}`);
  return data;
}

export async function fetchAgentImportMessages(caseId: string): Promise<AgentImportMessageOut[]> {
  const { data } = await api.get<AgentImportMessageOut[]>(`/agent-import-cases/${caseId}/messages`);
  return data;
}

export async function fetchAgentImportAttempts(caseId: string): Promise<AgentImportAttemptOut[]> {
  const { data } = await api.get<AgentImportAttemptOut[]>(`/agent-import-cases/${caseId}/attempts`);
  return data;
}

export async function fetchAgentImportArtifacts(caseId: string): Promise<AgentImportArtifactOut[]> {
  const { data } = await api.get<AgentImportArtifactOut[]>(`/agent-import-cases/${caseId}/artifacts`);
  return data;
}

export async function answerAgentImportCase(
  caseId: string,
  content: string,
  version: number,
): Promise<AgentImportCaseOut> {
  const { data } = await api.post<AgentImportCaseOut>(
    `/agent-import-cases/${caseId}/messages`,
    { content },
    { headers: mutationHeaders(version, true) },
  );
  return data;
}

export async function approveAgentImportCase(caseId: string, version: number): Promise<AgentImportCaseOut> {
  const { data } = await api.post<AgentImportCaseOut>(
    `/agent-import-cases/${caseId}/review/approve`,
    {},
    { timeout: 600_000, headers: mutationHeaders(version) },
  );
  return data;
}

export async function reworkAgentImportCase(
  caseId: string,
  feedback: string,
  version: number,
): Promise<AgentImportCaseOut> {
  const { data } = await api.post<AgentImportCaseOut>(
    `/agent-import-cases/${caseId}/review/rework`,
    { feedback },
    { headers: mutationHeaders(version) },
  );
  return data;
}

export interface AgentModelSettingsOut {
  base_url: string;
  model: string;
  has_api_key: boolean;
  api_key_masked: string | null;
  reasoning_effort: string;
  max_output_tokens: number;
  configured: boolean;
  editable: boolean;
  mcp_agent_import_enabled: boolean;
  source: string;
}

export interface AgentModelSettingsUpdateIn {
  base_url: string;
  model: string;
  api_key?: string;
  clear_api_key?: boolean;
  reasoning_effort?: string;
  max_output_tokens?: number;
}

export interface AgentModelTestOut {
  ok: boolean;
  status: number | null;
  latency_ms: number;
  model?: string;
  error?: string;
}

export async function fetchAgentModelSettings(): Promise<AgentModelSettingsOut> {
  const { data } = await api.get<AgentModelSettingsOut>("/agent-import/model-settings");
  return data;
}

export async function saveAgentModelSettings(
  payload: AgentModelSettingsUpdateIn,
): Promise<AgentModelSettingsOut> {
  const { data } = await api.put<AgentModelSettingsOut>("/agent-import/model-settings", payload);
  return data;
}

export async function testAgentModelSettings(payload: {
  base_url?: string;
  model?: string;
  api_key?: string;
}): Promise<AgentModelTestOut> {
  const { data } = await api.post<AgentModelTestOut>("/agent-import/model-settings/test", payload, {
    timeout: 30_000,
  });
  return data;
}

export async function stopAgentImportCase(caseId: string): Promise<AgentImportCaseOut> {
  const { data } = await api.post<AgentImportCaseOut>(`/agent-import-cases/${caseId}/stop`);
  return data;
}
