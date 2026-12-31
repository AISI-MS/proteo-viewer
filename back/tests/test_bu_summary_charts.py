"""Tests for PostgreSQL/SQLite-backed Bottom-Up summary charts."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.bu.services.summary_charts_service import get_summary_charts


def test_summary_charts_aggregates_populated_metrics_and_skips_nulls(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'charts.sqlite'}", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE proteins (
                    protein_id INTEGER PRIMARY KEY,
                    dataset_id INTEGER NOT NULL,
                    accession TEXT NOT NULL,
                    is_decoy INTEGER NOT NULL DEFAULT 0,
                    extra_metadata TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE protein_relation_mapping (
                    mapping_id INTEGER PRIMARY KEY,
                    dataset_id INTEGER NOT NULL,
                    protein_id INTEGER NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE identification_matches (
                    match_id INTEGER PRIMARY KEY,
                    dataset_id INTEGER NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER NOT NULL,
                    precursor_charge INTEGER,
                    precursor_mz REAL,
                    retention_time REAL,
                    score REAL,
                    q_value REAL,
                    pep REAL
                )
                """
            )
        )
        conn.execute(text("INSERT INTO proteins VALUES (1, 10, 'P12345', 0, '{}'), (2, 10, 'P67890', 0, '{}')"))
        conn.execute(text("INSERT INTO protein_relation_mapping VALUES (1, 10, 1, 'PEPTIDE', 101), (2, 10, 2, 'PEPTIDE', 102)"))
        conn.execute(
            text(
                """
                INSERT INTO identification_matches VALUES
                (1, 10, 'PEPTIDE', 101, 2, 512.3, 120.0, 25.0, 0.001, NULL),
                (2, 10, 'PEPTIDE', 101, 2, 620.4, 240.0, 38.5, 0.005, NULL),
                (3, 10, 'PEPTIDE', 102, 3, 740.8, 360.0, 44.2, 0.012, NULL)
                """
            )
        )

    with Session(engine) as session:
        result = get_summary_charts(session, {"dataset_id": 10, "slug": "demo-sage"})

    assert result["total_matches"] == 3
    ids = [c["id"] for c in result["charts"]]
    assert ids == ["charge_distribution", "score_distribution", "q_value_distribution", "top_proteins"]
    charge = result["charts"][0]
    assert charge["items"] == [{"label": "+2", "count": 2}, {"label": "+3", "count": 1}]
    assert sum(b["count"] for b in result["charts"][1]["bins"]) == 3
    assert result["charts"][3]["items"][0] == {"label": "P12345", "count": 2}
