import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, KeyRound, Loader2, PlugZap, Settings2, XCircle } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { parseApiError } from "@/lib/apiError";
import {
  fetchAgentModelSettings,
  saveAgentModelSettings,
  testAgentModelSettings,
} from "./api";

const hostLabel = (url: string): string => {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
};

export function ModelSettingsBar() {
  const queryClient = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["agent-import-model-settings"],
    queryFn: fetchAgentModelSettings,
  });

  const [expanded, setExpanded] = useState(false);
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (!data) return;
    setBaseUrl(data.base_url || "");
    setModel(data.model || "");
    if (!data.configured && data.editable) {
      setExpanded(true);
    }
  }, [data]);

  if (isLoading || !data) return null;

  const handleSave = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setFeedback(null);
    try {
      const updated = await saveAgentModelSettings({
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || undefined,
      });
      setApiKey("");
      queryClient.setQueryData(["agent-import-model-settings"], updated);
      setFeedback({ ok: true, text: "已保存" });
      setExpanded(false);
    } catch (err) {
      const parsed = parseApiError(err);
      setFeedback({ ok: false, text: parsed.message ?? "保存失败" });
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    setTesting(true);
    setFeedback(null);
    try {
      const res = await testAgentModelSettings({
        base_url: baseUrl.trim() || undefined,
        model: model.trim() || undefined,
        api_key: apiKey.trim() || undefined,
      });
      setFeedback(
        res.ok
          ? { ok: true, text: `连接正常 (${res.latency_ms} ms)` }
          : { ok: false, text: res.error ?? "连接失败" },
      );
    } catch (err) {
      const parsed = parseApiError(err);
      setFeedback({ ok: false, text: parsed.message ?? "连接测试失败" });
    } finally {
      setTesting(false);
    }
  };

  return (
    <Card className="mb-5 border-border/70" data-testid="agent-model-settings-bar">
      <CardContent className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2.5 text-sm">
            <KeyRound className="h-4 w-4 shrink-0 text-primary" />
            <span className="font-medium">Model API</span>
            {data.configured ? (
              <>
                <Badge variant="success">已就绪</Badge>
                <span className="truncate font-mono text-xs text-muted-foreground">
                  {data.model} · {hostLabel(data.base_url)}
                  {data.api_key_masked ? ` · ${data.api_key_masked}` : ""}
                </span>
              </>
            ) : (
              <Badge variant="outline">未配置</Badge>
            )}
          </div>

          <div className="flex items-center gap-2">
            {feedback && (
              <span
                className={
                  feedback.ok
                    ? "flex items-center gap-1 text-xs text-success"
                    : "flex items-center gap-1 text-xs text-destructive"
                }
                data-testid="agent-model-settings-feedback"
              >
                {feedback.ok ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
                {feedback.text}
              </span>
            )}
            {data.configured && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={testing || saving}
                onClick={() => void handleTest()}
              >
                {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <PlugZap className="h-3.5 w-3.5" />}
                测试
              </Button>
            )}
            {data.editable && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="agent-model-settings-toggle"
                onClick={() => setExpanded((prev) => !prev)}
              >
                <Settings2 className="h-3.5 w-3.5" />
                {expanded ? "收起" : "配置"}
              </Button>
            )}
          </div>
        </div>

        {expanded && data.editable && (
          <form onSubmit={(e) => void handleSave(e)} className="mt-4 grid gap-3 border-t border-border/60 pt-4 md:grid-cols-3">
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground" htmlFor="pv-model-base-url">Base URL</label>
              <Input
                id="pv-model-base-url"
                data-testid="agent-model-base-url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://open.bohrium.com/openapi/model-gateway/v1"
                required
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground" htmlFor="pv-model-id">Model ID</label>
              <Input
                id="pv-model-id"
                data-testid="agent-model-id"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="deepseek-v4.1-flash-1214"
                required
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground" htmlFor="pv-model-key">API Key</label>
              <Input
                id="pv-model-key"
                type="password"
                data-testid="agent-model-api-key"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder={data.api_key_masked ? `已保存 (${data.api_key_masked})，留空不变` : "sk-... / cpk_..."}
              />
            </div>
            <div className="flex justify-end gap-2 md:col-span-3">
              <Button type="button" variant="outline" size="sm" disabled={testing || saving} onClick={() => void handleTest()}>
                {testing && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                测试连接
              </Button>
              <Button type="submit" size="sm" data-testid="agent-model-save" disabled={saving || testing}>
                {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                保存配置
              </Button>
            </div>
          </form>
        )}
      </CardContent>
    </Card>
  );
}
