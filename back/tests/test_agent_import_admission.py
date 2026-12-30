from __future__ import annotations

from pathlib import Path

import pytest

from app.agent_import.admission import admit_unknown_source_path
from app.agent_import.errors import AgentImportError
from app.core.config import settings


def test_unknown_source_admission_uses_the_shared_metadata_fingerprint(tmp_path: Path) -> None:
    source = tmp_path / "unknown"
    source.mkdir()
    (source / "candidate.zp").write_bytes(b"not-validated-at-admission")

    admitted = admit_unknown_source_path(source)

    assert admitted.source_root == source.resolve()
    assert admitted.file_count == 1
    assert len(admitted.dataset_fingerprint) == 32


def test_mzml_with_unknown_results_is_admitted_for_agent_inspection(tmp_path: Path) -> None:
    source = tmp_path / "unknown-with-spectra"
    source.mkdir()
    (source / "sample.mzML").write_text("<mzML />", encoding="utf-8")
    (source / "vendor-results.tsv").write_text("feature\tintensity\nA\t12\n", encoding="utf-8")

    admitted = admit_unknown_source_path(source)

    assert admitted.source_root == source.resolve()
    assert admitted.file_count == 2


@pytest.mark.parametrize(
    "restricted,allow_external,accepted",
    [(False, False, True), (True, False, False), (True, True, True)],
)
def test_external_agent_source_follows_path_policy(tmp_path, monkeypatch, restricted, allow_external, accepted):
    data = tmp_path / "managed-data"
    data.mkdir()
    source = tmp_path / "external-source"
    source.mkdir()
    (source / "results.tsv").write_text("id\tvalue\n1\t2\n", encoding="utf-8")
    monkeypatch.setattr(settings, "data_root", data)
    monkeypatch.setattr(settings, "import_path_must_be_under_data_root", restricted)
    monkeypatch.setattr(settings, "zp_allowed_source_roots", str(source) if allow_external else "")

    if not accepted:
        with pytest.raises(AgentImportError, match="outside the configured allowed roots"):
            admit_unknown_source_path(source, enforce_policy=True)
    else:
        admitted = admit_unknown_source_path(source, enforce_policy=True)
        assert admitted.source_root == source.resolve()
        assert admitted.file_count == 1


def test_unrestricted_agent_source_still_rejects_credentials(tmp_path, monkeypatch):
    source = tmp_path / "external-source"
    source.mkdir()
    (source / ".env").write_text("synthetic credential fixture", encoding="utf-8")
    monkeypatch.setattr(settings, "import_path_must_be_under_data_root", False)

    with pytest.raises(AgentImportError) as exc:
        admit_unknown_source_path(source, enforce_policy=True)

    assert exc.value.code == "AGENT_SOURCE_SECRET_PATH"
