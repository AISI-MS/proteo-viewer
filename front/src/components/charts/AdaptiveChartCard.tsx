/** Tree-shaken Apache ECharts card tuned to MSRyzen's monochrome scientific aesthetic. */

import { useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts/core";
import { BarChart } from "echarts/charts";
import { GridComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { EChartsCoreOption } from "echarts/core";

import type { BuSummaryChartItem } from "@/features/bu/types";
import { cn } from "@/lib/utils";

echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer]);

function useIsDarkTheme(): boolean {
  const [dark, setDark] = useState(
    () => typeof document !== "undefined" && document.documentElement.classList.contains("dark"),
  );
  useEffect(() => {
    const el = document.documentElement;
    const obs = new MutationObserver(() => setDark(el.classList.contains("dark")));
    obs.observe(el, { attributes: true, attributeFilter: ["class"] });
    return () => obs.disconnect();
  }, []);
  return dark;
}

function fmtNum(v: number): string {
  if (!Number.isFinite(v)) return "-";
  if (Math.abs(v) >= 10_000 || (Math.abs(v) > 0 && Math.abs(v) < 0.001)) return v.toExponential(2);
  return Number(v.toFixed(3)).toString();
}

function buildChartOption(chart: BuSummaryChartItem, dark: boolean): EChartsCoreOption {
  const fg = dark ? "#ececec" : "#0d0d0d";
  const muted = dark ? "#a3a3a3" : "#5d5d5d";
  const gridLine = dark ? "#303030" : "#ececec";
  const axisLine = dark ? "#404040" : "#d4d4d4";
  const tooltipBg = dark ? "#1f1f1f" : "#ffffff";
  const tooltipBorder = dark ? "#383838" : "#e5e5e5";
  const inkSeries = dark ? "#d4d4d8" : "#18181b";
  const tealAccent = dark ? "#2dd4bf" : "#0f766e";

  const baseTooltip = {
    backgroundColor: tooltipBg,
    borderColor: tooltipBorder,
    borderWidth: 1,
    textStyle: { color: fg, fontSize: 12 },
    confine: true,
  };

  if (chart.kind === "histogram") {
    const bins = chart.bins ?? [];
    const labels = bins.map((b) => fmtNum((b.start + b.end) / 2));
    return {
      animationDuration: 200,
      tooltip: {
        ...baseTooltip,
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params: unknown) => {
          const first = Array.isArray(params) ? params[0] : params;
          const idx = (first as { dataIndex?: number })?.dataIndex ?? 0;
          const b = bins[idx];
          if (!b) return "";
          return `<div style="font-variant-numeric:tabular-nums"><b>${fmtNum(b.start)} – ${fmtNum(b.end)}</b><br/>${chart.y_label ?? "Count"}: <b>${b.count.toLocaleString()}</b></div>`;
        },
      },
      grid: { left: 48, right: 16, top: 20, bottom: 38, containLabel: true },
      xAxis: {
        type: "category",
        data: labels,
        name: chart.x_label ?? "",
        nameLocation: "middle",
        nameGap: 24,
        nameTextStyle: { color: muted, fontSize: 11 },
        axisLine: { lineStyle: { color: axisLine } },
        axisLabel: { color: muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: gridLine } },
        axisLabel: { color: muted, fontSize: 10 },
      },
      series: [
        {
          type: "bar",
          data: bins.map((b) => b.count),
          barCategoryGap: "8%",
          itemStyle: { color: inkSeries, borderRadius: [2, 2, 0, 0] },
          emphasis: { itemStyle: { color: tealAccent } },
        },
      ],
    };
  }

  const items = chart.items ?? [];
  return {
    animationDuration: 200,
    tooltip: {
      ...baseTooltip,
      trigger: "axis",
      axisPointer: { type: "shadow" },
      formatter: (params: unknown) => {
        const first = Array.isArray(params) ? params[0] : params;
        const idx = (first as { dataIndex?: number })?.dataIndex ?? 0;
        const item = items[idx];
        if (!item) return "";
        return `<div style="font-variant-numeric:tabular-nums"><b>${item.label}</b><br/>${chart.y_label ?? "Count"}: <b>${item.count.toLocaleString()}</b></div>`;
      },
    },
    grid: { left: 48, right: 16, top: 20, bottom: items.length > 6 ? 48 : 34, containLabel: true },
    xAxis: {
      type: "category",
      data: items.map((i) => i.label),
      axisLine: { lineStyle: { color: axisLine } },
      axisLabel: {
        color: muted,
        fontSize: 10,
        rotate: items.length > 6 ? 28 : 0,
        formatter: (v: string) => (v.length > 14 ? `${v.slice(0, 12)}…` : v),
      },
    },
    yAxis: {
      type: "value",
      splitLine: { lineStyle: { color: gridLine } },
      axisLabel: { color: muted, fontSize: 10 },
    },
    series: [
      {
        type: "bar",
        data: items.map((i) => i.count),
        barMaxWidth: 32,
        itemStyle: { color: inkSeries, borderRadius: [3, 3, 0, 0] },
        emphasis: { itemStyle: { color: tealAccent } },
      },
    ],
  };
}

type AdaptiveChartCardProps = {
  chart: BuSummaryChartItem;
  className?: string;
  height?: number;
};

export function AdaptiveChartCard({ chart, className, height = 228 }: AdaptiveChartCardProps) {
  const dark = useIsDarkTheme();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<echarts.ECharts | null>(null);
  const option = useMemo(() => buildChartOption(chart, dark), [chart, dark]);

  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    const inst = echarts.init(el, undefined, { renderer: "canvas" });
    instanceRef.current = inst;
    const ro = new ResizeObserver(() => inst.resize());
    ro.observe(el);
    return () => {
      ro.disconnect();
      inst.dispose();
      instanceRef.current = null;
    };
  }, []);

  useEffect(() => {
    instanceRef.current?.setOption(option, { notMerge: true });
  }, [option]);

  return (
    <div
      className={cn("rounded-xl border border-border bg-card p-4", className)}
      data-testid={`adaptive-chart-${chart.id}`}
    >
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium text-foreground">{chart.title}</h3>
        {chart.subtitle && (
          <span className="text-xs tabular-nums text-muted-foreground">{chart.subtitle}</span>
        )}
      </div>
      <div ref={hostRef} style={{ height }} className="w-full" />
    </div>
  );
}
