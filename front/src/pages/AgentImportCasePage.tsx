import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileSearch, Loader2, MessageSquare, OctagonX, RefreshCw } from "lucide-react";
import { useParams } from "react-router-dom";

import type { AgentImportCaseOut } from "@/api/types";
import { api } from "@/api/client";
import { PageHeader } from "@/components/common/page-header";
import { PageLoading } from "@/components/common/page-loading";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  answerAgentImportCase,
  approveAgentImportCase,
  fetchAgentImportArtifacts,
  fetchAgentImportAttempts,
  fetchAgentImportCase,
  fetchAgentImportMessages,
  reworkAgentImportCase,
  stopAgentImportCase,
} from "@/features/agent-import/api";
import { usePageTransitionReady, useTransitionNavigate } from "@/features/page-transition";
import { parseApiError } from "@/lib/apiError";
import { AgentCaseWorkspace } from "@/features/agent-import/AgentCaseWorkspace";
import { AgentCaseNodeContent } from "@/features/agent-import/AgentCaseNodeContent";
import { CandidatePreview } from "@/features/agent-import/CandidatePreview";
import { candidatePreviewKey } from "@/features/agent-import/candidatePreviewApi";

const TERMINAL_STATUSES = new Set(["SUCCESS", "FAILED", "STOPPED"]);

function statusVariant(status: string): "default" | "outline" | "secondary" | "success" | "destructive" {
  if (status === "SUCCESS") return "success";
  if (status === "FAILED" || status === "STOPPED") return "destructive";
  if (status === "READY_FOR_REVIEW" || status === "NEEDS_USER") return "default";
  return "secondary";
}

export function AgentImportCasePage() {
  const { caseId = "" } = useParams();
  const navigate = useTransitionNavigate();
  const queryClient = useQueryClient();
  const [feedback, setFeedback] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [previewIdentity, setPreviewIdentity] = useState<string | null>(null);

  const caseQuery = useQuery({
    queryKey: ["agent-import-case", caseId],
    queryFn: () => fetchAgentImportCase(caseId),
    enabled: Boolean(caseId),
    refetchInterval: (query) => {
      const item = query.state.data;
      return item && TERMINAL_STATUSES.has(item.status) ? false : 1_500;
    },
  });
  const detailPollInterval = caseQuery.data && TERMINAL_STATUSES.has(caseQuery.data.status) ? false : 1_500;
  const messagesQuery = useQuery({
    queryKey: ["agent-import-case", caseId, "messages"],
    queryFn: () => fetchAgentImportMessages(caseId),
    enabled: Boolean(caseId),
    refetchInterval: detailPollInterval,
  });
  const attemptsQuery = useQuery({
    queryKey: ["agent-import-case", caseId, "attempts"],
    queryFn: () => fetchAgentImportAttempts(caseId),
    enabled: Boolean(caseId),
    refetchInterval: detailPollInterval,
  });
  const artifactsQuery = useQuery({
    queryKey: ["agent-import-case", caseId, "artifacts"],
    queryFn: () => fetchAgentImportArtifacts(caseId),
    enabled: Boolean(caseId),
    refetchInterval: detailPollInterval,
  });
  const caseStatus = caseQuery.data?.status;
  const caseVersion = caseQuery.data?.version;
  useEffect(() => {
    if (!caseStatus || !TERMINAL_STATUSES.has(caseStatus)) return;
    for (const section of ["messages", "attempts", "artifacts"]) {
      void queryClient.invalidateQueries({ queryKey: ["agent-import-case", caseId, section], exact: true });
    }
  }, [caseId, caseStatus, caseVersion, queryClient]);
  usePageTransitionReady(!caseQuery.isLoading);

  const item = caseQuery.data;
  const refreshCase = async (next?: AgentImportCaseOut) => {
    if (next && next.case_id !== caseId) {
      queryClient.setQueryData(["agent-import-case", next.case_id], next);
      await queryClient.invalidateQueries({ queryKey: ["agent-import-cases"] });
      navigate(`/agent-import-cases/${next.case_id}`);
      return;
    }
    if (next) queryClient.setQueryData(["agent-import-case", caseId], next);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["agent-import-case", caseId] }),
      queryClient.invalidateQueries({ queryKey: ["agent-import-cases"] }),
    ]);
  };
  const runAction = async (name: string, action: () => Promise<AgentImportCaseOut>) => {
    setBusyAction(name);
    setActionError(null);
    try {
      const next = await action();
      setFeedback("");
      await refreshCase(next);
    } catch (error) {
      const parsed = parseApiError(error);
      setActionError(parsed.message ?? "The Agent action failed.");
    } finally {
      setBusyAction(null);
    }
  };

  if (caseQuery.isLoading) return <PageLoading />;
  if (!item) {
    return (
      <Card><CardContent className="p-6 text-sm text-destructive">Unable to load this Agent import case.</CardContent></Card>
    );
  }

  const canStop = !TERMINAL_STATUSES.has(item.status) && item.status !== "STOPPING";
  const engineeringError = ["FAILED", "NEEDS_USER"].includes(item.status) && (
    item.verification?.failure_class === "ENGINEERING_REVIEW"
    || item.verification?.failure_code === "AGENT_CANDIDATE_SCHEMA_INVALID"
  );
  const canAnswer = item.status === "NEEDS_USER" && !engineeringError;
  const canReview = item.status === "READY_FOR_REVIEW" && item.delivery_policy !== "auto_test";
  const candidateIdentity = candidatePreviewKey(item);
  const openPreview = () => setPreviewIdentity(candidateIdentity);
  const interactionControls = (canAnswer || canReview) && (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg"><MessageSquare className="h-5 w-5" />{canAnswer ? "Agent needs input" : "Preview before approval"}</CardTitle>
        <CardDescription>{canAnswer ? "Answer the latest question so the Agent can retry with a new context revision." : "Open the validated candidate to browse actual data. Confirmation is available only inside that preview."}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <label className="block text-xs text-muted-foreground" htmlFor="agent-case-feedback">{canAnswer ? "Your answer" : "Optional rework feedback"}</label>
        <textarea id="agent-case-feedback" rows={4} value={feedback}
          placeholder={canAnswer ? "Provide the missing format information…" : "Describe changes to request a new analysis revision…"}
          className="flex w-full rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onChange={event => setFeedback(event.target.value)} />
        <div className="flex flex-wrap justify-end gap-2">
          {canAnswer && <Button disabled={!feedback.trim() || busyAction !== null} onClick={() => void runAction("answer", () => answerAgentImportCase(caseId, feedback.trim(), item.version))}>{busyAction === "answer" && <Loader2 className="h-4 w-4 animate-spin" />}Send answer</Button>}
          {canReview && <>
            <Button variant="outline" disabled={!feedback.trim() || busyAction !== null} onClick={() => void runAction("rework", () => reworkAgentImportCase(caseId, feedback.trim(), item.version))}>{busyAction === "rework" ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}Request rework</Button>
            <Button disabled={!item.candidate_zp_sha256 || busyAction !== null} onClick={openPreview}><FileSearch className="h-4 w-4" />Preview candidate</Button>
          </>}
        </div>
      </CardContent>
    </Card>
  );

  const currentControls = <>
    {engineeringError && <Card data-testid="agent-engineering-error" className="border-destructive/40">
      <CardHeader><CardTitle>Agent plan requires engineering review</CardTitle></CardHeader>
      <CardContent className="space-y-2 text-sm">
        <p>This is an internal plan or contract error. No scientific confirmation or additional format answer is requested.</p>
        <p className="break-words text-muted-foreground">{String(item.verification?.summary ?? "Inspect the candidate validation diagnostics in Technical details.")}</p>
      </CardContent>
    </Card>}
    {item.status === "WAITING_AUTHORIZATION" && <section role="status" className="rounded border p-3" data-testid="agent-authorization-wait">
      <h3 className="font-semibold">Historical experiment paused</h3>
      <p>Your source is retained. This is not a data error and does not require another model API key.</p>
      <p>This older experiment retains its original restrictions and is not resumed automatically. New ordinary imports and maintenance use server task settings without a separate model grant.</p>
    </section>}
    {interactionControls}
  </>;

  return (
    <>
      <PageHeader
        title={item.source_profile}
        description="Unknown-format Agent import: controlled planning, .zp generation, deep validation, then explicit approval."
        crumbs={[
          { label: "Datasets", to: "/datasets" },
          { label: "Agent cases", to: "/agent-import-cases" },
          { label: item.case_id },
        ]}
        actions={
          <>
            <Badge variant={statusVariant(item.status)}>{item.status.replaceAll("_", " ")}</Badge>
            {item.progress && !TERMINAL_STATUSES.has(item.status) && item.status !== "READY_FOR_REVIEW" && <span className="text-xs text-muted-foreground" data-testid="agent-processing-progress">
              {item.progress.phase}: {item.progress.processed === null ? "processing" : `${item.progress.processed.toLocaleString()} records processed`}
              {item.progress.total !== null && ` / ${item.progress.total.toLocaleString()} total; ${item.progress.remaining?.toLocaleString()} remaining`}
            </span>}
            {item.status === "STOPPING" && <span className="text-xs text-muted-foreground">Cancellation requested; waiting for the current processing checkpoint.</span>}
            {canStop && (
              <Button variant="outline" size="sm" disabled={busyAction !== null} onClick={() => void runAction("stop", () => stopAgentImportCase(caseId))}>
                <OctagonX className="h-4 w-4" /> Stop
              </Button>
            )}
            {canReview && (
              <Button variant="outline" size="sm" disabled={busyAction !== null} onClick={() => void runAction("reverify", async () => {
                const response = await api.post<AgentImportCaseOut>(`/agent-import-cases/${caseId}/reverify`, {}, { headers: { "If-Match": String(item.version) } });
                return response.data;
              })}>
                <RefreshCw className="h-4 w-4" /> Recheck validation
              </Button>
            )}
            {["FAILED", "NEEDS_USER"].includes(item.status) && !item.ever_published && !item.dataset_id && (
              <Button variant="outline" size="sm" disabled={busyAction !== null} onClick={() => void runAction("retry", async () => {
                const response = await api.post<AgentImportCaseOut>(`/agent-import-cases/${caseId}/retry`, {}, { headers: { "If-Match": String(item.version) } });
                return response.data;
              })}>
                <RefreshCw className="h-4 w-4" /> Retry failed task
              </Button>
            )}
          </>
        }
      />

      {actionError && (
        <p className="mb-5 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive" role="alert">
          {actionError}
        </p>
      )}

      <AgentCaseWorkspace item={item} messages={messagesQuery.data} artifacts={artifactsQuery.data} onPreview={openPreview} controls={currentControls} needsInput={canAnswer}>
        {selected => <AgentCaseNodeContent selected={selected} item={item} messages={messagesQuery.data ?? []}
          artifacts={artifactsQuery.data} attempts={attemptsQuery.data} onError={setActionError} />}
      </AgentCaseWorkspace>
      {canReview && previewIdentity === candidateIdentity && <CandidatePreview key={candidateIdentity} item={item}
        busy={busyAction !== null} actionError={actionError} onClose={() => setPreviewIdentity(null)}
        onApprove={() => void runAction("approve", () => approveAgentImportCase(caseId, item.version))} />}
    </>
  );
}
