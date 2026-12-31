"""PostgreSQL-backed adaptive summary charts for Bottom-Up datasets (PUBLIC and PREVIEW)."""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.bu.decoy_truth import confirmed_decoy_sql

_CONFIRMED_PROTEIN_DECOY_SQL = confirmed_decoy_sql("p.is_decoy", "p.extra_metadata")
_HISTOGRAM_BINS = 20
_MAX_CHARTS = 4


def _build_histogram_chart(
    session: Session,
    *,
    dataset_id: int,
    column: str,
    chart_id: str,
    title: str,
    x_label: str,
    bins: int = _HISTOGRAM_BINS,
) -> dict[str, Any] | None:
    stats = session.execute(
        text(
            f"""
            SELECT
                count({column}) AS n,
                min({column}) AS lo,
                max({column}) AS hi
            FROM identification_matches
            WHERE dataset_id = :dataset_id
              AND entity_type = 'PEPTIDE'
              AND {column} IS NOT NULL
            """
        ),
        {"dataset_id": dataset_id},
    ).mappings().one()
    n = int(stats["n"] or 0)
    lo = stats["lo"]
    hi = stats["hi"]
    if n < 2 or lo is None or hi is None:
        return None
    lo_f, hi_f = float(lo), float(hi)
    if not (math.isfinite(lo_f) and math.isfinite(hi_f)) or hi_f <= lo_f:
        return None
    width = (hi_f - lo_f) / bins
    rows = session.execute(
        text(
            f"""
            SELECT
                CASE
                    WHEN {column} >= :hi THEN :last_bin
                    ELSE CAST(FLOOR(({column} - :lo) / :width) AS INTEGER)
                END AS bucket,
                count(*) AS cnt
            FROM identification_matches
            WHERE dataset_id = :dataset_id
              AND entity_type = 'PEPTIDE'
              AND {column} IS NOT NULL
            GROUP BY 1
            ORDER BY 1
            """
        ),
        {
            "dataset_id": dataset_id,
            "lo": lo_f,
            "hi": hi_f,
            "width": width,
            "last_bin": bins - 1,
        },
    ).mappings().all()
    counts_by_bucket: dict[int, int] = {}
    for row in rows:
        idx = max(0, min(bins - 1, int(row["bucket"])))
        counts_by_bucket[idx] = counts_by_bucket.get(idx, 0) + int(row["cnt"] or 0)
    bin_items = [
        {
            "start": round(lo_f + i * width, 6),
            "end": round(lo_f + (i + 1) * width, 6),
            "count": counts_by_bucket.get(i, 0),
        }
        for i in range(bins)
    ]
    return {
        "id": chart_id,
        "title": title,
        "subtitle": f"{n:,} PSMs",
        "kind": "histogram",
        "x_label": x_label,
        "y_label": "PSMs",
        "bins": bin_items,
    }


def _charge_chart(session: Session, dataset_id: int) -> dict[str, Any] | None:
    rows = session.execute(
        text(
            """
            SELECT precursor_charge AS charge, count(*) AS cnt
            FROM identification_matches
            WHERE dataset_id = :dataset_id
              AND entity_type = 'PEPTIDE'
              AND precursor_charge IS NOT NULL
            GROUP BY precursor_charge
            ORDER BY precursor_charge
            LIMIT 20
            """
        ),
        {"dataset_id": dataset_id},
    ).mappings().all()
    if not rows:
        return None
    total = sum(int(r["cnt"] or 0) for r in rows)
    return {
        "id": "charge_distribution",
        "title": "Precursor Charge Distribution",
        "subtitle": f"{total:,} PSMs across {len(rows)} charge states",
        "kind": "bar",
        "x_label": "Charge",
        "y_label": "PSMs",
        "items": [{"label": f"+{int(r['charge'])}", "count": int(r["cnt"] or 0)} for r in rows],
    }


def _top_proteins_chart(session: Session, dataset_id: int) -> dict[str, Any] | None:
    bind = session.get_bind()
    is_pg = bind is not None and bind.dialect.name == "postgresql"
    decoy_pred = _CONFIRMED_PROTEIN_DECOY_SQL if is_pg else "COALESCE(p.is_decoy, 0) = 1"
    rows = session.execute(
        text(
            f"""
            SELECT p.accession AS accession, count(DISTINCT im.match_id) AS cnt
            FROM proteins p
            JOIN protein_relation_mapping m
              ON m.dataset_id = p.dataset_id
             AND m.protein_id = p.protein_id
             AND m.entity_type = 'PEPTIDE'
            JOIN identification_matches im
              ON im.dataset_id = m.dataset_id
             AND im.entity_type = 'PEPTIDE'
             AND im.entity_id = m.entity_id
            WHERE p.dataset_id = :dataset_id
              AND NOT ({decoy_pred})
            GROUP BY p.protein_id, p.accession
            ORDER BY cnt DESC, p.accession ASC
            LIMIT 12
            """
        ),
        {"dataset_id": dataset_id},
    ).mappings().all()
    if not rows:
        return None
    return {
        "id": "top_proteins",
        "title": "Top Proteins by PSM Count",
        "subtitle": f"Top {len(rows)} non-decoy proteins",
        "kind": "bar",
        "x_label": "Protein Accession",
        "y_label": "PSMs",
        "items": [{"label": str(r["accession"]), "count": int(r["cnt"] or 0)} for r in rows],
    }


def get_summary_charts(session: Session, dataset: dict[str, Any]) -> dict[str, Any]:
    """Compute up to 4 adaptive PostgreSQL-backed summary charts for a BU dataset."""
    dataset_id = int(dataset["dataset_id"])
    total_matches = int(
        session.execute(
            text(
                """
                SELECT count(*)
                FROM identification_matches
                WHERE dataset_id = :dataset_id AND entity_type = 'PEPTIDE'
                """
            ),
            {"dataset_id": dataset_id},
        ).scalar()
        or 0
    )
    charts: list[dict[str, Any]] = []

    charge = _charge_chart(session, dataset_id)
    if charge is not None:
        charts.append(charge)

    score = _build_histogram_chart(
        session,
        dataset_id=dataset_id,
        column="score",
        chart_id="score_distribution",
        title="Identification Score Distribution",
        x_label="Score",
    )
    if score is not None:
        charts.append(score)

    qval = _build_histogram_chart(
        session,
        dataset_id=dataset_id,
        column="q_value",
        chart_id="q_value_distribution",
        title="Q-value Distribution",
        x_label="Q-value",
    )
    if qval is not None:
        charts.append(qval)
    else:
        pep = _build_histogram_chart(
            session,
            dataset_id=dataset_id,
            column="pep",
            chart_id="pep_distribution",
            title="Posterior Error Probability (PEP)",
            x_label="PEP",
        )
        if pep is not None:
            charts.append(pep)

    top_prot = _top_proteins_chart(session, dataset_id)
    if top_prot is not None and len(charts) < _MAX_CHARTS:
        charts.append(top_prot)

    if len(charts) < _MAX_CHARTS:
        mz_hist = _build_histogram_chart(
            session,
            dataset_id=dataset_id,
            column="precursor_mz",
            chart_id="precursor_mz_distribution",
            title="Precursor m/z Distribution",
            x_label="Precursor m/z",
        )
        if mz_hist is not None:
            charts.append(mz_hist)

    if len(charts) < _MAX_CHARTS:
        rt_hist = _build_histogram_chart(
            session,
            dataset_id=dataset_id,
            column="retention_time",
            chart_id="rt_distribution",
            title="Retention Time Distribution",
            x_label="Retention Time (s)",
        )
        if rt_hist is not None:
            charts.append(rt_hist)

    return {
        "dataset_id": dataset_id,
        "slug": str(dataset["slug"]),
        "total_matches": total_matches,
        "charts": charts[:_MAX_CHARTS],
    }
