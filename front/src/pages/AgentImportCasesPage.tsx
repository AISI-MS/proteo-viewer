import { useQuery } from "@tanstack/react-query";
import { Bot, ChevronRight } from "lucide-react";

import { PageHeader } from "@/components/common/page-header";
import { PageLoading } from "@/components/common/page-loading";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { fetchAgentImportCases } from "@/features/agent-import/api";
import { ModelSettingsBar } from "@/features/agent-import/ModelSettingsBar";
import { TransitionLink, usePageTransitionReady } from "@/features/page-transition";

const TERMINAL_STATUSES = new Set(["SUCCESS", "FAILED", "STOPPED"]);

const STATUS_LABELS: Record<string, string> = {
  CREATED: "排队中",
  ANALYZING: "分析中",
  STRATEGY_READY: "规划中",
  BUILDING: "校验方案",
  VERIFYING: "转换校验",
  READY_FOR_REVIEW: "待确认",
  NEEDS_USER: "需补充",
  SUCCESS: "已完成",
  FAILED: "失败",
  STOPPING: "停止中",
  STOPPED: "已停止",
};

const CATEGORY_LABELS: Record<string, string> = {
  BOTTOM_UP: "Bottom-Up",
  TOP_DOWN: "Top-Down",
  DIA: "DIA",
  TMT: "TMT",
};
const formatCategory = (raw: string): string => CATEGORY_LABELS[raw.toUpperCase()] ?? raw;

function statusVariant(status: string): "default" | "outline" | "secondary" | "success" | "destructive" {
  if (status === "SUCCESS") return "success";
  if (status === "FAILED" || status === "STOPPED") return "destructive";
  if (status === "READY_FOR_REVIEW" || status === "NEEDS_USER") return "default";
  return "secondary";
}

export function AgentImportCasesPage() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["agent-import-cases"],
    queryFn: fetchAgentImportCases,
    refetchInterval: (query) => {
      const cases = query.state.data;
      return cases?.some((item) => !TERMINAL_STATUSES.has(item.status)) ? 2_000 : false;
    },
  });
  usePageTransitionReady(!isLoading);

  return (
    <>
      <PageHeader
        title="Agent Cases"
        description="未知格式自动适配与可视化导入任务"
        crumbs={[{ label: "Datasets", to: "/datasets" }, { label: "Agent Cases" }]}
      />

      <ModelSettingsBar />

      {isLoading && <PageLoading />}
      {error && !data && (
        <Card><CardContent className="p-6 text-sm text-destructive">无法加载任务列表。</CardContent></Card>
      )}
      {data?.length === 0 && (
        <Card><CardContent className="p-10 text-center text-sm text-muted-foreground">暂无自动适配任务</CardContent></Card>
      )}
      {data && data.length > 0 && (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {data.map((item) => (
            <TransitionLink key={item.case_id} to={`/agent-import-cases/${item.case_id}`} className="group">
              <Card className="h-full border-border/60 transition-colors hover:border-primary/40">
                <CardHeader className="pb-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Bot className="h-4 w-4 text-primary" />
                      <Badge variant={statusVariant(item.status)}>
                        {STATUS_LABELS[item.status] ?? item.status}
                      </Badge>
                    </div>
                    <ChevronRight className="h-4 w-4 text-muted-foreground transition-transform group-hover:translate-x-0.5" />
                  </div>
                  <CardTitle className="pt-2 text-base">{item.source_profile}</CardTitle>
                  <CardDescription className="text-xs">{formatCategory(item.analysis_category)}</CardDescription>
                </CardHeader>
                <CardContent className="flex items-center justify-between text-xs text-muted-foreground">
                  <span className="font-mono">{item.case_id.slice(0, 8)}</span>
                  <span>{new Date(item.updated_at).toLocaleTimeString("zh-CN", { hour12: false })}</span>
                </CardContent>
              </Card>
            </TransitionLink>
          ))}
        </div>
      )}
    </>
  );
}
