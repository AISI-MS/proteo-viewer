import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Bot, Check, ChevronDown, CircleAlert, FileSearch, GitBranch, UserRound } from "lucide-react";

import type { AgentImportArtifactOut, AgentImportCaseOut, AgentImportMessageOut } from "@/api/types";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { buildAgentWorkflow, type AgentWorkflowNode } from "./workflow";
import "./workflow.css";

interface Props {
  item: AgentImportCaseOut;
  messages?: AgentImportMessageOut[];
  artifacts?: AgentImportArtifactOut[];
  onPreview: () => void;
  controls: ReactNode;
  needsInput: boolean;
  children: (selected: AgentWorkflowNode) => ReactNode;
}

function actorName(actor: string): string {
  if (actor === "AGENT_1") return "Agent 1";
  if (actor === "AGENT_2") return "Agent 2";
  if (actor === "USER") return "You";
  return "System";
}

export function AgentCaseWorkspace({ item, messages, artifacts, onPreview, controls, needsInput, children }: Props) {
  const nodes = useMemo(() => buildAgentWorkflow(item, messages ?? [], artifacts ?? []), [item, messages, artifacts]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [follow, setFollow] = useState(true);
  const [connections, setConnections] = useState<Array<{ id: string; path: string }>>([]);
  const [arrivingIds, setArrivingIds] = useState<Set<string>>(new Set());
  const previousIds = useRef<Set<string> | null>(null);
  const graph = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  const selected = nodes.find(node => node.id === selectedId) ?? nodes.at(-1);
  const inspected: AgentWorkflowNode = selected ?? {
    id: `case-status:${item.case_id}:${item.context_revision}:${item.status}`, title: "Current case status", actor: "SYSTEM",
    content: item.status.replaceAll("_", " "), revision: item.context_revision, createdAt: item.updated_at,
    kind: item.status, payload: item.verification, branch: false,
  };
  const last = nodes.at(-1);
  const active = !["SUCCESS", "FAILED", "STOPPED", "READY_FOR_REVIEW", "NEEDS_USER"].includes(item.status);

  useEffect(() => {
    if (follow && last) setSelectedId(last.id);
  }, [follow, last]);

  useEffect(() => {
    if (messages === undefined) return;
    if (previousIds.current !== null) {
      const added = nodes.filter(node => !previousIds.current!.has(node.id)).map(node => node.id);
      if (added.length) setArrivingIds(current => new Set([...current, ...added]));
    }
    previousIds.current = new Set(nodes.map(node => node.id));
  }, [nodes, messages]);

  useLayoutEffect(() => {
    const canvas = graph.current;
    if (!canvas) return;
    const draw = () => {
      const origin = canvas.getBoundingClientRect();
      const next: Array<{ id: string; path: string }> = [];
      for (let index = 1; index < nodes.length; index++) {
        const parent = canvas.querySelector<HTMLElement>(`[data-node-index="${index - 1}"]`);
        const child = canvas.querySelector<HTMLElement>(`[data-node-index="${index}"]`);
        if (!parent || !child) continue;
        const parentBox = parent.getBoundingClientRect();
        const childBox = child.getBoundingClientRect();
        const startX = parentBox.left - origin.left + parentBox.width / 2;
        const startY = parent.offsetTop + parent.offsetHeight;
        const endX = childBox.left - origin.left + childBox.width / 2;
        const endY = child.offsetTop;
        const middle = (startY + endY) / 2;
        next.push({id: nodes[index].id, path: `M ${startX} ${startY} C ${startX} ${middle}, ${endX} ${middle}, ${endX} ${endY}`});
      }
      setConnections(next);
    };
    draw();
    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [nodes]);

  useEffect(() => {
    if (!follow) return;
    const pane = scroller.current;
    const target = graph.current?.querySelector<HTMLElement>(`[data-node-index="${nodes.length - 1}"]`);
    const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
    const scroll = () => pane?.scrollTo({top: pane.scrollHeight, behavior});
    scroll();
    const observer = pane && target ? new IntersectionObserver(entries => {
      if (entries[0].intersectionRatio < 0.8) scroll();
    }, {root: pane, threshold: 0.8}) : null;
    if (target) observer?.observe(target);
    if (["NEEDS_USER", "READY_FOR_REVIEW"].includes(item.status) && controlsRef.current && sidebar.current) {
      sidebar.current.scrollTo({top: controlsRef.current.offsetTop - sidebar.current.offsetTop, behavior});
    }
    return () => observer?.disconnect();
  }, [last?.id, follow, item.status, nodes.length]);

  return <div className="agent-case-workspace">
    <Card className="agent-workflow-panel">
      <div className="agent-workflow-toolbar">
        <div className="flex items-center gap-2"><GitBranch className="h-4 w-4 text-primary" /><h2 className="text-sm font-semibold">Growing workflow</h2><span className="font-mono text-[10px] text-muted-foreground">{nodes.length} EVENTS</span></div>
        <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground"><input type="checkbox" checked={follow} onChange={event => setFollow(event.target.checked)} className="accent-primary" />Follow latest</label>
      </div>
      <div className="agent-workflow-subtitle"><span>New nodes appear only when actual events are recorded.</span><span className="font-mono">r{item.context_revision}</span></div>
      <div className="agent-workflow-scroller" ref={scroller}>
        <div className="agent-workflow-graph" ref={graph} aria-label="Recorded Agent workflow">
          <svg className="agent-workflow-connections" aria-hidden="true">{connections.map(connection => <path key={connection.id} d={connection.path} />)}</svg>
          {nodes.map((node, index) => <button key={node.id} type="button" data-node-index={index} data-testid={node.preview ? "agent-candidate-preview-node" : "agent-workflow-node"}
            aria-pressed={selected?.id === node.id} onClick={() => { setSelectedId(node.id); setFollow(false); if (node.preview) onPreview(); }}
            onAnimationEnd={() => setArrivingIds(current => {const next = new Set(current); next.delete(node.id); return next;})}
            className={cn("agent-workflow-node", node.actor === "AGENT_2" && "agent-workflow-agent2", node.actor === "USER" && "agent-workflow-user", node.branch && "agent-workflow-branch", selected?.id === node.id && "agent-workflow-selected", node.preview && "agent-workflow-preview", node.failed && "agent-workflow-failed", arrivingIds.has(node.id) && "agent-workflow-new")}>
            <span className="mb-2 flex items-center gap-2"><span className="agent-workflow-actor">{actorName(node.actor)}</span><span className="text-[10px] text-muted-foreground">r{node.revision}</span>{node.failed ? <CircleAlert className="ml-auto h-3.5 w-3.5 text-destructive" /> : node.preview ? <FileSearch className="ml-auto h-3.5 w-3.5 text-primary" /> : index < nodes.length - 1 ? <Check className="ml-auto h-3 w-3 text-success" /> : <span className="ml-auto text-xs text-muted-foreground">●</span>}</span>
            <span className="block text-sm font-medium">{node.title}</span><span className="mt-1 block whitespace-pre-wrap break-words text-xs leading-relaxed text-muted-foreground">{node.content}</span>
            <span className="mt-3 flex items-center justify-between border-t border-border/60 pt-2 text-[10px] text-muted-foreground"><span className="truncate font-mono">{node.kind}</span><span>{node.preview ? "Click to preview" : `Event ${index + 1}`}</span></span>
          </button>)}
          {messages === undefined && <p className="py-8 text-center text-sm text-muted-foreground">Loading recorded activity…</p>}
          {messages !== undefined && nodes.length === 0 && <p className="py-8 text-center text-sm text-muted-foreground">No activity recorded yet.</p>}
          <div className="agent-workflow-tail"><ChevronDown className={cn("h-4 w-4", active && "motion-safe:animate-pulse")} /><span>{item.status === "READY_FOR_REVIEW" ? "Open the candidate node to preview, then confirm import." : item.status === "NEEDS_USER" ? needsInput ? "Waiting for your answer. Existing history is retained." : "Engineering review is required. No scientific answer is requested." : active ? (item.progress?.phase ?? "Waiting for the next recorded event…") : "Recorded workflow history"}</span></div>
        </div>
      </div>
      <div className="agent-workflow-footer"><span>Agent 1 · Research & review</span><span>Agent 2 · Implementation</span><span>You · Input & approval</span></div>
    </Card>
    <aside className="agent-workflow-sidebar" ref={sidebar} aria-label="Case details and actions">
      <Card><CardHeader className="pb-3"><CardTitle className="text-sm">Case overview</CardTitle></CardHeader><CardContent className="grid grid-cols-2 gap-3 text-xs">
        <div><span className="block text-muted-foreground">Analysis</span><span>{item.analysis_category}</span></div><div><span className="block text-muted-foreground">Context</span><span>Revision {item.context_revision}</span></div>
        <div><span className="block text-muted-foreground">Mode</span><span>{item.interaction_mode}</span></div><div><span className="block text-muted-foreground">Delivery</span><span>{item.delivery_policy === "auto_test" ? "Automatic test only" : "Preview, then approve"}</span></div>
      </CardContent></Card>
      <Card data-testid="agent-workflow-node-detail"><CardHeader className="pb-3"><CardTitle className="flex items-center gap-2 text-sm">{inspected.actor === "USER" ? <UserRound className="h-4 w-4 text-primary" /> : <Bot className="h-4 w-4 text-primary" />}{selected ? "Node details" : "Case status"}<span className="ml-auto text-xs font-normal text-muted-foreground">r{inspected.revision}</span></CardTitle></CardHeader><CardContent className="space-y-3 text-sm"><div className="text-xs text-muted-foreground">{actorName(inspected.actor)} · {inspected.kind}</div><h3 className="font-medium">{inspected.title}</h3><p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">{inspected.content}</p><div key={inspected.id}>{children(inspected)}</div></CardContent></Card>
      <div ref={controlsRef}>{controls}</div>
    </aside>
  </div>;
}
