/** Native Proteo-Viewer Bottom-Up workbench embedded directly inside Agent Case review. */

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Loader2, Search } from "lucide-react";

import {
  clearPreviewDatasetGrant,
  fetchDatasetCapabilityReport,
  registerPreviewDatasetGrant,
} from "@/api/client";
import type { DatasetCapabilityReport } from "@/api/types";
import { AdaptiveChartCard } from "@/components/charts/AdaptiveChartCard";
import { Button } from "@/components/ui/button";
import {
  fetchBuMatch,
  fetchBuMatches,
  fetchBuMatchMs2,
  fetchBuOverview,
  fetchBuPeptides,
  fetchBuProtein,
  fetchBuProteins,
  fetchBuRtMzHeatmap,
  fetchBuRunChromatogram,
  fetchBuSummaryCharts,
} from "@/features/bu/api/buClient";
import { BuSummaryCards } from "@/features/bu/components/BuSummaryCards";
import { RtMzMiniHeatmap } from "@/features/bu/components/overview/RtMzMiniHeatmap";
import { SequenceCoverage } from "@/features/bu/components/sequence/SequenceCoverage";
import { BuChromatogramChart } from "@/features/bu/components/spectrum/BuChromatogramChart";
import { BuSpectrumChart } from "@/features/bu/components/spectrum/BuSpectrumChart";
import { findDatasetViewCapability } from "@/features/dataset-capabilities/DatasetCapabilityContext";
import { cn } from "@/lib/utils";

type PreviewTab = "overview" | "proteins" | "peptides" | "matches";

type EmbeddedBuPreviewProps = {
  slug: string;
  datasetId: number | null | undefined;
  caseId: string;
  caseVersion: number;
  isPreview: boolean;
  fallbackCapabilityReport?: DatasetCapabilityReport;
};

function fmtVal(v: number | null | undefined, digits = 4): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "-";
  if (Math.abs(v) > 0 && Math.abs(v) < 0.001) return v.toExponential(2);
  return Number(v.toFixed(digits)).toString();
}

export function EmbeddedBuPreview({
  slug,
  datasetId,
  caseId,
  caseVersion,
  isPreview,
  fallbackCapabilityReport,
}: EmbeddedBuPreviewProps) {
  // Register synchronously during render so initial React Query requests carry X-Agent-Preview-Case.
  if (isPreview) {
    registerPreviewDatasetGrant(slug, datasetId, caseId, caseVersion);
  }
  useEffect(() => {
    if (!isPreview) return;
    registerPreviewDatasetGrant(slug, datasetId, caseId, caseVersion);
    return () => clearPreviewDatasetGrant(slug, datasetId);
  }, [slug, datasetId, caseId, caseVersion, isPreview]);

  const [tab, setTab] = useState<PreviewTab>("overview");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [selectedMatchId, setSelectedMatchId] = useState<number | null>(null);
  const [selectedProteinId, setSelectedProteinId] = useState<number | null>(null);

  const keyScope = isPreview ? `preview:${caseId}:${caseVersion}:${slug}` : `public:${slug}`;

  const capabilityQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "capability"],
    queryFn: () => fetchDatasetCapabilityReport(slug),
    retry: 1,
  });
  const capabilityReport = capabilityQuery.data ?? fallbackCapabilityReport ?? null;

  const overviewQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "overview"],
    queryFn: () => fetchBuOverview(slug),
    retry: 1,
  });
  const summaryChartsQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "summary-charts"],
    queryFn: () => fetchBuSummaryCharts(slug),
    enabled: !!overviewQuery.data,
    retry: 1,
  });

  const chromatogramCap = findDatasetViewCapability(capabilityReport, "chromatogram");
  const chromatogramAvailable = chromatogramCap?.availability !== "DISABLED";
  const spectraCap = findDatasetViewCapability(capabilityReport, "spectra", "fragment_annotation");
  const spectraAvailable = spectraCap?.availability !== "DISABLED";
  const proteinsCap = findDatasetViewCapability(capabilityReport, "bu.proteins", "bu_proteins");
  const peptidesCap = findDatasetViewCapability(capabilityReport, "bu.peptides", "bu_peptides");
  const matchesCap = findDatasetViewCapability(capabilityReport, "bu.matches", "bu_matches");

  const defaultRun = overviewQuery.data?.runs.find((r) => r.raw_format === "mzml") ?? overviewQuery.data?.runs[0];

  const chromatogramQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "chromatogram", defaultRun?.run_id],
    queryFn: () => fetchBuRunChromatogram(slug, defaultRun!.run_id, "tic"),
    enabled: tab === "overview" && !!defaultRun && chromatogramAvailable,
    retry: false,
  });
  const rtMzQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "rt-mz", defaultRun?.run_id],
    queryFn: () => fetchBuRtMzHeatmap(slug, { run_id: defaultRun?.run_id, q_filter: false, bins_rt: 60, bins_mz: 60 }),
    enabled: tab === "overview" && !!defaultRun,
    retry: false,
  });

  const proteinsQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "proteins", page, search],
    queryFn: () => fetchBuProteins(slug, { page, page_size: 20, search: search.trim() || undefined }),
    enabled: tab === "proteins" && proteinsCap?.availability !== "DISABLED",
  });
  const proteinDetailQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "protein-detail", selectedProteinId],
    queryFn: () => fetchBuProtein(slug, selectedProteinId!),
    enabled: tab === "proteins" && selectedProteinId !== null,
  });

  const peptidesQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "peptides", page, search],
    queryFn: () => fetchBuPeptides(slug, { page, page_size: 20, search: search.trim() || undefined }),
    enabled: tab === "peptides" && peptidesCap?.availability !== "DISABLED",
  });

  const matchesQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "matches", page, search],
    queryFn: () => fetchBuMatches(slug, { page, page_size: 15, search: search.trim() || undefined }),
    enabled: tab === "matches" && matchesCap?.availability !== "DISABLED",
  });

  useEffect(() => {
    if (tab === "matches" && selectedMatchId === null && matchesQuery.data?.items.length) {
      setSelectedMatchId(matchesQuery.data.items[0].id);
    }
  }, [tab, selectedMatchId, matchesQuery.data]);

  const matchDetailQuery = useQuery({
    queryKey: ["embedded-bu", keyScope, "match-detail", selectedMatchId],
    queryFn: () => fetchBuMatch(slug, selectedMatchId!),
    enabled: tab === "matches" && selectedMatchId !== null,
  });
  const matchMs2Query = useQuery({
    queryKey: ["embedded-bu", keyScope, "match-ms2", selectedMatchId],
    queryFn: () => fetchBuMatchMs2(slug, selectedMatchId!, 20),
    enabled: tab === "matches" && selectedMatchId !== null && spectraAvailable,
    retry: false,
  });

  const switchTab = (next: PreviewTab) => {
    setTab(next);
    setPage(1);
    setSearch("");
  };

  if (overviewQuery.isLoading) {
    return (
      <div className="flex items-center justify-center gap-2 rounded-xl border border-border bg-card py-16 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载原生可视化工作台…</span>
      </div>
    );
  }

  if (overviewQuery.error || !overviewQuery.data) {
    return (
      <div className="rounded-xl border border-border bg-card p-6 text-sm text-muted-foreground">
        预览视图暂不可用，请展开下方技术信息或重试。
      </div>
    );
  }

  const tabs: Array<{ id: PreviewTab; label: string; count?: number; disabled: boolean }> = [
    { id: "overview", label: "Overview", disabled: false },
    {
      id: "proteins",
      label: "Proteins",
      count: overviewQuery.data.counts.proteins,
      disabled: proteinsCap?.availability === "DISABLED",
    },
    {
      id: "peptides",
      label: "Peptides",
      count: overviewQuery.data.counts.peptides,
      disabled: peptidesCap?.availability === "DISABLED",
    },
    {
      id: "matches",
      label: spectraAvailable ? "Matches & Spectra" : "Matches",
      count: overviewQuery.data.counts.matches,
      disabled: matchesCap?.availability === "DISABLED",
    },
  ];

  const hasRtMz = Boolean(
    rtMzQuery.data && rtMzQuery.data.total_points > 0 && rtMzQuery.data.max_count > 0,
  );

  return (
    <div className="space-y-4" data-testid="embedded-bu-preview">
      {/* Native view switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-2.5">
        <div className="flex flex-wrap items-center gap-1.5" role="tablist">
          {tabs.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              disabled={item.disabled}
              aria-selected={tab === item.id}
              data-testid={`preview-tab-${item.id}`}
              onClick={() => switchTab(item.id)}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors",
                item.disabled && "cursor-not-allowed opacity-45",
                tab === item.id
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground",
              )}
            >
              <span>{item.label}</span>
              {typeof item.count === "number" && (
                <span
                  className={cn(
                    "font-mono text-xs tabular-nums",
                    tab === item.id ? "opacity-80" : "text-muted-foreground",
                  )}
                >
                  {item.count.toLocaleString()}
                </span>
              )}
            </button>
          ))}
        </div>

        {tab !== "overview" && (
          <div className="relative w-full sm:w-64">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-muted-foreground" />
            <input
              type="search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setPage(1);
              }}
              placeholder="搜索序列 / 蛋白 / Run…"
              className="h-8 w-full rounded-lg border border-border bg-background pl-8 pr-3 text-xs text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-ring"
            />
          </div>
        )}
      </div>

      {/* OVERVIEW */}
      {tab === "overview" && (
        <div className="space-y-4">
          <BuSummaryCards overview={overviewQuery.data} />

          {summaryChartsQuery.data && summaryChartsQuery.data.charts.length > 0 && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2" data-testid="preview-summary-charts">
              {summaryChartsQuery.data.charts.map((chart) => (
                <AdaptiveChartCard key={chart.id} chart={chart} />
              ))}
            </div>
          )}

          {chromatogramAvailable && chromatogramQuery.data && chromatogramQuery.data.rt.length > 0 && (
            <div className="rounded-xl border border-border bg-card p-4">
              <div className="mb-2 text-sm font-medium text-foreground">Run Chromatogram (TIC)</div>
              <BuChromatogramChart chromatogram={chromatogramQuery.data} />
            </div>
          )}

          {hasRtMz && rtMzQuery.data && (
            <div className="rounded-xl border border-border bg-card p-4">
              <div className="mb-2 text-sm font-medium text-foreground">RT-m/z Identifications</div>
              <RtMzMiniHeatmap heatmap={rtMzQuery.data} />
            </div>
          )}
        </div>
      )}

      {/* PROTEINS */}
      {tab === "proteins" && (
        <div className="space-y-4">
          <div className="overflow-x-auto rounded-xl border border-border bg-card">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">Accession</th>
                  <th className="px-3 py-2 font-medium">Gene</th>
                  <th className="px-3 py-2 text-right font-medium">Peptides</th>
                  <th className="px-3 py-2 text-right font-medium">Matches</th>
                  <th className="px-3 py-2 text-right font-medium">Best q-value</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {(proteinsQuery.data?.items ?? []).map((prot) => (
                  <tr
                    key={prot.id}
                    onClick={() => setSelectedProteinId(prot.id)}
                    className={cn(
                      "cursor-pointer transition-colors hover:bg-muted/40",
                      selectedProteinId === prot.id && "bg-muted/60",
                    )}
                  >
                    <td className="px-3 py-2 font-mono font-medium text-foreground">{prot.accession}</td>
                    <td className="px-3 py-2 text-muted-foreground">{prot.gene_name ?? "-"}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{prot.peptide_count}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{prot.match_count}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtVal(prot.best_q_value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {proteinsQuery.data && proteinsQuery.data.total > 20 && (
            <Pager page={page} total={proteinsQuery.data.total} pageSize={20} onChange={setPage} />
          )}
          {proteinDetailQuery.data && <SequenceCoverage protein={proteinDetailQuery.data} />}
        </div>
      )}

      {/* PEPTIDES */}
      {tab === "peptides" && (
        <div className="space-y-3">
          <div className="overflow-x-auto rounded-xl border border-border bg-card">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">Sequence</th>
                  <th className="px-3 py-2 text-right font-medium">Charge</th>
                  <th className="px-3 py-2 text-right font-medium">Precursor m/z</th>
                  <th className="px-3 py-2 text-right font-medium">Matches</th>
                  <th className="px-3 py-2 text-right font-medium">Proteins</th>
                  <th className="px-3 py-2 text-right font-medium">Best q-value</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {(peptidesQuery.data?.items ?? []).map((pep) => (
                  <tr key={pep.id} className="hover:bg-muted/30">
                    <td className="px-3 py-2 font-mono font-medium text-foreground">{pep.sequence}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{pep.best_charge ? `+${pep.best_charge}` : "-"}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtVal(pep.best_precursor_mz, 3)}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{pep.match_count}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{pep.protein_count}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtVal(pep.best_q_value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {peptidesQuery.data && peptidesQuery.data.total > 20 && (
            <Pager page={page} total={peptidesQuery.data.total} pageSize={20} onChange={setPage} />
          )}
        </div>
      )}

      {/* MATCHES & LIVE B/Y SPECTRA */}
      {tab === "matches" && (
        <div className="space-y-4">
          <div className="overflow-x-auto rounded-xl border border-border bg-card">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">Modified Peptide</th>
                  <th className="px-3 py-2 font-medium">Run</th>
                  <th className="px-3 py-2 text-right font-medium">Scan</th>
                  <th className="px-3 py-2 text-right font-medium">z</th>
                  <th className="px-3 py-2 text-right font-medium">Score</th>
                  <th className="px-3 py-2 text-right font-medium">q-value</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {(matchesQuery.data?.items ?? []).map((m) => (
                  <tr
                    key={m.id}
                    onClick={() => setSelectedMatchId(m.id)}
                    className={cn(
                      "cursor-pointer transition-colors hover:bg-muted/40",
                      selectedMatchId === m.id && "bg-muted/70",
                    )}
                  >
                    <td className="px-3 py-2 font-mono font-medium text-foreground">
                      {m.modified_sequence ?? m.sequence}
                    </td>
                    <td className="max-w-[160px] truncate px-3 py-2 text-muted-foreground">{m.run_name}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{m.scan_number || "-"}</td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {m.precursor_charge ? `+${m.precursor_charge}` : "-"}
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtVal(m.score, 2)}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtVal(m.q_value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {matchesQuery.data && matchesQuery.data.total > 15 && (
            <Pager page={page} total={matchesQuery.data.total} pageSize={15} onChange={setPage} />
          )}

          {spectraAvailable && selectedMatchId !== null && (
            <div className="rounded-xl border border-border bg-card p-4" data-testid="preview-live-spectrum">
              <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
                <div className="text-sm font-medium text-foreground">
                  MS2 Fragment Spectrum —{" "}
                  <span className="font-mono">{matchDetailQuery.data?.modified_sequence ?? matchDetailQuery.data?.sequence ?? `#${selectedMatchId}`}</span>
                </div>
                {matchMs2Query.data && (
                  <span className="font-mono text-xs text-muted-foreground">
                    Scan {matchMs2Query.data.scan} · {matchMs2Query.data.matched_ions.length} matched b/y ions
                  </span>
                )}
              </div>
              {matchMs2Query.isLoading ? (
                <div className="flex items-center gap-2 py-12 text-xs text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" /> 正在加载谱图与 b/y 离子标注…
                </div>
              ) : matchMs2Query.data && matchDetailQuery.data ? (
                <BuSpectrumChart
                  spectrum={matchMs2Query.data}
                  sequence={matchDetailQuery.data.sequence}
                  precursorCharge={matchDetailQuery.data.precursor_charge}
                  precursorMz={matchDetailQuery.data.precursor_mz}
                  height={320}
                />
              ) : (
                <div className="py-6 text-xs text-muted-foreground">
                  当前匹配暂无对应 MS2 谱图扫描（或未提供 .mzML 谱图文件）。
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Pager({
  page,
  total,
  pageSize,
  onChange,
}: {
  page: number;
  total: number;
  pageSize: number;
  onChange: (next: number) => void;
}) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <div className="flex items-center justify-between text-xs text-muted-foreground">
      <span className="tabular-nums">
        Page {page} / {totalPages} · {total.toLocaleString()} rows
      </span>
      <div className="flex items-center gap-1.5">
        <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => onChange(page - 1)}>
          <ChevronLeft className="h-3.5 w-3.5" />
        </Button>
        <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => onChange(page + 1)}>
          <ChevronRight className="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  );
}
