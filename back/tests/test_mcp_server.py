"""Protocol-level tests for the Proteo-Viewer Streamable HTTP /mcp endpoint."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.transport_security import TransportSecurityMiddleware

from app import mcp_server
from app.api.deps import get_db
from app.api.v1 import datasets as datasets_api
from app.core.config import settings
from app.dataset_capabilities import (
    DatasetCapabilityReport,
    EntityCapability,
    FactState,
    ValidatedDatasetFacts,
    compile_capability_report,
    compile_legacy_capability_report,
)
from app.main import app
from app.schemas import CutoffOut, DatasetOut
from app.services import import_jobs
from app.services.import_planner.types import DatasetShape, ImportPlan


@asynccontextmanager
async def _mcp_session() -> AsyncIterator[ClientSession]:
    """Connect a real MCP Streamable HTTP ClientSession to the FastAPI app over ASGI."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http_client,
            streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http_client) as (
                read_stream,
                write_stream,
                _,
            ),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            yield session


def _parse_tool_payload(result: Any) -> dict[str, Any]:
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    assert result.content, "Expected non-empty MCP tool content"
    return json.loads(result.content[0].text)


def _parse_tool_error(result: Any) -> dict[str, Any]:
    assert result.isError is True
    assert result.content, "Expected error text in MCP tool result"
    text = result.content[0].text
    json_start = text.find("{")
    assert json_start != -1, f"Expected JSON error payload, got: {text}"
    return json.loads(text[json_start:])


def _sample_td_dataset(slug: str = "histone-td", source_path: str = "/data/histone") -> DatasetOut:
    return DatasetOut(
        id=1,
        slug=slug,
        name="Histone Top-Down",
        description="TopPIC sample",
        source_path=source_path,
        capabilities={"has_spectrum_files": True, "has_proteoforms": True, "has_proteins": True, "has_prsms": True},
        analysis_mode="TOP_DOWN",
        dataset_mode="top_down",
        status="READY",
        source_software="TopPIC_TopFD",
        extra_metadata={},
        created_at=datetime(2026, 10, 29, 12, 0, tzinfo=UTC),
        cutoffs=[
            CutoffOut(id=1, kind="prsm", label="TopPIC PrSM cutoff", protein_count=3, proteoform_count=12, prsm_count=45),
        ],
    )


def _sample_bu_dataset(slug: str = "hela-bu", source_path: str = "/data/hela") -> DatasetOut:
    return DatasetOut(
        id=2,
        slug=slug,
        name="HeLa Bottom-Up",
        description="DIA-NN sample",
        source_path=source_path,
        capabilities={"has_spectrum_files": True, "has_identifications": True, "has_proteins": True},
        analysis_mode="BOTTOM_UP",
        dataset_mode="bottom_up",
        status="READY",
        source_software="DIA-NN_2.0",
        extra_metadata={},
        created_at=datetime(2026, 10, 30, 8, 30, tzinfo=UTC),
        cutoffs=[],
    )


def _sample_bu_report(dataset_id: int = 2) -> DatasetCapabilityReport:
    return compile_capability_report(
        ValidatedDatasetFacts(
            dataset_id=dataset_id,
            analysis_mode="BOTTOM_UP",
            entities=[
                EntityCapability(entity="spectra", state=FactState.DIRECT, count=100),
                EntityCapability(entity="psms", state=FactState.DIRECT, count=20),
                EntityCapability(entity="peptides", state=FactState.DIRECT, count=15),
                EntityCapability(entity="proteins", state=FactState.DIRECT, count=5),
                EntityCapability(entity="protein_sequences", state=FactState.DIRECT, count=5),
                EntityCapability(entity="peptide_positions", state=FactState.DIRECT, count=15),
                EntityCapability(entity="quantification", state=FactState.MISSING, reason_code="QUANT_MISSING"),
            ],
        )
    )


def test_mcp_list_tools_exposes_only_four_semantic_tools_with_annotations() -> None:
    async def _run() -> None:
        async with _mcp_session() as session:
            listed = await session.list_tools()

        tools = {tool.name: tool for tool in listed.tools}
        assert set(tools.keys()) == {
            "viewer_status",
            "list_datasets",
            "import_dataset",
            "get_dataset_link",
        }
        expected_read_only = {
            "viewer_status": True,
            "list_datasets": True,
            "import_dataset": False,
            "get_dataset_link": True,
        }
        for name, expected_ro in expected_read_only.items():
            ann = tools[name].annotations
            assert ann is not None, f"Tool {name} missing ToolAnnotations"
            assert ann.readOnlyHint is expected_ro
            assert ann.destructiveHint is False
            assert ann.idempotentHint is True

    asyncio.run(_run())


def test_mcp_viewer_status_returns_health_and_public_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://127.0.0.1:7000/")

    async def _run() -> None:
        async with _mcp_session() as session:
            result = await session.call_tool("viewer_status", {})

        assert result.isError is False
        payload = _parse_tool_payload(result)
        assert payload["status"] == "ok"
        assert payload["version"] == mcp_server.APP_VERSION
        assert payload["public_base_url"] == "http://127.0.0.1:7000"
        assert "TD_TOPPIC_HTML" in payload["supported_import_types"]
        assert "BU_DIA_NN" in payload["supported_import_types"]

    asyncio.run(_run())


def test_mcp_list_datasets_filters_clamps_and_builds_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://127.0.0.1:7000")
    sample = [_sample_td_dataset(), _sample_bu_dataset()]
    monkeypatch.setattr(datasets_api, "list_datasets", lambda _session: sample)

    async def _run() -> None:
        async with _mcp_session() as session:
            all_res = await session.call_tool("list_datasets", {"limit": 1})
            query_res = await session.call_tool("list_datasets", {"limit": 200, "query": "hela"})

        all_payload = _parse_tool_payload(all_res)
        assert all_payload["total"] == 2
        assert len(all_payload["datasets"]) == 1
        assert all_payload["datasets"][0]["slug"] == "histone-td"
        assert all_payload["datasets"][0]["url"] == "http://127.0.0.1:7000/datasets/histone-td"
        assert all_payload["datasets"][0]["import_type"] == "TopPIC_TopFD"

        query_payload = _parse_tool_payload(query_res)
        assert query_payload["total"] == 1
        assert query_payload["datasets"][0]["slug"] == "hela-bu"
        assert query_payload["datasets"][0]["url"] == "http://127.0.0.1:7000/datasets/hela-bu"

    asyncio.run(_run())


class _FakeImportHarness:
    """In-memory fake for import_jobs and dataset lookup during MCP import tests."""

    def __init__(self, dataset_dir: Path) -> None:
        self.dataset_dir = dataset_dir
        self.jobs: dict[str, import_jobs.ImportJob] = {}
        self.poll_counts: dict[str, int] = {}
        self.imported_slugs: list[str] = []
        self.enqueue_calls: int = 0

    def find_dup(self, _fp: str, _kind: str) -> import_jobs.ExistingDatasetFingerprintMatch | None:
        if not self.imported_slugs:
            return None
        return import_jobs.ExistingDatasetFingerprintMatch(
            slug=self.imported_slugs[0],
            dataset_name=self.dataset_dir.name,
        )

    def get_active_job(self, slug: str) -> import_jobs.ImportJob | None:
        for job in reversed(list(self.jobs.values())):
            if job.dataset_slug == slug and job.status in {"queued", "running"}:
                return job
        return None

    def enqueue(
        self,
        *,
        source_path: str,
        slug: str,
        name: str,
        description: str | None,
        import_type: str | None = None,
    ) -> import_jobs.ImportJob:
        del source_path, name, description, import_type
        self.enqueue_calls += 1
        job_id = f"job-{len(self.jobs) + 1}"
        job = import_jobs.ImportJob(job_id=job_id, status="queued", dataset_slug=slug)
        self.jobs[job_id] = job
        self.poll_counts[job_id] = 0
        return job

    def get_job(self, job_id: str) -> import_jobs.ImportJob | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        self.poll_counts[job_id] += 1
        if self.poll_counts[job_id] >= 2:
            job.status = "success"
            job.message = "Import finished."
            if job.dataset_slug and job.dataset_slug not in self.imported_slugs:
                self.imported_slugs.append(job.dataset_slug)
        else:
            job.status = "running"
        return job

    def detail(self, slug: str, _session: Any) -> DatasetOut:
        if slug in self.imported_slugs:
            return _sample_td_dataset(slug=slug, source_path=str(self.dataset_dir))
        raise HTTPException(404, f"dataset not found: {slug}")

    def report(self, slug: str, session: Any) -> DatasetCapabilityReport:
        ds = self.detail(slug, session)
        return compile_legacy_capability_report(
            dataset_id=ds.id,
            capabilities=ds.capabilities,
            analysis_mode=ds.analysis_mode,
        )


def test_mcp_import_dataset_wait_nonwait_and_idempotent_duplicate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://127.0.0.1:7000")
    dataset_dir = tmp_path / "run_toppic"
    dataset_dir.mkdir()
    sample_file = dataset_dir / "sample.mzML"
    sample_file.write_text("<mzML/>", encoding="utf-8")

    fake_plan = ImportPlan(
        shape=DatasetShape.MZML_ONLY,
        spectra_source="mzml_memory",
        need_toppic_multirun_pass=False,
        mzml_files=(sample_file,),
    )
    harness = _FakeImportHarness(dataset_dir)
    monkeypatch.setattr(mcp_server, "resolve_ingest_root", lambda p: p)
    monkeypatch.setattr(mcp_server, "plan_zip_ingest", lambda _p: fake_plan)
    monkeypatch.setattr(import_jobs, "find_dataset_with_fingerprint", harness.find_dup)
    monkeypatch.setattr(import_jobs, "get_active_job_for_slug", harness.get_active_job)
    monkeypatch.setattr(import_jobs, "enqueue_path_import", harness.enqueue)
    monkeypatch.setattr(import_jobs, "get_job", harness.get_job)
    monkeypatch.setattr(datasets_api, "get_dataset_detail", harness.detail)
    monkeypatch.setattr(datasets_api, "get_dataset_capability_report", harness.report)

    async def _run() -> None:
        async with _mcp_session() as session:
            queued = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": False},
            )
            attached_nonwait = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": False},
            )
            waited = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": True, "timeout_s": 10},
            )
            duplicate = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": True},
            )

        queued_payload = _parse_tool_payload(queued)
        assert queued_payload["status"] == "queued"
        assert queued_payload["job_id"] == "job-1"

        attached_payload = _parse_tool_payload(attached_nonwait)
        assert attached_payload["status"] == "queued"
        assert attached_payload["job_id"] == "job-1"

        waited_payload = _parse_tool_payload(waited)
        assert waited_payload["status"] == "success"
        assert waited_payload["job_id"] == "job-1"
        assert harness.enqueue_calls == 1
        assert waited_payload["url"].startswith("http://127.0.0.1:7000/datasets/")
        assert any(v["view"] == "td.proteoforms" for v in waited_payload["views"])

        dup_payload = _parse_tool_payload(duplicate)
        assert dup_payload["status"] == "already_exists"
        assert dup_payload["job_id"] is None
        assert dup_payload["slug"] == waited_payload["slug"]
        assert harness.enqueue_calls == 1

    asyncio.run(_run())


def test_mcp_import_dataset_attaches_to_running_job_and_retries_after_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://127.0.0.1:7000")
    dataset_dir = tmp_path / "run_active"
    dataset_dir.mkdir()
    sample_file = dataset_dir / "sample.mzML"
    sample_file.write_text("<mzML/>", encoding="utf-8")

    fake_plan = ImportPlan(
        shape=DatasetShape.MZML_ONLY,
        spectra_source="mzml_memory",
        need_toppic_multirun_pass=False,
        mzml_files=(sample_file,),
    )
    harness = _FakeImportHarness(dataset_dir)
    slug = mcp_server._slug_for_path(dataset_dir.resolve())
    harness.jobs["running-1"] = import_jobs.ImportJob(
        job_id="running-1",
        status="running",
        message="Importing proteins...",
        dataset_slug=slug,
    )
    harness.poll_counts["running-1"] = 1

    monkeypatch.setattr(mcp_server, "resolve_ingest_root", lambda p: p)
    monkeypatch.setattr(mcp_server, "plan_zip_ingest", lambda _p: fake_plan)
    monkeypatch.setattr(import_jobs, "find_dataset_with_fingerprint", harness.find_dup)
    monkeypatch.setattr(import_jobs, "get_active_job_for_slug", harness.get_active_job)
    monkeypatch.setattr(import_jobs, "enqueue_path_import", harness.enqueue)
    monkeypatch.setattr(import_jobs, "get_job", harness.get_job)
    monkeypatch.setattr(datasets_api, "get_dataset_detail", harness.detail)
    monkeypatch.setattr(datasets_api, "get_dataset_capability_report", harness.report)

    async def _run() -> None:
        async with _mcp_session() as session:
            attached = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": False},
            )
            waited = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": True, "timeout_s": 10},
            )

        attached_payload = _parse_tool_payload(attached)
        assert attached_payload["status"] == "running"
        assert attached_payload["job_id"] == "running-1"
        assert attached_payload["message"] == "Importing proteins..."
        assert harness.enqueue_calls == 0

        waited_payload = _parse_tool_payload(waited)
        assert waited_payload["status"] == "success"
        assert waited_payload["job_id"] == "running-1"
        assert harness.enqueue_calls == 0

        # A failed job is no longer active, so a subsequent import enqueues a fresh retry.
        harness.imported_slugs.clear()
        harness.jobs["running-1"].status = "failed"
        async with _mcp_session() as session:
            retried = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "wait": False},
            )

        retried_payload = _parse_tool_payload(retried)
        assert retried_payload["status"] == "queued"
        assert retried_payload["job_id"] == "job-2"
        assert harness.enqueue_calls == 1

    asyncio.run(_run())


def test_slug_for_path_preserves_unique_hash_suffix_for_long_names() -> None:
    prefix = "a" * 200
    path_a = Path(f"/data/{prefix}-run1")
    path_b = Path(f"/data/{prefix}-run2")
    hyphen_boundary = Path(f"/data/{'a' * 146}-{'b' * 40}")
    symbol_only = Path("/data/---___...")

    slug_a = mcp_server._slug_for_path(path_a)
    slug_b = mcp_server._slug_for_path(path_b)
    slug_hyphen = mcp_server._slug_for_path(hyphen_boundary)
    slug_symbol = mcp_server._slug_for_path(symbol_only)

    for slug in (slug_a, slug_b, slug_hyphen, slug_symbol):
        assert len(slug) <= mcp_server._SLUG_MAX
        assert mcp_server._SLUG_RE.fullmatch(slug)

    assert slug_a != slug_b
    assert slug_a.endswith(f"-{mcp_server.hashlib.sha256(str(path_a).encode('utf-8')).hexdigest()[:12]}")
    assert slug_b.endswith(f"-{mcp_server.hashlib.sha256(str(path_b).encode('utf-8')).hexdigest()[:12]}")
    assert "--" not in slug_hyphen
    assert slug_symbol.startswith("dataset-")


def test_transport_security_settings_brackets_ipv6_hosts_and_origins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings,
        "api_cors_origins",
        "https://[2001:db8::1]:8443,http://viewer.example.com:3000",
    )
    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://[::1]:7000")

    ts = mcp_server._transport_security_settings()
    assert "[2001:db8::1]:*" in ts.allowed_hosts
    assert "[2001:db8::1]" in ts.allowed_hosts
    assert "[::1]:*" in ts.allowed_hosts
    assert "[::1]" in ts.allowed_hosts
    assert "viewer.example.com:*" in ts.allowed_hosts
    assert "viewer.example.com" in ts.allowed_hosts
    assert "2001:db8::1:*" not in ts.allowed_hosts
    assert "2001:db8::1" not in ts.allowed_hosts
    assert "::1:*" not in ts.allowed_hosts
    assert "::1" not in ts.allowed_hosts

    assert "https://[2001:db8::1]:*" in ts.allowed_origins
    assert "https://[2001:db8::1]" in ts.allowed_origins
    assert "http://[::1]:*" in ts.allowed_origins
    assert "http://[::1]" in ts.allowed_origins
    assert "https://2001:db8::1:*" not in ts.allowed_origins
    assert "http://::1:*" not in ts.allowed_origins

    middleware = TransportSecurityMiddleware(ts)
    assert middleware._validate_host("[2001:db8::1]:8443") is True
    assert middleware._validate_host("[2001:db8::1]") is True
    assert middleware._validate_host("[::1]:7000") is True
    assert middleware._validate_host("[::1]") is True
    assert middleware._validate_host("evil.example.com:8443") is False
    assert middleware._validate_origin("https://[2001:db8::1]:8443") is True
    assert middleware._validate_origin("https://[2001:db8::1]") is True
    assert middleware._validate_origin("http://[::1]:7000") is True
    assert middleware._validate_origin("https://evil.example.com") is False


def test_import_jobs_get_active_job_for_slug_maps_row_and_delegates_has_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []
    row_to_return: dict[str, Any] | None = {
        "job_id": "11111111-1111-1111-1111-111111111111",
        "status": "running",
        "stage": "proteins",
        "stage_label": "Importing proteins",
        "stage_detail": None,
        "message": "Importing proteins...",
        "error": None,
        "progress": 42.5,
        "dataset_slug": "histone-td",
        "created_at": None,
        "updated_at": None,
    }

    class _FakeResult:
        def mappings(self) -> _FakeResult:
            return self

        def one_or_none(self) -> dict[str, Any] | None:
            return row_to_return

    class _FakeConn:
        def execute(self, _stmt: Any, params: dict[str, Any]) -> _FakeResult:
            captured.append(params)
            return _FakeResult()

    class _FakeEngine:
        def begin(self) -> Any:
            class _Ctx:
                def __enter__(self) -> _FakeConn:
                    return _FakeConn()

                def __exit__(self, *_exc: object) -> None:
                    return None

            return _Ctx()

    monkeypatch.setattr(import_jobs, "_db_engine", _FakeEngine())

    active = import_jobs.get_active_job_for_slug("histone-td")
    assert active is not None
    assert active.job_id == "11111111-1111-1111-1111-111111111111"
    assert active.status == "running"
    assert active.dataset_slug == "histone-td"
    assert active.progress == 42.5
    assert import_jobs.has_active_job_for_slug("histone-td") is True
    assert captured[-1]["slug"] == "histone-td"
    assert captured[-1]["stale_queued_mins"] == import_jobs.STALE_QUEUED_IMPORT_JOB_MINUTES
    assert captured[-1]["stale_running_mins"] == import_jobs.STALE_RUNNING_IMPORT_JOB_MINUTES

    row_to_return = None
    assert import_jobs.get_active_job_for_slug("histone-td") is None
    assert import_jobs.has_active_job_for_slug("histone-td") is False


@pytest.mark.parametrize(
    ("bad_path", "expected_code"),
    [
        ("", "INVALID_SOURCE_PATH"),
        ("   ", "INVALID_SOURCE_PATH"),
        ("/tmp/bad\x00path", "INVALID_SOURCE_PATH"),
        ("/tmp/a/../etc/passwd", "PATH_TRAVERSAL"),
        ("..\\secret", "PATH_TRAVERSAL"),
        (".", "RELATIVE_PATH_NOT_ALLOWED"),
        ("./relative_dir", "RELATIVE_PATH_NOT_ALLOWED"),
        ("relative/path/to/data", "RELATIVE_PATH_NOT_ALLOWED"),
    ],
)
def test_mcp_import_dataset_rejects_malformed_paths_fail_closed(
    bad_path: str,
    expected_code: str,
) -> None:
    async def _run() -> None:
        async with _mcp_session() as session:
            result = await session.call_tool("import_dataset", {"source_path": bad_path})

        err = _parse_tool_error(result)
        assert err["error_code"] == expected_code

    asyncio.run(_run())


def test_mcp_import_dataset_rejects_nonexistent_and_disallowed_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    missing_dir = tmp_path / "does-not-exist"
    outside_dir = tmp_path / "outside-data-root"
    outside_dir.mkdir()
    symlink_escape = settings.resolved_data_root / "escape-link"
    if not symlink_escape.exists():
        symlink_escape.symlink_to(outside_dir)

    async def _run() -> None:
        async with _mcp_session() as session:
            missing_res = await session.call_tool("import_dataset", {"source_path": str(missing_dir)})

        missing_err = _parse_tool_error(missing_res)
        assert missing_err["error_code"] == "SOURCE_PATH_UNREACHABLE"
        assert "remote host" in missing_err["message"].lower()
        assert "upload" in missing_err["message"].lower()

        monkeypatch.setattr(settings, "import_path_must_be_under_data_root", True)
        async with _mcp_session() as session:
            outside_res = await session.call_tool("import_dataset", {"source_path": str(outside_dir)})
            symlink_res = await session.call_tool("import_dataset", {"source_path": str(symlink_escape)})

        assert _parse_tool_error(outside_res)["error_code"] == "PATH_OUTSIDE_DATA_ROOT"
        assert _parse_tool_error(symlink_res)["error_code"] == "PATH_OUTSIDE_DATA_ROOT"

    try:
        asyncio.run(_run())
    finally:
        symlink_escape.unlink(missing_ok=True)


def test_mcp_get_dataset_link_validates_views_entities_and_unknown_slug(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://127.0.0.1:7000")
    td = _sample_td_dataset()
    bu = _sample_bu_dataset()
    datasets_by_slug = {td.slug: td, bu.slug: bu}

    def fake_detail(slug: str, _session: Any) -> DatasetOut:
        ds = datasets_by_slug.get(slug)
        if ds is None:
            raise HTTPException(404, f"dataset not found: {slug}")
        return ds

    def fake_report(slug: str, _session: Any) -> DatasetCapabilityReport:
        if slug == bu.slug:
            return _sample_bu_report(bu.id)
        if slug == td.slug:
            # Advisory legacy report lacking explicit has_proteoforms still backs TD cutoffs.
            return compile_legacy_capability_report(
                dataset_id=td.id,
                capabilities={"has_spectrum_files": True},
                analysis_mode="TOP_DOWN",
            )
        raise HTTPException(404, f"dataset not found: {slug}")

    monkeypatch.setattr(datasets_api, "get_dataset_detail", fake_detail)
    monkeypatch.setattr(datasets_api, "get_dataset_capability_report", fake_report)

    async def _run() -> None:
        async with _mcp_session() as session:
            td_link = await session.call_tool(
                "get_dataset_link",
                {"slug": "histone-td", "view": "proteoforms", "entity_id": "42"},
            )
            bu_cov = await session.call_tool(
                "get_dataset_link",
                {"slug": "hela-bu", "view": "coverage", "entity_id": "P68431"},
            )
            bu_cov_no_id = await session.call_tool(
                "get_dataset_link",
                {"slug": "hela-bu", "view": "coverage"},
            )
            bu_disabled = await session.call_tool(
                "get_dataset_link",
                {"slug": "hela-bu", "view": "quantification"},
            )
            unknown = await session.call_tool("get_dataset_link", {"slug": "no-such-slug"})
            bad_slug = await session.call_tool("get_dataset_link", {"slug": "../evil"})

        td_payload = _parse_tool_payload(td_link)
        assert td_payload["slug"] == "histone-td"
        assert td_payload["view"] == "td.proteoforms"
        assert td_payload["url"] == "http://127.0.0.1:7000/datasets/histone-td/prsm/proteoforms/42"
        assert "td.proteoforms" in td_payload["available_views"]

        bu_payload = _parse_tool_payload(bu_cov)
        assert bu_payload["view"] == "bu.protein_coverage"
        assert bu_payload["url"] == "http://127.0.0.1:7000/datasets/hela-bu/proteins/P68431"

        assert _parse_tool_error(bu_cov_no_id)["error_code"] == "ENTITY_ID_REQUIRED"
        disabled_err = _parse_tool_error(bu_disabled)
        assert disabled_err["error_code"] == "VIEW_NOT_AVAILABLE"
        assert "bu.proteins" in disabled_err["available_views"]
        assert _parse_tool_error(unknown)["error_code"] == "DATASET_NOT_FOUND"
        assert _parse_tool_error(bad_slug)["error_code"] == "INVALID_SLUG"

    asyncio.run(_run())


class _EmptyRowsResult:
    def mappings(self) -> _EmptyRowsResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return []


class _EmptySession:
    def execute(self, *_args: Any, **_kwargs: Any) -> _EmptyRowsResult:
        return _EmptyRowsResult()

    def get_bind(self) -> Any:
        return None


def test_mcp_import_dataset_rejects_invalid_import_type(tmp_path: Path) -> None:
    dataset_dir = tmp_path / "valid_dir"
    dataset_dir.mkdir()

    async def _run() -> None:
        async with _mcp_session() as session:
            bad = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "import_type": "NOT_A_TYPE"},
            )
            agent_unknown = await session.call_tool(
                "import_dataset",
                {"source_path": str(dataset_dir), "import_type": "AGENT_UNKNOWN"},
            )

        assert _parse_tool_error(bad)["error_code"] == "INVALID_IMPORT_TYPE"
        assert _parse_tool_error(agent_unknown)["error_code"] == "INVALID_IMPORT_TYPE"

    asyncio.run(_run())


def test_existing_health_and_api_routes_remain_intact_across_restarts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "agent_revision_reads_enabled", False)

    def _override_db() -> Any:
        yield _EmptySession()

    app.dependency_overrides[get_db] = _override_db

    async def _run() -> None:
        for _ in range(2):
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
                    health_resp = await client.get("/health")
                    datasets_resp = await client.get("/api/v1/datasets")
                    assert health_resp.status_code == 200
                    assert health_resp.json()["status"] == "ok"
                    assert datasets_resp.status_code == 200
                    assert datasets_resp.json() == []

    try:
        asyncio.run(_run())
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_mcp_opt_in_agent_import_tools_submit_and_poll(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import create_engine

    from app import mcp_agent_import
    from app.agent_import import model_settings
    from app.agent_import.case_service import CaseService
    from app.agent_import.migrations import ensure_agent_import_schema

    db_path = tmp_path / "mcp_agent_cases.db"
    engine = create_engine(f"sqlite:///{db_path}")
    ensure_agent_import_schema(engine)
    service = CaseService(engine=engine)

    src_dir = tmp_path / "custom_results"
    src_dir.mkdir()
    (src_dir / "custom_psms.tsv").write_text("scan\tpep\n1\tPEPTIDE\n", encoding="utf-8")

    monkeypatch.setenv("VIEWER_PUBLIC_BASE_URL", "http://127.0.0.1:18983")
    monkeypatch.setattr(settings, "data_root", tmp_path)
    monkeypatch.setattr(settings, "mcp_agent_import_enabled", True)
    monkeypatch.setattr(settings, "agent_import_enabled", True)
    monkeypatch.setattr(settings, "import_path_must_be_under_data_root", False)
    monkeypatch.setattr(settings, "openai_api_key", None)
    monkeypatch.setattr(settings, "openai_base_url", "")
    monkeypatch.setattr(settings, "openai_model", "")
    monkeypatch.setattr(mcp_agent_import, "get_case_service", lambda: service)

    async def _run() -> None:
        async with _mcp_session() as session:
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            assert names == {
                "viewer_status",
                "list_datasets",
                "import_dataset",
                "get_dataset_link",
                "submit_visualization_request",
                "get_visualization_request",
            }

            # Unconfigured model -> fail-closed with settings_url
            unconf = await session.call_tool("submit_visualization_request", {"source_path": str(src_dir)})
            assert _parse_tool_error(unconf)["error_code"] == "MODEL_NOT_CONFIGURED"

            # Save model settings via UI API logic (0o600, masked key, hot-takes effect without restart)
            saved_cfg = model_settings.save_model_settings(
                base_url="https://open.bohrium.com/openapi/model-gateway/v1",
                model="deepseek-v4.1-flash-1214",
                api_key="cpk_test_secret_12345678",
            )
            assert saved_cfg["configured"] is True
            assert saved_cfg["api_key_masked"] == "cpk...5678"
            assert "cpk_test_secret_12345678" not in json.dumps(saved_cfg)

            status_res = await session.call_tool("viewer_status", {})
            st_payload = _parse_tool_payload(status_res)
            assert st_payload["agent_import_mcp_enabled"] is True
            assert st_payload["model_configured"] is True
            assert isinstance(st_payload["integrated_formats"], list)
            assert len(st_payload["available_view_catalog"]) >= 4

            bad_path = await session.call_tool(
                "submit_visualization_request",
                {"source_path": "relative/path"},
            )
            assert _parse_tool_error(bad_path)["error_code"] == "RELATIVE_PATH_NOT_ALLOWED"

            submitted = await session.call_tool(
                "submit_visualization_request",
                {
                    "source_path": str(src_dir),
                    "goal": "Visualize custom bottom-up PSM table",
                    "data_type": "Bottom-Up",
                    "format_name": "Custom-TSV",
                },
            )
            assert submitted.isError is False
            sub_payload = _parse_tool_payload(submitted)
            req_id = sub_payload["request_id"]
            assert sub_payload["status"] == "CREATED"
            assert sub_payload["mode"] == "agent"
            assert sub_payload["progress_url"] == f"http://127.0.0.1:18983/agent-import-cases/{req_id}"
            assert sub_payload["url"] == sub_payload["progress_url"]

            polled = await session.call_tool("get_visualization_request", {"request_id": req_id})
            assert polled.isError is False
            poll_payload = _parse_tool_payload(polled)
            assert poll_payload["request_id"] == req_id
            assert poll_payload["status"] == "CREATED"
            assert poll_payload["stage"] == "queued"
            assert poll_payload["progress_url"] == sub_payload["progress_url"]
            assert poll_payload["dataset_url"] is None

            missing = await session.call_tool("get_visualization_request", {"request_id": "nonexistent-id"})
            assert _parse_tool_error(missing)["error_code"] == "REQUEST_NOT_FOUND"

            # Simulate an approved recipe in DB and verify live viewer_status + recipe reuse without reconnect
            from sqlalchemy import text as sa_text
            with engine.begin() as conn:
                conn.execute(
                    sa_text(
                        "INSERT INTO agent_import_recipes VALUES "
                        "('recipe-custom-1','Custom-TSV','BOTTOM_UP','BOTTOM_UP',1,'2026-01-01T00:00:00Z')"
                    )
                )
                conn.execute(
                    sa_text(
                        "INSERT INTO agent_import_recipe_versions "
                        "(recipe_id,version,parent_case_id,maintenance_task_id,candidate_json,candidate_sha256,created_at) "
                        "VALUES ('recipe-custom-1',1,:cid,NULL,'{}','sha','2026-01-01T00:00:00Z')"
                    ),
                    {"cid": req_id},
                )

            status_after = _parse_tool_payload(await session.call_tool("viewer_status", {}))
            assert any(fmt["name"] == "Custom-TSV" for fmt in status_after["integrated_formats"])

            src_dir_2 = tmp_path / "custom_results_2"
            src_dir_2.mkdir()
            (src_dir_2 / "custom_psms.tsv").write_text("scan\tpep\n2\tPEPTIDEK\n", encoding="utf-8")
            reused = await session.call_tool(
                "submit_visualization_request",
                {
                    "source_path": str(src_dir_2),
                    "data_type": "bottom_up",
                    "format_name": "Custom-TSV",
                },
            )
            assert reused.isError is False
            reused_payload = _parse_tool_payload(reused)
            assert reused_payload["reused_recipe"] is True
            assert reused_payload["mode"] == "recipe"

            # Verify task_runtime.effective_policy() honors UI-persisted settings with zero OPENAI_* env vars
            from app.agent_import.task_runtime import effective_policy
            policy = effective_policy()
            assert policy["roles"]["research"]["output_limit"] >= 16384
            assert policy["roles"]["implementation"]["output_limit"] >= 16384

    try:
        asyncio.run(_run())
    finally:
        engine.dispose()

