"""Multi-precursor scans must not turn precursor mass / m/z / charge into 0."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ingest.td.toppic_native_output import (
    build_prsm_document,
    match_peaks,
    parse_msalign,
    parse_prsm_xml,
    resolve_precursor,
    theoretical_by,
)

FIXTURE = Path(__file__).parent / "fixtures" / "toppic_native_multi_precursor"
# Real TopFD 1.8 / TopPIC output (Mit_Old1_T1): PrSM 9 and 10 sit on scans with 2-6 precursors.
MULTI_PRSM_IDS = {9, 10}
SINGLE_PRSM_IDS = {0, 1, 2}


def _documents() -> dict[int, tuple[dict, dict]]:
    entries = parse_prsm_xml(FIXTURE / "toppic" / "fx_ms2_toppic_prsm.xml")
    msalign = parse_msalign(FIXTURE / "topfd" / "fx_ms2.msalign")
    result = {}
    for entry in entries:
        block = msalign[entry["spectrum_scan"]]
        b_ions, y_ions = theoretical_by(entry["proteo_db_seq"], entry["mass_shifts"])
        matched = match_peaks(block["peaks"], b_ions, y_ions, 10.0)
        result[int(entry["prsm_id"])] = (entry, build_prsm_document(entry, block, matched)["prsm"])
    return result


def test_fixture_really_contains_colon_separated_precursors() -> None:
    msalign = parse_msalign(FIXTURE / "topfd" / "fx_ms2.msalign")
    colon = [b for b in msalign.values() if ":" in b["PRECURSOR_MASS"]]
    assert len(colon) >= 2


@pytest.mark.parametrize("prsm_id", sorted(MULTI_PRSM_IDS))
def test_multi_precursor_prsm_has_nonzero_values_matching_xml(prsm_id: int) -> None:
    entry, prsm = _documents()[prsm_id]
    header = prsm["ms"]["ms_header"]
    mass = float(header["precursor_mono_mass"])
    assert mass == pytest.approx(float(entry["ori_prec_mass"]), abs=0.05)
    assert float(header["precursor_mz"]) > 0
    assert int(header["precursor_charge"]) > 0
    # m/z and mass must belong to the same precursor
    assert (mass + int(header["precursor_charge"]) * 1.00728) / int(header["precursor_charge"]) == pytest.approx(
        float(header["precursor_mz"]), abs=0.01
    )
    assert float(prsm["annotated_protein"]["proteoform_mass"]) == pytest.approx(mass)


@pytest.mark.parametrize("prsm_id", sorted(SINGLE_PRSM_IDS))
def test_single_precursor_fields_unchanged(prsm_id: int) -> None:
    """Field-for-field identical to the pre-fix formulas for single-precursor scans."""
    entry, prsm = _documents()[prsm_id]
    block = parse_msalign(FIXTURE / "topfd" / "fx_ms2.msalign")[entry["spectrum_scan"]]
    header = prsm["ms"]["ms_header"]
    assert header["precursor_mono_mass"] == f"{float(block['PRECURSOR_MASS']):.4f}"
    assert header["precursor_mz"] == f"{float(block['PRECURSOR_MZ']):.4f}"
    assert header["precursor_charge"] == block["PRECURSOR_CHARGE"]
    assert header["feature_inte"] == block["PRECURSOR_INTENSITY"]
    assert prsm["annotated_protein"]["proteoform_mass"] == f"{float(block['PRECURSOR_MASS']):.4f}"


def test_picks_precursor_closest_to_xml_mass_and_keeps_position() -> None:
    msalign = {
        "PRECURSOR_MASS": "8971.52:10954.23",
        "PRECURSOR_MZ": "997.84:996.85",
        "PRECURSOR_CHARGE": "9:11",
        "PRECURSOR_INTENSITY": "272308.76:71480.40",
    }
    result = resolve_precursor({"ori_prec_mass": "10954.20"}, msalign)
    assert result == {"mass": "10954.2300", "mz": "996.8500", "charge": "11", "intensity": "71480.40"}


def test_unparseable_msalign_falls_back_to_xml_mass_and_derives_mz() -> None:
    msalign = {"PRECURSOR_MASS": "abc:", "PRECURSOR_MZ": "x:y", "PRECURSOR_CHARGE": "12:12"}
    result = resolve_precursor({"ori_prec_mass": "12000.0"}, msalign)
    assert result["mass"] == "12000.0000"
    assert result["charge"] == "12"
    assert float(result["mz"]) == pytest.approx((12000.0 + 12 * 1.00728) / 12, abs=0.01)


def test_missing_values_are_none_never_zero() -> None:
    result = resolve_precursor({}, {"PRECURSOR_MASS": "bad:worse", "PRECURSOR_MZ": "", "PRECURSOR_CHARGE": ""})
    assert result["mass"] is None and result["mz"] is None and result["charge"] is None
    assert "0" not in {result["mass"], result["mz"], result["charge"]}
