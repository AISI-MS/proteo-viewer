"""Read-only, version-pinned access to a validated, unpublished candidate."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
from typing import Any, Iterator, Literal

from app.agent_import.case_service import CaseRecord
from app.agent_import.errors import AgentImportError
from app.agent_import.input_assets import hash_file
from app.agent_import.source_code import _linked
from app.agent_import.states import CaseStatus
from app.declarative_ingest import read_semantic_zp
from app.declarative_ingest.semantic_schema import SEMANTIC_EXTENSION_TYPE, SemanticDataset
from app.zp_runtime.package import zp_read_error_classes, zp_reader_class


PreviewSection = Literal["proteins", "peptides", "matches", "spectra"]


@dataclass(frozen=True)
class CandidateData:
    reader: Any
    semantic: SemanticDataset | None
    spectra: list[Any]
    runs: list[Any]


def require_preview_candidate(case: CaseRecord, version: int, candidate_sha256: str) -> None:
    if case.status != CaseStatus.READY_FOR_REVIEW or case.ever_published or case.dataset_id is not None:
        raise AgentImportError("AGENT_PREVIEW_NOT_READY", "Only an unpublished, validated candidate can be previewed.", status_code=409)
    if case.version != version or case.candidate_zp_sha256 != candidate_sha256:
        raise AgentImportError("AGENT_PREVIEW_CHANGED", "The candidate changed. Close this preview and open the latest candidate.", status_code=409)
    if not case.candidate_zp_path or not case.candidate_zp_sha256:
        raise AgentImportError("AGENT_CANDIDATE_MISSING", "The validated candidate is not available.", status_code=409)


def _signature(path: Path) -> tuple[int, ...]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=2)
def _read_candidate(path: str, sha256: str, signature: tuple[int, ...]) -> CandidateData:
    reader = zp_reader_class()(Path(path))
    extensions = reader.read_extensions_by_types([SEMANTIC_EXTENSION_TYPE])
    semantic = read_semantic_zp(path) if extensions else None
    return CandidateData(reader=reader, semantic=semantic, spectra=reader.read_spectra(), runs=reader.read_runs())


@contextmanager
def _candidate_data(case: CaseRecord) -> Iterator[CandidateData]:
    try:
        selected = Path(case.candidate_zp_path or "").absolute()
        if any(_linked(parent) for parent in (selected, *selected.parents)):
            raise AgentImportError("AGENT_PREVIEW_INVALID_PATH", "A linked candidate cannot be previewed.", status_code=409)
        path = selected.resolve(strict=True)
        before = _signature(path)
        if not path.is_file() or hash_file(path) != case.candidate_zp_sha256:
            raise AgentImportError("AGENT_ZP_CANDIDATE_CHANGED", "The validated candidate no longer matches its recorded digest.", status_code=409)
        if _signature(path) != before:
            raise AgentImportError("AGENT_ZP_CANDIDATE_CHANGED", "The candidate changed while it was being read.", status_code=409)
        data = _read_candidate(str(path), case.candidate_zp_sha256 or "", before)
        yield data
        if _signature(path) != before:
            raise AgentImportError("AGENT_ZP_CANDIDATE_CHANGED", "The candidate changed while it was being read.", status_code=409)
    except AgentImportError:
        raise
    except OSError as exc:
        raise AgentImportError("AGENT_PREVIEW_UNAVAILABLE", "The candidate file is not readable.", status_code=409) from exc
    except (ValueError, RuntimeError, KeyError) as exc:
        raise AgentImportError("AGENT_PREVIEW_INVALID", "The candidate could not be read safely. No data was imported.", status_code=422) from exc
    except zp_read_error_classes() as exc:
        raise AgentImportError("AGENT_PREVIEW_INVALID", "The candidate binary could not be read safely. No data was imported.", status_code=422) from exc


def _identity(case: CaseRecord) -> dict[str, Any]:
    return {"case_id": case.case_id, "version": case.version, "candidate_sha256": case.candidate_zp_sha256, "read_only": True}


def _records(data: CandidateData, section: PreviewSection) -> list[dict[str, Any]]:
    if section == "spectra":
        names = {run.run_id: run.run_name for run in data.runs}
        return [{"id": row.spectrum_id, "spectrum_id": row.spectrum_id, "run": names.get(row.run_id, row.run_id),
                 "ms_level": row.ms_level, "scan": row.scan_number, "native_id": row.native_id,
                 "rt_seconds": row.rt} for row in data.spectra]
    semantic = data.semantic
    if semantic is None:
        return []
    if section == "proteins":
        return [{**row.model_dump(mode="json"), "id": row.protein_id,
                 "peptide_count": len(row.peptide_ids), "match_count": len(row.identification_ids)} for row in semantic.proteins]
    if section == "peptides":
        return [{**row.model_dump(mode="json"), "id": row.peptide_id,
                 "protein_count": len(row.protein_ids), "match_count": len(row.identification_ids)} for row in semantic.peptides]
    peptides = {row.peptide_id: row.sequence for row in semantic.peptides}
    proteins = {row.protein_id: row.accession for row in semantic.proteins}
    runs = {row.run_id: row.name for row in semantic.runs}
    quantities = {row.quantification_id: row.model_dump(mode="json") for row in semantic.quantification}
    return [{**row.model_dump(mode="json"), "id": row.identification_id,
             "sequence": peptides.get(row.peptide_id), "run": runs.get(row.run_id, row.run_id),
             "protein_accessions": [proteins[identifier] for identifier in row.protein_ids if identifier in proteins],
             "quantification": [quantities[identifier] for identifier in row.quantification_ids if identifier in quantities]}
            for row in semantic.identifications]


def preview_candidate(case: CaseRecord, *, section: PreviewSection, page: int, page_size: int, search: str = "") -> dict[str, Any]:
    with _candidate_data(case) as data:
        semantic = data.semantic
        records = _records(data, section)
        if search.strip():
            needle = search.strip().casefold()
            keys = ("id", "accession", "sequence", "name", "description", "source_record_id", "run", "native_id", "scan")
            records = [row for row in records if any(needle in str(row.get(key, "")).casefold() for key in keys)]
        offset = (page - 1) * page_size
        return {**_identity(case), "analysis_category": case.analysis_category, "source_profile": case.source_profile,
                "section": section, "semantic_available": semantic is not None,
                "counts": {"proteins": len(semantic.proteins) if semantic else None,
                           "peptides": len(semantic.peptides) if semantic else None,
                           "matches": len(semantic.identifications) if semantic else None, "spectra": len(data.spectra)},
                "items": records[offset:offset + page_size], "total": len(records), "page": page, "page_size": page_size,
                "warnings": list(semantic.warnings) if semantic else ["Identification tables are not available in this candidate's registered semantic extension. Spectra remain available when present."]}


def preview_spectrum(case: CaseRecord, spectrum_id: str) -> dict[str, Any]:
    with _candidate_data(case) as data:
        if not any(row.spectrum_id == spectrum_id for row in data.spectra):
            raise AgentImportError("AGENT_PREVIEW_SPECTRUM_NOT_FOUND", "This spectrum is not present in the candidate.", status_code=404)
        spectrum, mz_array, intensity_array = data.reader.read_spectrum_arrays(spectrum_id)
        if len(mz_array.values) != len(intensity_array.values):
            raise AgentImportError("AGENT_PREVIEW_INVALID", "Spectrum array lengths do not match.", status_code=422)
        peaks = [(float(mz), float(intensity)) for mz, intensity in zip(mz_array.values, intensity_array.values)]
        if any(not math.isfinite(mz) or not math.isfinite(intensity) or mz < 0 or intensity < 0 for mz, intensity in peaks):
            raise AgentImportError("AGENT_PREVIEW_INVALID", "The candidate spectrum contains invalid peak values.", status_code=422)
        total = len(peaks)
        if total > 20000:
            peaks = sorted(sorted(peaks, key=lambda peak: peak[1], reverse=True)[:20000])
        return {**_identity(case), "spectrum_id": spectrum.spectrum_id, "run_id": spectrum.run_id,
                "ms_level": spectrum.ms_level, "scan": spectrum.scan_number, "native_id": spectrum.native_id,
                "rt_seconds": spectrum.rt, "mz": [peak[0] for peak in peaks], "intensity": [peak[1] for peak in peaks],
                "total_peak_count": total, "displayed_peak_count": len(peaks)}
