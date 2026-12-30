import type { AgentImportArtifactOut, AgentImportCaseOut, AgentImportMessageOut } from "@/api/types";

export interface AgentWorkflowNode {
  id: string;
  title: string;
  actor: string;
  content: string;
  revision: number;
  createdAt: string;
  kind: string;
  payload: Record<string, unknown> | null;
  branch: boolean;
  preview?: boolean;
  failed?: boolean;
}

const EVENT_TITLES: Record<string, string> = {
  case_created: "Import case received",
  analyzing: "Research source data",
  strategy_ready: "Dataset Blueprint ready",
  candidate_ready: "Candidate mapping proposed",
  candidate_needs_user: "Implementation needs input",
  review_approved: "Agent 1 approved the plan",
  review_needs_user: "Review needs your input",
  review_repair_requested: "Review requested a repair",
  review_repair_stopped: "Automatic repair stopped",
  verifying: "Execute and validate candidate",
  ready_for_review: "Candidate validation completed",
  verification_failed: "Validation needs attention",
  user_answer: "Your answer recorded",
  rework_requested: "Your changes requested",
  import_success: "Dataset registered",
  auto_delivery_committed: "Test delivery committed",
  delivery_started: "Registering the approved dataset",
  stop_requested: "Stop requested",
  stopped: "Case stopped",
  engineering_queued: "Engineering capability required",
};

export function buildAgentWorkflow(
  item: AgentImportCaseOut,
  messages: AgentImportMessageOut[],
  artifacts: AgentImportArtifactOut[],
): AgentWorkflowNode[] {
  const nodes: AgentWorkflowNode[] = [...messages].sort((first, second) => first.sequence_no - second.sequence_no).map(message => {
    const event = String(message.structured_payload?.event ?? "");
    return {
      id: `message:${message.message_id}`, title: EVENT_TITLES[event] ?? message.message_kind.replaceAll("_", " "),
      actor: message.sender_type, content: message.content, revision: message.context_revision,
      createdAt: message.created_at, kind: event || message.message_kind, payload: message.structured_payload,
      branch: message.sender_type === "USER" || event === "review_repair_requested" || event === "review_repair_stopped",
      failed: (event === "verification_failed" && message.message_kind !== "QUESTION") || event === "review_repair_stopped",
    };
  });
  for (const artifact of artifacts) {
    const payload = artifact.structured_payload;
    if (artifact.artifact_type !== "model_request" || !payload) continue;
    const role = String(payload.role ?? "model");
    const failed = Boolean(payload.error_type);
    nodes.push({
      id: `artifact:${artifact.artifact_id}`,
      title: failed ? "Model request failed" : String(payload.phase ?? role).includes("tools") ? "Research tool round completed" : `${role === "implementation" ? "Implementation" : role === "review" ? "Review" : "Research"} response received`,
      actor: role === "implementation" ? "AGENT_2" : "AGENT_1",
      content: failed ? `${String(payload.error_type)}${payload.error_code ? ` · ${String(payload.error_code)}` : ""}` : `${String(payload.response_model ?? payload.request_model ?? "Configured model")} · ${String(payload.finish_reason ?? "Response recorded")}`,
      revision: Number(payload.context_revision ?? messages.filter(message => message.created_at <= artifact.created_at).at(-1)?.context_revision ?? 1),
      createdAt: artifact.created_at, kind: failed ? "request_failed" : "model_request", payload, branch: failed, failed,
    });
  }
  nodes.sort((first, second) => first.createdAt.localeCompare(second.createdAt));
  if (item.status === "READY_FOR_REVIEW" && item.delivery_policy !== "auto_test" && item.candidate_zp_sha256) {
    nodes.push({
      id: `preview:${item.case_id}:${item.context_revision}:${item.candidate_zp_sha256}`,
      title: "Preview validated candidate", actor: "SYSTEM", revision: item.context_revision, createdAt: item.updated_at,
      content: "Browse the actual candidate data before confirming import. No dataset is registered by opening this preview.",
      kind: "preview", payload: null, branch: false, preview: true,
    });
  } else if (["FAILED", "STOPPED", "SUCCESS", "WAITING_AUTHORIZATION", "ENGINEERING"].includes(item.status)) {
    const title = item.status === "SUCCESS" ? "Import committed" : item.status === "FAILED" ? "Case stopped with an error" : item.status === "STOPPED" ? "Case stopped" : item.status === "ENGINEERING" ? "Engineering gate pending" : "Historical authorization required";
    nodes.push({id: `state:${item.case_id}:${item.context_revision}:${item.status}`, title, actor: "SYSTEM", revision: item.context_revision,
      createdAt: item.updated_at, content: String(item.verification?.summary ?? item.status.replaceAll("_", " ")),
      kind: item.status, payload: item.verification, branch: item.status === "FAILED", failed: item.status === "FAILED"});
  }
  return nodes;
}
