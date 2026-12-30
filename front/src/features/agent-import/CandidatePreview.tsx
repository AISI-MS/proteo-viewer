import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ChevronLeft, ChevronRight, Loader2, Search, ShieldCheck, X } from "lucide-react";

import type { AgentImportCaseOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { parseApiError } from "@/lib/apiError";
import { cn } from "@/lib/utils";
import {
  candidatePreviewKey, fetchCandidatePreview, fetchCandidateSpectrum,
  type CandidateRecord, type CandidateSection, type CandidateSpectrum,
} from "./candidatePreviewApi";

const SECTIONS: CandidateSection[] = ["matches", "peptides", "proteins", "spectra"];
const COLUMNS: Record<CandidateSection, Array<[string, string]>> = {
  matches: [["source_record_id", "Source ID"], ["sequence", "Sequence"], ["charge", "Charge"], ["run", "Run"], ["rt_seconds", "RT (s)"], ["q_value", "Q-value"], ["spectrum_link_state", "Spectrum link"]],
  peptides: [["sequence", "Sequence"], ["modified_sequences", "Modified sequences"], ["protein_count", "Proteins"], ["match_count", "Matches"]],
  proteins: [["accession", "Accession"], ["name", "Name"], ["gene", "Gene"], ["sequence_state", "Sequence evidence"], ["peptide_count", "Peptides"], ["match_count", "Matches"]],
  spectra: [["native_id", "Native ID"], ["scan", "Scan"], ["ms_level", "MS level"], ["run", "Run"], ["rt_seconds", "RT (s)"]],
};

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "Not supplied";
  if (Array.isArray(value)) return value.length ? value.map(displayValue).join("; ") : "None";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function SpectrumPlot({ spectrum }: { spectrum: CandidateSpectrum }) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  useEffect(() => {
    const observer = new ResizeObserver(entries => setWidth(Math.max(240, entries[0].contentRect.width)));
    if (container.current) observer.observe(container.current);
    return () => observer.disconnect();
  }, []);
  const plot = useMemo(() => {
    const left = 64;
    const right = width - 20;
    const top = 20;
    const bottom = 210;
    const minimumMz = spectrum.mz.reduce((minimum, value) => Math.min(minimum, value), Infinity);
    const maximumMz = spectrum.mz.reduce((maximum, value) => Math.max(maximum, value), -Infinity);
    const maximumIntensity = Math.max(1, spectrum.intensity.reduce((maximum, value) => Math.max(maximum, value), 0));
    const range = Math.max(1, maximumMz - minimumMz);
    const path = spectrum.mz.map((value, index) => {
      const horizontal = left + (value - minimumMz) / range * (right - left);
      const vertical = bottom - spectrum.intensity[index] / maximumIntensity * (bottom - top);
      return `M${horizontal},${bottom}V${vertical}`;
    }).join("");
    return { left, right, top, bottom, minimumMz, range, maximumIntensity, path };
  }, [spectrum, width]);
  return <div ref={container} className="min-w-0" data-testid="candidate-spectrum-plot">
    {spectrum.mz.length === 0 ? <p className="p-5 text-sm text-muted-foreground">This spectrum contains no peaks.</p> : <svg viewBox={`0 0 ${width} 260`} className="w-full" role="img" aria-label={`Actual candidate spectrum, scan ${spectrum.scan}, MS${spectrum.ms_level}`}>
      <path d={`M${plot.left},${plot.top}V${plot.bottom}H${plot.right}`} fill="none" stroke="hsl(var(--muted-foreground))" strokeWidth="1" />
      <path d={plot.path} fill="none" stroke="hsl(var(--primary))" strokeWidth="1" />
      {[0, 1, 2, 3].map(tick => <text key={tick} x={plot.left + (plot.right - plot.left) * tick / 3} y={232} textAnchor="middle" fill="hsl(var(--muted-foreground))" fontSize="11">{(plot.minimumMz + plot.range * tick / 3).toFixed(1)}</text>)}
      <text x={plot.left - 8} y={plot.top + 5} textAnchor="end" fill="hsl(var(--muted-foreground))" fontSize="10">{plot.maximumIntensity.toExponential(1)}</text>
      <text x={(plot.left + plot.right) / 2} y={254} textAnchor="middle" fill="hsl(var(--foreground))" fontSize="12">m/z</text>
      <text transform="translate(14 115) rotate(-90)" textAnchor="middle" fill="hsl(var(--foreground))" fontSize="12">Intensity</text>
    </svg>}
    <p className="px-2 text-xs text-muted-foreground">Scan {spectrum.scan} · MS{spectrum.ms_level} · RT {spectrum.rt_seconds} s · {spectrum.total_peak_count.toLocaleString()} peaks</p>
    {spectrum.displayed_peak_count < spectrum.total_peak_count && <p className="mt-2 px-2 text-xs text-warning">Showing the {spectrum.displayed_peak_count.toLocaleString()} most intense original peaks. This interactive preview is limited; the candidate itself is unchanged.</p>}
  </div>;
}

export function CandidatePreview({ item, busy, actionError, onClose, onApprove }: {
  item: AgentImportCaseOut;
  busy: boolean;
  actionError: string | null;
  onClose: () => void;
  onApprove: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const identity = candidatePreviewKey(item);
  const [section, setSection] = useState<CandidateSection>(item.analysis_category === "SPECTRA_ONLY" ? "spectra" : "matches");
  const [page, setPage] = useState(1);
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<CandidateRecord | null>(null);
  const [spectrumId, setSpectrumId] = useState<string | null>(null);
  const query = useQuery({queryKey: ["agent-candidate-preview", identity, section, page, search], queryFn: () => fetchCandidatePreview(item, section, page, search), retry: false});
  const spectrum = useQuery({queryKey: ["agent-candidate-spectrum", identity, spectrumId], queryFn: () => fetchCandidateSpectrum(item, spectrumId!), enabled: Boolean(spectrumId), retry: false});
  const data = query.data;
  const matching = data?.case_id === item.case_id && data?.version === item.version && data?.candidate_sha256 === item.candidate_zp_sha256 && data.read_only === true;
  const spectrumMatches = !spectrumId || (spectrum.data?.case_id === item.case_id && spectrum.data?.version === item.version && spectrum.data?.candidate_sha256 === item.candidate_zp_sha256 && !spectrum.isFetching && !spectrum.isError);
  const canApprove = matching && !query.isFetching && !query.isError && spectrumMatches && !busy;

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return <dialog ref={dialog} aria-labelledby="candidate-preview-title" className="m-auto w-[calc(100%-2rem)] max-w-[1440px] rounded-xl border border-border bg-background p-0 text-foreground shadow-xl backdrop:bg-black/40" onCancel={event => {event.preventDefault(); if (!busy) onClose();}}>
    <div className="flex max-h-[calc(100dvh-2rem)] min-h-0 flex-col" data-testid="agent-candidate-preview">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-5 py-4">
        <div><h2 id="candidate-preview-title" className="flex items-center gap-2 text-lg font-semibold"><ShieldCheck className="h-5 w-5 text-primary" />Candidate preview</h2><p className="mt-1 text-xs text-muted-foreground">Actual, read-only data from the validated .zp · Not imported · Revision {item.context_revision}</p></div>
        <Button variant="ghost" size="icon" aria-label="Close candidate preview" disabled={busy} onClick={onClose}><X className="h-4 w-4" /></Button>
      </header>
      <div className="min-h-0 flex-1 overflow-auto p-5">
        <div className="mb-4 flex flex-wrap items-center gap-2" role="tablist" aria-label="Candidate data sections">{SECTIONS.map(value => <button type="button" key={value} role="tab" id={`candidate-tab-${value}`} aria-controls="candidate-records" aria-selected={section === value} className={cn("rounded-md border px-3 py-2 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", section === value ? "border-primary bg-primary/10 text-primary" : "border-border text-muted-foreground")} onClick={() => {setSection(value); setPage(1); setSelected(null); setSpectrumId(null);}}>{value[0].toUpperCase() + value.slice(1)}{data && <span className="ml-2 tabular-nums">{data.counts[value] === null ? "Unavailable" : data.counts[value].toLocaleString()}</span>}</button>)}</div>
        <form className="mb-4 flex max-w-lg gap-2" onSubmit={event => {event.preventDefault(); setSearch(searchInput.trim()); setPage(1); setSelected(null);}}><Input aria-label="Search candidate records" value={searchInput} onChange={event => setSearchInput(event.target.value)} placeholder="Search IDs, accessions, sequences, or runs…" maxLength={200} /><Button type="submit" variant="outline"><Search className="h-4 w-4" />Search</Button></form>
        {query.isError && <p role="alert" className="mb-4 rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{parseApiError(query.error).message ?? "Candidate preview could not be loaded. Close this preview and open the latest candidate."}</p>}
        {data && !matching && <p role="alert" className="mb-4 text-sm text-destructive">The preview does not match the current candidate. Approval is disabled.</p>}
        {query.isFetching && <p className="mb-4 flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Reading validated candidate data…</p>}
        {matching && data && <>
          {data.warnings.map(warning => <p key={warning} className="mb-3 rounded-md bg-muted/50 p-3 text-xs leading-relaxed text-muted-foreground">{warning}</p>)}
          <div className="grid min-w-0 gap-5 xl:grid-cols-[minmax(0,1.7fr)_minmax(260px,1fr)]">
            <section className="min-w-0" id="candidate-records" role="tabpanel" aria-labelledby={`candidate-tab-${section}`}>
              <div className="overflow-auto rounded-lg border border-border"><table className="w-full text-left text-xs"><thead className="bg-muted/40"><tr>{COLUMNS[section].map(([field, label]) => <th key={field} className="whitespace-nowrap p-3 font-medium">{label}</th>)}</tr></thead><tbody>{data.items.map(row => <tr key={row.id} className={cn("border-t border-border/60 hover:bg-muted/30", selected?.id === row.id && "bg-primary/5")}>{COLUMNS[section].map(([field], index) => <td key={field} className="max-w-xs break-words p-3 align-top">{index === 0 ? <button type="button" className="text-left font-medium text-primary underline-offset-4 hover:underline" aria-label={`Inspect ${displayValue(row[field])}`} onClick={() => {setSelected(row); setSpectrumId(section === "spectra" ? String(row.spectrum_id) : null);}}>{displayValue(row[field])}</button> : displayValue(row[field])}</td>)}</tr>)}</tbody></table>{data.items.length === 0 && <p className="p-8 text-center text-sm text-muted-foreground">{data.counts[section] === null ? "No registered identification preview is available for this candidate. Inspect the available spectra and validation report instead." : search ? "No candidate records match this search." : "This candidate contains no records in this section."}</p>}</div>
              <div className="mt-3 flex items-center justify-between gap-3 text-xs text-muted-foreground"><span>{data.total.toLocaleString()} records · Page {data.page} of {Math.max(1, Math.ceil(data.total / data.page_size))}</span><div className="flex gap-2"><Button variant="outline" size="sm" aria-label="Previous preview page" disabled={page <= 1 || query.isFetching} onClick={() => {setPage(page - 1); setSelected(null); setSpectrumId(null);}}><ChevronLeft className="h-4 w-4" />Previous</Button><Button variant="outline" size="sm" aria-label="Next preview page" disabled={page * data.page_size >= data.total || query.isFetching} onClick={() => {setPage(page + 1); setSelected(null); setSpectrumId(null);}}>Next<ChevronRight className="h-4 w-4" /></Button></div></div>
            </section>
            <section className="min-w-0 rounded-lg border border-border p-4" aria-label="Candidate record details"><h3 className="mb-3 text-sm font-medium">Record details</h3>{selected ? <><p className="mb-3 break-all font-mono text-[11px] text-muted-foreground">{selected.id}</p>{section === "matches" && (typeof selected.spectrum_id === "string" && ["DIRECT", "DERIVED"].includes(String(selected.spectrum_link_state)) ? <Button variant="outline" size="sm" className="mb-3" onClick={() => setSpectrumId(String(selected.spectrum_id))}>View linked spectrum</Button> : <p className="mb-3 text-xs text-muted-foreground">No verified spectrum link is available for this match.</p>)}<details open className="text-xs"><summary className="cursor-pointer">Original candidate fields</summary><pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3 text-[11px]">{JSON.stringify(selected, null, 2)}</pre></details></> : <p className="text-xs leading-relaxed text-muted-foreground">Select a record to inspect original fields, sequences, relationships, and available spectrum links. Zero values and missing values remain distinct.</p>}</section>
          </div>
        </>}
        {spectrumId && <section className="mt-5 rounded-lg border border-border p-4"><h3 className="mb-3 text-sm font-medium">Actual candidate spectrum</h3>{spectrum.isFetching && <p className="text-sm text-muted-foreground">Reading spectrum arrays…</p>}{spectrum.isError && <p role="alert" className="text-sm text-destructive">{parseApiError(spectrum.error).message ?? "This spectrum could not be read."}</p>}{spectrum.data && spectrum.data.version === item.version && spectrum.data.candidate_sha256 === item.candidate_zp_sha256 && <SpectrumPlot spectrum={spectrum.data} />}</section>}
      </div>
      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-border bg-card px-5 py-4"><div className="min-w-0 flex-1"><p className="text-xs text-muted-foreground">Previewing never registers a dataset. Confirmation imports this exact candidate.</p>{actionError && <p role="alert" className="mt-1 text-sm text-destructive">{actionError}</p>}</div><Button variant="outline" disabled={busy} onClick={onClose}>Back to workflow</Button><Button disabled={!canApprove} onClick={() => {if (canApprove) onApprove();}}>{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}Confirm and import</Button></footer>
    </div>
  </dialog>;
}
