import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  ExternalLink,
  Loader2,
  OctagonX,
  RefreshCw,
  Send,
} from "lucide-react";
import { useParams } from "react-router-dom";

import type { AgentImportCaseOut, AgentImportMessageOut } from "@/api/types";
import { api } from "@/api/client";
import { PageHeader } from "@/components/common/page-header";
import { PageLoading } from "@/components/common/page-loading";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  answerAgentImportCase,
  approveAgentImportCase,
  fetchAgentImportArtifacts,
  fetchAgentImportCase,
  fetchAgentImportMessages,
  reworkAgentImportCase,
  stopAgentImportCase,
} from "@/features/agent-import/api";
import { EmbeddedBuPreview } from "@/features/agent-import/EmbeddedBuPreview";
import { SaveImportRecipe } from "@/features/agent-import/ImportRecipe";
import { CapabilityReportPanel } from "@/features/dataset-capabilities/CapabilityReportPanel";
import { TransitionLink, usePageTransitionReady, useTransitionNavigate } from "@/features/page-transition";
import { parseApiError } from "@/lib/apiError";
import { cn } from "@/lib/utils";

const TERMINAL_STATUSES = new Set(["SUCCESS", "FAILED", "STOPPED"]);
const STEPS = ["检测格式", "生成适配器", "预览验证", "已发布"] as const;

const stepIndexFor = (status: string): number => {
  if (status === "CREATED" || status === "ANALYZING") return 0;
  if (status === "STRATEGY_READY" || status === "BUILDING" || status === "ENGINEERING" || status === "VERIFYING") return 1;
  if (status === "READY_FOR_REVIEW" || status === "NEEDS_USER") return 2;
  if (status === "SUCCESS") return 3;
  return 1;
};

const activeHintFor = (status: string, phase?: string | null): string => {
  if (status === "CREATED") return "任务已入队，正在启动零 LLM 物理结构扫描…";
  if (status === "ANALYZING") return "正在扫描目录文件、表头、mzML 与 FASTA 元数据…";
  if (status === "STRATEGY_READY") return "正在单轮生成声明式格式适配器…";
  if (status === "BUILDING") return "正在执行确定性契约校验…";
  if (status === "VERIFYING") return "正在生成 .zp 数据包并构建私有可视化预览…";
  if (status === "STOPPING") return "正在安全停止任务…";
  return phase ? `处理中（${phase}）…` : "正在自动处理…";
};

const extractQuestions = (messages: AgentImportMessageOut[]): string[] => {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const raw = messages[i].structured_payload?.questions;
    if (Array.isArray(raw) && raw.length > 0) {
      return raw.map((q) => String(q)).filter((q) => q.trim().length > 0);
    }
  }
  return [];
};

const CATEGORY_LABELS: Record<string, string> = {
  BOTTOM_UP: "Bottom-Up",
  TOP_DOWN: "Top-Down",
  DIA: "DIA",
  TMT: "TMT",
};
const formatCategory = (raw: string): string => CATEGORY_LABELS[raw.toUpperCase()] ?? raw;

function StepStrip({ status }: { status: string }) {
  const current = stepIndexFor(status);
  const failed = status === "FAILED" || status === "STOPPED";
  const done = status === "SUCCESS";

  return (
    <ol className="mb-5 grid grid-cols-4" data-testid="agent-step-rail">
      {STEPS.map((label, idx) => {
        const isDone = done || idx < current;
        const isCurrent = !done && idx === current;
        return (
          <li key={label} className="flex flex-col items-center gap-1.5 text-center">
            <div className="flex w-full items-center">
              <div className={cn("h-px flex-1", idx === 0 ? "opacity-0" : idx <= current || done ? "bg-foreground" : "bg-border")} />
              <span
                className={cn(
                  "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-medium",
                  isDone && "border-foreground bg-foreground text-background",
                  isCurrent && !failed && "border-foreground bg-background text-foreground",
                  isCurrent && failed && "border-destructive bg-destructive/10 text-destructive",
                  !isDone && !isCurrent && "border-border bg-card text-muted-foreground",
                )}
              >
                {isDone ? <Check className="h-3.5 w-3.5" /> : idx + 1}
              </span>
              <div className={cn("h-px flex-1", idx === STEPS.length - 1 ? "opacity-0" : idx < current || done ? "bg-foreground" : "bg-border")} />
            </div>
            <span className={cn("px-1 text-xs", isCurrent || isDone ? "font-medium text-foreground" : "text-muted-foreground")}>
              {label}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function useElapsedSeconds(createdAt: string | undefined, active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(id);
  }, [active]);
  if (!createdAt) return 0;
  const start = Date.parse(createdAt);
  if (Number.isNaN(start)) return 0;
  return Math.max(0, Math.floor((now - start) / 1000));
}

const formatDuration = (sec: number): string => {
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}m ${s}s`;
};

export function AgentImportCasePage() {
  const { caseId = "" } = useParams();
  const navigate = useTransitionNavigate();
  const queryClient = useQueryClient();
  const [feedback, setFeedback] = useState("");
  const [showRework, setShowRework] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const caseQuery = useQuery({
    queryKey: ["agent-import-case", caseId],
    queryFn: () => fetchAgentImportCase(caseId),
    enabled: Boolean(caseId),
    refetchInterval: (q) => (q.state.data && TERMINAL_STATUSES.has(q.state.data.status) ? false : 1_500),
  });
  const pollInterval = caseQuery.data && TERMINAL_STATUSES.has(caseQuery.data.status) ? false : 2_000;
  const messagesQuery = useQuery({
    queryKey: ["agent-import-case", caseId, "messages"],
    queryFn: () => fetchAgentImportMessages(caseId),
    enabled: Boolean(caseId),
    refetchInterval: pollInterval,
  });
  const artifactsQuery = useQuery({
    queryKey: ["agent-import-case", caseId, "artifacts"],
    queryFn: () => fetchAgentImportArtifacts(caseId),
    enabled: Boolean(caseId),
    refetchInterval: pollInterval,
  });

  const item = caseQuery.data;
  const isRunning = Boolean(
    item && !TERMINAL_STATUSES.has(item.status) && item.status !== "READY_FOR_REVIEW" && item.status !== "NEEDS_USER",
  );
  const elapsedSec = useElapsedSeconds(item?.created_at, isRunning);
  usePageTransitionReady(!caseQuery.isLoading);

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
      queryClient.invalidateQueries({ queryKey: ["datasets"] }),
    ]);
  };

  const runAction = async (name: string, action: () => Promise<AgentImportCaseOut>) => {
    setBusyAction(name);
    setActionError(null);
    try {
      const next = await action();
      setFeedback("");
      setShowRework(false);
      await refreshCase(next);
    } catch (error) {
      setActionError(parseApiError(error).message ?? "操作失败");
    } finally {
      setBusyAction(null);
    }
  };

  if (caseQuery.isLoading) return <PageLoading />;
  if (!item) {
    return <Card><CardContent className="p-6 text-sm text-destructive">未找到该适配任务。</CardContent></Card>;
  }

  const messages = messagesQuery.data ?? [];
  const questions = extractQuestions(messages);
  const canStop = isRunning && item.status !== "STOPPING";
  const canReview = item.status === "READY_FOR_REVIEW" && item.delivery_policy !== "auto_test";
  const canRetry = ["FAILED", "NEEDS_USER", "STOPPED"].includes(item.status) && !item.ever_published && !item.dataset_id;
  const capabilityReport = item.verification?.dataset_capability_report;

  const activePreviewSlug = canReview ? item.preview_dataset_slug ?? null : null;
  const publishedSlug = item.status === "SUCCESS" ? item.dataset_slug : null;

  return (
    <div className="mx-auto max-w-6xl space-y-5">
      <PageHeader
        title={item.source_profile}
        crumbs={[{ label: "Agent Cases", to: "/agent-import-cases" }, { label: item.case_id.slice(0, 8) }]}
        actions={
          <div className="flex items-center gap-2">
            <Badge variant="outline">{formatCategory(item.analysis_category)}</Badge>
            {canStop && (
              <Button variant="outline" size="sm" disabled={busyAction !== null} onClick={() => void runAction("stop", () => stopAgentImportCase(caseId))}>
                <OctagonX className="h-3.5 w-3.5" /> 停止
              </Button>
            )}
            {canRetry && (
              <Button variant="outline" size="sm" disabled={busyAction !== null} onClick={() => void runAction("retry", async () => {
                const res = await api.post<AgentImportCaseOut>(`/agent-import-cases/${caseId}/retry`, {}, { headers: { "If-Match": String(item.version) } });
                return res.data;
              })}>
                <RefreshCw className="h-3.5 w-3.5" /> 重试
              </Button>
            )}
          </div>
        }
      />

      <StepStrip status={item.status} />

      {actionError && (
        <div className="flex items-center gap-2 rounded-lg border border-destructive/40 bg-destructive/5 px-3.5 py-2.5 text-sm text-destructive" role="alert">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{actionError}</span>
        </div>
      )}

      {/* Running status bar */}
      {isRunning && (
        <Card className="border-border" data-testid="agent-case-focus-card">
          <CardContent className="flex items-center justify-between gap-4 p-5">
            <div className="flex items-center gap-3">
              <Loader2 className="h-5 w-5 animate-spin text-foreground" />
              <div>
                <div className="text-sm font-medium text-foreground">{activeHintFor(item.status, item.progress?.phase)}</div>
                <div className="text-xs text-muted-foreground">全程自动执行，完成后将直接呈现交互式可视化预览</div>
              </div>
            </div>
            <span className="font-mono text-xs tabular-nums text-muted-foreground">{formatDuration(elapsedSec)}</span>
          </CardContent>
        </Card>
      )}

      {/* Draft Preview Ribbon + Direct Publish */}
      {canReview && (
        <div
          className="rounded-xl border border-border bg-card p-4"
          data-testid="agent-draft-ribbon"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <span className="inline-flex h-2 w-2 rounded-full bg-amber-500" />
              <div>
                <div className="text-sm font-medium text-foreground">
                  预览草稿 · 尚未公开到数据集目录
                </div>
                <div className="text-xs text-muted-foreground">
                  下方为真实原生渲染预览；确认无误后点击发布，并自动记住该工具格式以便后续零 LLM 复用
                </div>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={busyAction !== null}
                onClick={() => setShowRework((v) => !v)}
              >
                让 Agent 修正
              </Button>
              <Button
                data-testid="agent-approve-publish-btn"
                disabled={!item.candidate_zp_sha256 || busyAction !== null}
                onClick={() => void runAction("approve", () => approveAgentImportCase(caseId, item.version))}
              >
                {busyAction === "approve" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
                确认发布并记住格式
              </Button>
            </div>
          </div>

          {showRework && (
            <div className="mt-3 space-y-2 border-t border-border pt-3">
              <textarea
                rows={2}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="说明需要调整的字段、单位或映射规则…"
                className="flex w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
              />
              <Button
                size="sm"
                variant="outline"
                disabled={!feedback.trim() || busyAction !== null}
                onClick={() => void runAction("rework", () => reworkAgentImportCase(caseId, feedback.trim(), item.version))}
              >
                提交修正要求
              </Button>
            </div>
          )}
        </div>
      )}

      {/* Needs user clarification */}
      {item.status === "NEEDS_USER" && (
        <Card className="border-border" data-testid="agent-case-focus-card">
          <CardContent className="space-y-3 p-5">
            <div className="text-sm font-medium text-foreground">需要确认以下信息以继续自动适配</div>
            {questions.length > 0 && (
              <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                {questions.map((q, idx) => <li key={idx}>{q}</li>)}
              </ul>
            )}
            <textarea
              rows={2}
              value={feedback}
              onChange={(e) => setFeedback(e.target.value)}
              placeholder="输入确认回复（例如 confirm acquisition_mode=dda 或 confirm unit:rt=minute）…"
              className="flex w-full rounded-lg border border-input bg-background px-3 py-2 text-sm"
            />
            <Button disabled={!feedback.trim() || busyAction !== null} onClick={() => void runAction("answer", () => answerAgentImportCase(caseId, feedback.trim(), item.version))}>
              {busyAction === "answer" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
              发送并继续
            </Button>
          </CardContent>
        </Card>
      )}

      {/* Published Ribbon */}
      {item.status === "SUCCESS" && (
        <div
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-4"
          data-testid="agent-published-ribbon"
        >
          <div className="flex items-center gap-2.5 text-sm font-medium text-foreground">
            <CheckCircle2 className="h-5 w-5 text-emerald-600 dark:text-emerald-400" />
            <span>已发布至 Datasets，并已注册为可复用格式（后续同类输出零 LLM 自动适配）</span>
          </div>
          {publishedSlug && (
            <Button asChild size="sm" data-testid="agent-open-dataset-btn">
              <TransitionLink to={`/datasets/${publishedSlug}`}>
                <ExternalLink className="h-4 w-4" /> 打开完整数据集
              </TransitionLink>
            </Button>
          )}
        </div>
      )}

      {/* Failed / Stopped */}
      {(item.status === "FAILED" || item.status === "STOPPED") && (
        <Card className="border-destructive/40" data-testid="agent-case-focus-card">
          <CardContent className="flex items-start gap-2.5 p-5 text-sm text-destructive">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="space-y-1">
              <div className="font-medium">{item.status === "STOPPED" ? "任务已停止" : "自动适配未完成"}</div>
              <p className="break-words text-xs text-muted-foreground">
                {String(item.verification?.summary ?? "可点击右上角「重试」或展开下方详情排查原因。")}
              </p>
            </div>
          </CardContent>
        </Card>
      )}

      {/* REAL Native Interactive Proteo-Viewer Preview (Overview + ECharts + Proteins + Peptides + Matches + b/y Spectra) */}
      {(activePreviewSlug || publishedSlug) && (
        <EmbeddedBuPreview
          slug={(activePreviewSlug ?? publishedSlug)!}
          datasetId={activePreviewSlug ? item.preview_dataset_id : item.dataset_id}
          caseId={item.case_id}
          caseVersion={item.version}
          isPreview={Boolean(activePreviewSlug)}
          fallbackCapabilityReport={capabilityReport}
        />
      )}

      {/* Single Collapsible Technical Details Drawer */}
      <details className="rounded-xl border border-border bg-card px-4 py-3 text-xs" data-testid="agent-case-details">
        <summary className="flex cursor-pointer list-none items-center justify-between font-medium text-muted-foreground">
          <span>查看映射能力报告与执行日志</span>
          <ChevronDown className="h-4 w-4" />
        </summary>
        <div className="mt-4 space-y-4 border-t border-border pt-4">
          {capabilityReport && <CapabilityReportPanel report={capabilityReport} />}
          {item.ever_published && <SaveImportRecipe caseId={item.case_id} defaultName={item.source_profile} />}
          <div className="space-y-1.5">
            <div className="font-medium text-foreground">执行记录 ({messages.length})</div>
            {messages.map((m) => (
              <div key={m.message_id} className="rounded border border-border/60 bg-muted/20 px-2.5 py-1.5 text-muted-foreground">
                <span className="mr-2 font-mono text-[10px]">{new Date(m.created_at).toLocaleTimeString()}</span>
                <span>{m.content}</span>
              </div>
            ))}
          </div>
          {artifactsQuery.data && artifactsQuery.data.length > 0 && (
            <div className="text-muted-foreground">
              已记录产物：{artifactsQuery.data.length} 项{item.candidate_zp_sha256 ? ` · SHA-256 ${item.candidate_zp_sha256.slice(0, 12)}` : ""}
            </div>
          )}
        </div>
      </details>
    </div>
  );
}
