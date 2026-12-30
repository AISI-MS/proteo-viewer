import type { AgentImportArtifactOut, AgentImportAttemptOut, AgentImportCaseOut, AgentImportMessageOut, DatasetCapabilityReport } from "@/api/types";
import { api } from "@/api/client";
import { DataLoadError } from "@/components/common/data-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CapabilityReportPanel } from "@/features/dataset-capabilities/CapabilityReportPanel";
import { TransitionLink } from "@/features/page-transition";
import { parseApiError } from "@/lib/apiError";
import { cn } from "@/lib/utils";
import { SaveImportRecipe } from "./ImportRecipe";
import { PublishedFeedback } from "./PublishedFeedback";
import type { AgentWorkflowNode } from "./workflow";

interface Props {
  selected: AgentWorkflowNode;
  item: AgentImportCaseOut;
  messages: AgentImportMessageOut[];
  artifacts?: AgentImportArtifactOut[];
  attempts?: AgentImportAttemptOut[];
  onError: (message: string) => void;
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function recordedMessages(selected: AgentWorkflowNode, messages: AgentImportMessageOut[]): AgentImportMessageOut[] {
  const ordered = [...messages].sort((first, second) => first.sequence_no - second.sequence_no);
  const position = ordered.findIndex(message => `message:${message.message_id}` === selected.id);
  if (position >= 0) return ordered.slice(0, position + 1);
  return ordered.filter(message => message.context_revision <= selected.revision && Date.parse(message.created_at) <= Date.parse(selected.createdAt));
}

function arrayLength(value: unknown): number {
  return Array.isArray(value) ? value.length : 0;
}

function Detail({ label, value, mono = false }: {label: string; value: string; mono?: boolean}) {
  return <div><dt className="text-xs text-muted-foreground">{label}</dt><dd className={cn("mt-0.5 break-words", mono && "break-all font-mono text-xs")}>{value}</dd></div>;
}

function CandidateDiagnostic({ payload }: {payload: Record<string, unknown>}) {
  const errors = Array.isArray(payload.errors) ? payload.errors : [];
  return <div className="mt-2 space-y-2" data-testid="candidate-diagnostic">
    <div className="text-xs">Candidate attempt {String(payload.candidate_attempt ?? "?")} · revision {String(payload.context_revision ?? "?")} · rejected</div>
    <ul className="space-y-1 text-xs text-destructive">{errors.map((value, index) => {
      const error = record(value);
      const location = Array.isArray(error?.loc) ? error.loc.map(String).join(".") : "";
      return <li key={index}><code>{location || "candidate"}</code>: {String(error?.msg ?? "Invalid candidate")}</li>;
    })}</ul>
    <details><summary className="cursor-pointer text-xs">Inspect redacted rejected candidate</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3 text-xs">{JSON.stringify(payload, null, 2)}</pre></details>
  </div>;
}

export function AgentCaseNodeContent({ selected, item, messages, artifacts, attempts, onError }: Props) {
  const scoped = recordedMessages(selected, messages);
  const research = selected.kind === "strategy_ready";
  const mapping = ["candidate_ready", "candidate_needs_user", "review_approved", "review_needs_user", "review_repair_requested", "review_repair_stopped"].includes(selected.kind);
  const validation = ["verifying", "ready_for_review", "verification_failed", "FAILED", "ENGINEERING", "preview"].includes(selected.kind);
  const completed = ["SUCCESS", "import_success", "auto_delivery_committed"].includes(selected.kind) && item.status === "SUCCESS";
  const blueprint = research ? record(record(selected.payload?.strategy)?.blueprint) : null;
  const candidateMessage = [...scoped].reverse().find(message => record(message.structured_payload?.candidate));
  const candidate = record(candidateMessage?.structured_payload?.candidate);
  const conversion = record(candidate?.zp_conversion_plan);
  const mappingPlan = record(conversion?.declarative_plan) ?? record(conversion?.mapping_plan);
  const reviewMessage = [...scoped].reverse().find(message => message.sequence_no > (candidateMessage?.sequence_no ?? Infinity) && record(message.structured_payload?.review));
  const review = record(reviewMessage?.structured_payload?.review);
  const verification = record(selected.payload?.verification) ?? (selected.revision === item.context_revision && ["preview", "FAILED", "ENGINEERING", "SUCCESS", "import_success", "auto_delivery_committed"].includes(selected.kind) ? item.verification : null);
  const report = record(verification?.dataset_capability_report);
  const capabilityReport = report && Array.isArray(report.entities) && Array.isArray(report.views) ? report as unknown as DatasetCapabilityReport : null;
  const reportError = record(verification?.dataset_capability_report_error);
  const visibleArtifacts = artifacts?.filter(artifact => {
    const revision = artifact.structured_payload?.context_revision;
    return typeof revision === "number" ? revision === selected.revision : Date.parse(artifact.created_at) <= Date.parse(selected.createdAt);
  });
  const handover = artifacts?.filter(artifact => artifact.artifact_type === "handover").at(-1);

  async function downloadHandover() {
    try {
      const response = await api.get(`/agent-import-cases/${item.case_id}/handover`, {responseType: "blob"});
      const url = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = "HANDOVER.md";
      link.click();
      URL.revokeObjectURL(url);
    } catch (cause) {
      onError(parseApiError(cause).message ?? "Could not download the handover.");
    }
  }

  return <div className="space-y-4" data-testid="agent-node-content">
    {blueprint && <section className="space-y-3 border-t border-border/60 pt-4" data-testid="agent-node-blueprint">
      <h3 className="text-sm font-medium">Agent 1 Dataset Blueprint</h3>
      <dl className="grid grid-cols-2 gap-3 text-xs">
        <Detail label="Dataset family" value={String(blueprint.dataset_family ?? "Unknown")} />
        <Detail label="Source assets" value={String(arrayLength(blueprint.source_assets))} />
        <Detail label="Scientific entities" value={String(arrayLength(blueprint.scientific_entities))} />
        <Detail label="Proposed views" value={String(arrayLength(blueprint.visualizations))} />
      </dl>
      {typeof blueprint.executive_summary === "string" && <p className="whitespace-pre-wrap text-sm leading-relaxed text-muted-foreground">{blueprint.executive_summary}</p>}
      <details className="text-xs"><summary className="cursor-pointer text-muted-foreground">Inspect complete DatasetBlueprint JSON</summary><pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3">{JSON.stringify(blueprint, null, 2)}</pre></details>
    </section>}

    {mapping && mappingPlan && <section className="space-y-3 border-t border-border/60 pt-4" data-testid="agent-node-mapping">
      <h3 className="text-sm font-medium">ZP mapping plan</h3>
      <dl className="grid grid-cols-2 gap-3 text-xs">
        <Detail label="Protocol" value={String(mappingPlan.plan_id ?? mappingPlan.adapter_id ?? "Unknown")} mono />
        <Detail label="Source files" value={String(arrayLength(mappingPlan.sources ?? mappingPlan.source_files))} />
        <Detail label="Mapped fields" value={String(arrayLength(mappingPlan.field_mappings))} />
        <Detail label="Declared unmapped" value={String(Object.values(record(mappingPlan.unmapped_fields) ?? {}).reduce<number>((total, value) => total + arrayLength(value), 0))} />
      </dl>
      {review && <div className="flex items-center gap-2 text-xs"><span className="text-muted-foreground">Agent 1 review</span><Badge variant={review.status === "APPROVED" ? "success" : "outline"}>{String(review.status ?? "Unknown")}</Badge></div>}
      <details className="text-xs"><summary className="cursor-pointer text-muted-foreground">Inspect complete mapping JSON</summary><pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3">{JSON.stringify(mappingPlan, null, 2)}</pre></details>
    </section>}

    {validation && capabilityReport && <CapabilityReportPanel report={capabilityReport} />}
    {validation && reportError && <DataLoadError compact message={`Capability report is invalid (${String(reportError.code)}): ${String(reportError.message)}`} />}
    {validation && verification && !capabilityReport && !reportError && <p className="text-xs text-muted-foreground">Recorded verification results are available in Technical details.</p>}

    {completed && <section className="space-y-3 border-t border-border/60 pt-4" data-testid="agent-node-delivery">
      {item.dataset_slug && <><div><h3 className="font-medium">Dataset import complete</h3><p className="mt-1 text-xs text-muted-foreground">The approved .zp is registered in Viewer.</p></div><Button asChild className="w-full"><TransitionLink to={`/datasets/${item.dataset_slug}`}>Open dataset</TransitionLink></Button></>}
      <details className="rounded-md border border-border/60 p-3 text-xs"><summary className="cursor-pointer font-medium">Delivery options</summary><div className="mt-3 space-y-4">
        {item.ever_published && <SaveImportRecipe caseId={item.case_id} defaultName={item.source_profile} />}
        {handover && <section className="space-y-3"><h3 className="font-medium">Verified HANDOVER.md</h3><Button variant="outline" onClick={() => void downloadHandover()}>Download HANDOVER.md</Button><details><summary className="cursor-pointer text-muted-foreground">Read original recorded handover</summary><pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3">{String(handover.structured_payload?.markdown ?? "")}</pre></details></section>}
        {!item.ever_published && !handover && <p className="text-muted-foreground">No delivery options have been recorded.</p>}
      </div></details>
      {item.ever_published && <details className="rounded-md border border-border/60 p-3 text-xs"><summary className="cursor-pointer font-medium">Report a problem</summary><div className="mt-3"><PublishedFeedback caseId={item.case_id} datasetSlug={item.dataset_slug ?? undefined} /></div></details>}
    </section>}

    <details className="border-t border-border/60 pt-3 text-xs" data-testid="agent-node-technical-details">
      <summary className="cursor-pointer text-muted-foreground">Technical details</summary>
      <div className="mt-4 space-y-5">
        {selected.payload && <section><h3 className="mb-2 font-medium">{selected.id.startsWith("case-status:") ? "Current case evidence" : "Recorded node evidence"}</h3><pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3">{JSON.stringify(selected.payload, null, 2)}</pre></section>}
        <section><h3 className="mb-3 font-medium">Current case metadata</h3><dl className="space-y-3">
          {item.deadline_at && <Detail label="Execution deadline" value={item.deadline_at} />}
          {item.model_tokens_reserved !== undefined && <Detail label="Request reservation units (not billed tokens)" value={String(item.model_tokens_reserved)} />}
          <Detail label="Fingerprint" value={item.dataset_fingerprint} mono /><Detail label="Source" value={item.source_ref} mono />
          <Detail label="Attempts" value={`${item.autonomous_attempt_used} autonomous / ${item.guided_attempt_no} guided`} />
          {item.candidate_zp_sha256 && <Detail label="Current candidate SHA-256" value={item.candidate_zp_sha256} mono />}
        </dl></section>
        <section><h3 className="mb-3 font-medium">Attempts · revision {selected.revision}</h3><div className="space-y-2">{attempts?.filter(attempt => attempt.context_revision === selected.revision).map(attempt => <div key={attempt.attempt_id} className="flex justify-between gap-3 rounded-md border border-border/60 p-2"><span>#{attempt.attempt_no}</span><Badge variant={attempt.result === "SUCCESS" || attempt.result === "PASSED" ? "success" : attempt.result === "FAILED" ? "destructive" : "outline"}>{attempt.result}</Badge></div>)}{attempts?.filter(attempt => attempt.context_revision === selected.revision).length === 0 && <p className="text-muted-foreground">No attempts yet.</p>}</div></section>
        <section><h3 className="mb-3 font-medium">Binary artifacts</h3><div className="space-y-2">{visibleArtifacts?.map(artifact => <div key={artifact.artifact_id} className="rounded-md border border-border/60 p-2"><div className="font-medium">{artifact.artifact_type}</div><div className="mt-1 break-all font-mono text-muted-foreground">{artifact.sha256}</div><div className="mt-1 text-muted-foreground">{artifact.size_bytes.toLocaleString()} bytes</div>{artifact.artifact_type === "candidate_diagnostic" && artifact.structured_payload && <CandidateDiagnostic payload={artifact.structured_payload} />}</div>)}{visibleArtifacts?.length === 0 && <p className="text-muted-foreground">No artifacts yet.</p>}</div></section>
        {verification && <section><h3 className="mb-3 font-medium">Deep verification</h3><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3">{JSON.stringify(verification, null, 2)}</pre></section>}
      </div>
    </details>
  </div>;
}
