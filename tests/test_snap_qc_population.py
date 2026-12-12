"""Tests for the SNAP QC public-use-file loader.

The parsing tests write a small, schema-true CSV (real QC column names,
hand-built rows with internally consistent SNAP arithmetic) so they never touch
the real 92 MB file. Most download tests stub ``requests`` through
``sys.modules``, mirroring the population loader tests' fake-``huggingface_hub``
pattern. The transport tests run the real ``requests`` library over a fake
transport adapter, so they check its streaming and redirect handling with no
socket. One env-gated live test exercises the real FY2024 file.
"""

import contextlib
import csv
import dataclasses
import errno
import hashlib
import io
import os
import shlex
import stat
import subprocess
import sys
import threading
import time
import traceback
import types
import zipfile
from pathlib import Path

import pytest

from axiom_oracles.populations import snap_qc
from axiom_oracles.populations.snap_qc import (
    DATA_DIR_ENV_VAR,
    EARNED_INCOME_SOURCES,
    EXCLUSION_MFIP,
    EXCLUSION_MISSING_BENEFIT,
    EXCLUSION_MISSING_SIZE,
    EXCLUSION_SSI_CAP,
    UNEARNED_INCOME_SOURCES,
    QcCsvExtraction,
    QcCsvSource,
    QcCsvVerificationError,
    QcExclusionLog,
    SNAP_QC_PINS,
    QcMember,
    SnapQcPin,
    UtilityTier,
    _download_qc_csv,
    _member_income_field_names,
    _utility_tier_from_sua1,
    fetch_pinned_puf,
    fetch_pinned_puf_extraction,
    load_qc_units,
    qc_csv_path,
    qc_csv_sha256,
    require_csv_pin,
)

try:
    import fcntl
except ImportError:  # native Windows
    fcntl = None

_needs_flock = pytest.mark.skipif(fcntl is None, reason="needs fcntl.flock")


@pytest.fixture
def trust_csv(monkeypatch):
    """Return a function that points the FY2024 pin's csv_sha256 at a file's bytes.

    The synthetic fixture CSVs differ from the real posting, so a test that
    loads one first records its hash as the pin's csv_sha256. The url, zip
    sha256 and archive member stay as the real pin has them.
    """
    real = SNAP_QC_PINS[2024]

    def pin(path: Path) -> Path:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        monkeypatch.setitem(
            SNAP_QC_PINS, 2024, dataclasses.replace(real, csv_sha256=digest)
        )
        return path

    return pin


def _exploding_get(*args, **kwargs):  # pragma: no cover - must not run
    raise AssertionError("the loader must not download in this test")


# Real QC column names the fixture populates; every other column defaults to
# "." (missing) via the DictWriter restval below.
_PERSON_COLUMNS = [
    "AGE",
    "FSAFIL",
    "DIS",
    "DIS64_",
    "WAGES",
    "SOCSEC",
    "SSI",
    "TANF",
    "GA",
    "CSUPRT",
]
_FIXTURE_COLUMNS = [
    "STATE",
    "YRMONTH",
    "CERTHHSZ",
    "MN_FIP",
    "SSI_CAP",
    "RENT",
    "SUA1",
    "SUA2",
    "UTIL",
    "FSMEDEXP",
    "FSDEPDED",
    "FSCSEXP",
    "LIQRESOR",
    "CAT_ELIG",
    "HOMEDED",
    "HWGT",
    "FSEARN",
    "FSUNEARN",
    "FSGRINC",
    "FSNETINC",
    "FSSTDDED",
    "FSERNDED",
    "FSMEDDED",
    "FSCSDED",
    "FSSLTDED",
    "FSBEN",
    "MINIMUM_BEN",
    "FSMINBEN",
    "GROSSCRN",
    "NETSCRN",
    "FSGRTEST",
    "FSNETEST",
    "STATUS",
    "AMTERR",
    "FSNELDER",
    "FSNDIS",
] + [f"{prefix}{i}" for i in (1, 2) for prefix in _PERSON_COLUMNS]


# Row 0: Colorado 1-person elderly unit, $971 Social Security + SSI, HCSUA
# utilities, zero net income, one-person max allotment. Mirrors a real FY2024
# CO record; the $874 shelter deduction is the *uncapped* excess shelter
# deduction elderly/disabled units receive (FSSLTDED, not the reported SHELDED).
_ROW_ELDERLY_MAX_ALLOTMENT = {
    "STATE": "8",
    "YRMONTH": "202401",
    "CERTHHSZ": "1",
    "MN_FIP": "0",
    "SSI_CAP": "0",
    "AGE1": "66",
    "FSAFIL1": "1",
    "DIS1": "0",
    "SOCSEC1": "700",
    "SSI1": "271",
    "RENT": "700",
    "SUA1": "4",
    "SUA2": "1",
    "UTIL": "560",
    "FSMEDEXP": "0",
    "FSDEPDED": "0",
    "FSCSEXP": "0",
    "LIQRESOR": "0",
    "CAT_ELIG": "1",
    "HOMEDED": "1",
    "HWGT": "1000.5",
    "FSEARN": "0",
    "FSUNEARN": "971",
    "FSGRINC": "971",
    "FSNETINC": "0",
    "FSSTDDED": "198",
    "FSERNDED": "0",
    "FSMEDDED": "0",
    "FSCSDED": "0",
    "FSSLTDED": "874",
    "FSBEN": "291",
    "MINIMUM_BEN": "23",
    "FSMINBEN": "0",
    "GROSSCRN": "1580",
    "NETSCRN": "1215",
    "FSGRTEST": "1",
    "FSNETEST": "1",
    "STATUS": "1",
    "AMTERR": "0",
}

# Row 1: Colorado 2-person unit, one $1,000-wage earner receiving $100 child
# support, a child receiving $100 TANF; limited (LUA) utilities; homeless
# applying actual shelter. Hand arithmetic: earned deduction 20% x 1000 = 200,
# standard 198, capped excess shelter 672 -> net 130, 2-person max 535 minus
# round(0.3 x 130)=39 -> benefit 496.
_ROW_EARNER_SHELTER = {
    "STATE": "8",
    "YRMONTH": "202402",
    "CERTHHSZ": "2",
    "MN_FIP": "0",
    "SSI_CAP": "0",
    "AGE1": "40",
    "FSAFIL1": "1",
    "DIS1": "0",
    "WAGES1": "1000",
    "CSUPRT1": "100",
    "AGE2": "10",
    "FSAFIL2": "1",
    "DIS2": "0",
    "TANF2": "100",
    "RENT": "800",
    "SUA1": "5",
    "SUA2": "1",
    "UTIL": "356",
    "FSMEDEXP": "0",
    "FSDEPDED": "0",
    "FSCSEXP": "0",
    "LIQRESOR": "150",
    "CAT_ELIG": "0",
    "HOMEDED": "4",
    "HWGT": "750.0",
    "FSEARN": "1000",
    "FSUNEARN": "200",
    "FSGRINC": "1200",
    "FSNETINC": "130",
    "FSSTDDED": "198",
    "FSERNDED": "200",
    "FSMEDDED": "0",
    "FSCSDED": "0",
    "FSSLTDED": "672",
    "FSBEN": "496",
    "MINIMUM_BEN": "23",
    "FSMINBEN": "0",
    "GROSSCRN": "2137",
    "NETSCRN": "1644",
    "FSGRTEST": "1",
    "FSNETEST": "1",
    "STATUS": "2",
    "AMTERR": "25",
}

# Row 2: Minnesota MFIP unit — excluded (separate benefit procedure).
_ROW_MFIP_EXCLUDED = {
    "STATE": "27",
    "YRMONTH": "202401",
    "CERTHHSZ": "3",
    "MN_FIP": "1",
    "SSI_CAP": "0",
    "AGE1": "35",
    "FSAFIL1": "1",
    "TANF1": "500",
    "RENT": "900",
    "SUA1": "4",
    "SUA2": "1",
    "CAT_ELIG": "1",
    "HOMEDED": "1",
    "HWGT": "600.0",
    "FSBEN": "740",
    "STATUS": "1",
}

# Row 3: Colorado elderly unit with every deduction nonzero — pins the
# FSMEDDED/FSDEPDED/FSCSDED column mapping (a column swap cannot hide behind
# zeros) and a telephone-standard UTIL.
_ROW_DEDUCTIONS = {
    "STATE": "8",
    "YRMONTH": "202403",
    "CERTHHSZ": "1",
    "MN_FIP": "0",
    "SSI_CAP": "0",
    "AGE1": "70",
    "FSAFIL1": "1",
    "DIS1": "0",
    "SOCSEC1": "900",
    "RENT": "600",
    "SUA1": "6",
    "SUA2": "1",
    "UTIL": "91",
    "FSMEDEXP": "130",
    "FSDEPDED": "120",
    "FSCSEXP": "90",
    "LIQRESOR": "0",
    "CAT_ELIG": "1",
    "HOMEDED": "1",
    "HWGT": "500.0",
    "FSEARN": "0",
    "FSUNEARN": "900",
    "FSGRINC": "900",
    "FSNETINC": "0",
    "FSSTDDED": "198",
    "FSERNDED": "0",
    "FSMEDDED": "130",
    "FSCSDED": "90",
    "FSSLTDED": "691",
    "FSBEN": "291",
    "MINIMUM_BEN": "23",
    "FSMINBEN": "0",
    "GROSSCRN": "1580",
    "NETSCRN": "1215",
    "FSGRTEST": "1",
    "FSNETEST": "1",
    "STATUS": "1",
    "AMTERR": "0",
}

# Row 4: Colorado unit receiving the standard homeless shelter deduction
# (HOMEDED = 3): FSSLTDED is zeroed by construction and the telephone
# standard rides in FSSLTEXP, not the excess-shelter path.
_ROW_HOMELESS_CLAIMED = {
    "STATE": "8",
    "YRMONTH": "202404",
    "CERTHHSZ": "1",
    "MN_FIP": "0",
    "SSI_CAP": "0",
    "AGE1": "45",
    "FSAFIL1": "1",
    "DIS1": "1",
    "SSI1": "629",
    "SUA1": "6",
    "SUA2": "1",
    "UTIL": "91",
    "FSMEDEXP": "0",
    "FSDEPDED": "0",
    "FSCSEXP": "0",
    "LIQRESOR": "0",
    "CAT_ELIG": "1",
    "HOMEDED": "3",
    "HWGT": "400.0",
    "FSEARN": "0",
    "FSUNEARN": "629",
    "FSGRINC": "629",
    "FSNETINC": "251",
    "FSSTDDED": "198",
    "FSERNDED": "0",
    "FSMEDDED": "0",
    "FSCSDED": "0",
    "FSSLTDED": "0",
    "FSBEN": "215",
    "MINIMUM_BEN": "23",
    "FSMINBEN": "0",
    "GROSSCRN": "1580",
    "NETSCRN": "1215",
    "FSGRTEST": "1",
    "FSNETEST": "1",
    "STATUS": "1",
    "AMTERR": "0",
}

_FIXTURE_ROWS = [
    _ROW_ELDERLY_MAX_ALLOTMENT,
    _ROW_EARNER_SHELTER,
    _ROW_MFIP_EXCLUDED,
    _ROW_DEDUCTIONS,
    _ROW_HOMELESS_CLAIMED,
]


def _fixture_csv_text_for_rows(rows) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_FIXTURE_COLUMNS, restval=".")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def _fixture_csv_text() -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_FIXTURE_COLUMNS, restval=".")
    writer.writeheader()
    for row in _FIXTURE_ROWS:
        writer.writerow(row)
    return buffer.getvalue()


def _write_fixture(directory: Path, fiscal_year: int = 2024) -> Path:
    path = directory / f"qc_pub_fy{fiscal_year}.csv"
    path.write_text(_fixture_csv_text(), encoding="utf-8")
    return path


class _FakeResponse:
    status_code = 200

    def __init__(self, content: bytes):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        return None

    def raise_for_status(self) -> None:
        return None


def _install_fake_requests(monkeypatch, *, on_get):
    """Stub ``requests`` with a ``get`` that passes ``on_get`` its arguments.

    ``on_get`` gets the URL, headers and timeout. The loader streams its GET
    so it has the status before it reads the body, and the stub fails any GET
    that does not stream.
    """

    def get(url, *, headers, timeout, stream=False):
        assert stream is True, "the loader must stream its GET"
        return on_get(url, headers=headers, timeout=timeout)

    stub = types.ModuleType("requests")
    stub.get = get
    stub.HTTPError = _FakeHTTPError
    monkeypatch.setitem(sys.modules, "requests", stub)


def _zip_bytes(csv_text: str, *, member: str = "qc_pub_fy2024.csv") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member, csv_text)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_elderly_max_allotment_unit_maps_every_field(tmp_path, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))
    units, _ = load_qc_units(2024, data_dir=tmp_path)

    unit = next(u for u in units if u.certified_size == 1)
    assert unit.case_id == "2024-202401-0"
    assert unit.fiscal_year == 2024
    assert unit.yrmonth == 202401
    assert unit.state_fips == 8
    assert unit.utility_tier is UtilityTier.HEATING_COOLING
    assert unit.shelter_expense == 700.0
    assert unit.homeless is False
    assert unit.categorically_eligible is True
    assert unit.liquid_resources == 0.0
    assert unit.weight == 1000.5

    # Single elderly member: age >= 60 alone sets elderly_or_disabled.
    assert len(unit.members) == 1
    member = unit.members[0]
    assert member.index == 1
    assert member.age == 66
    assert member.elderly_or_disabled is True
    assert member.social_security == 700.0
    assert member.ssi == 271.0
    assert member.earned_income() == 0.0
    assert member.unearned_income() == 971.0
    assert unit.earned_income() == 0.0
    assert unit.unearned_income() == 971.0

    expected = unit.expected
    assert expected.benefit == 291.0
    assert expected.gross_income == 971.0
    assert expected.net_income == 0.0
    assert expected.standard_deduction == 198.0
    assert expected.earned_income_deduction == 0.0
    # shelter_deduction is FSSLTDED (final, uncapped for elderly), not SHELDED.
    assert expected.shelter_deduction == 874.0
    assert expected.minimum_benefit == 23.0
    assert expected.received_minimum_benefit is False
    assert expected.gross_screen == 1580.0
    assert expected.net_screen == 1215.0
    assert expected.passes_gross_test is True
    assert expected.passes_net_test is True
    assert expected.status == 1
    assert expected.error_amount == 0.0

    # The full source row is retained for disposition evidence.
    assert unit.raw["FSBEN"] == "291"
    assert unit.raw["SUA1"] == "4"


def test_earner_shelter_unit_splits_income_across_members(tmp_path, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))
    units, _ = load_qc_units(2024, data_dir=tmp_path)

    unit = next(u for u in units if u.certified_size == 2)
    assert unit.case_id == "2024-202402-1"
    assert unit.utility_tier is UtilityTier.LIMITED
    assert unit.shelter_expense == 800.0
    assert unit.homeless is True  # HOMEDED = 4 (homeless, actual shelter)
    assert unit.categorically_eligible is False
    assert unit.liquid_resources == 150.0

    assert len(unit.members) == 2
    earner = unit.members[0]
    assert earner.age == 40
    assert earner.wages == 1000.0
    assert earner.child_support == 100.0
    assert earner.earned_income() == 1000.0
    assert earner.unearned_income() == 100.0
    assert earner.elderly_or_disabled is False

    child = unit.members[1]
    assert child.age == 10
    assert child.tanf == 100.0
    assert child.earned_income() == 0.0
    assert child.unearned_income() == 100.0
    assert child.elderly_or_disabled is False

    assert unit.earned_income() == 1000.0
    assert unit.unearned_income() == 200.0

    expected = unit.expected
    assert expected.benefit == 496.0
    assert expected.gross_income == 1200.0
    assert expected.net_income == 130.0
    assert expected.earned_income_deduction == 200.0
    assert expected.shelter_deduction == 672.0
    assert expected.status == 2
    assert expected.error_amount == 25.0


def test_missing_income_cells_parse_to_zero_not_none(tmp_path, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))
    units, _ = load_qc_units(2024, data_dir=tmp_path)
    member = next(u for u in units if u.certified_size == 1).members[0]
    # Wages were "." for this member; a missing per-source cell means $0.
    assert member.wages == 0.0
    assert member.tanf == 0.0


def test_mfip_units_are_excluded_and_counted(tmp_path, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))
    units, log = load_qc_units(2024, data_dir=tmp_path)

    assert {u.certified_size for u in units} == {1, 2}
    assert log.total_loaded == 4
    assert log.counts[EXCLUSION_MFIP] == 1
    assert log.total_excluded == 1
    # Every scanned row is accounted for exactly once.
    assert log.total_loaded + log.total_excluded == len(_FIXTURE_ROWS)


def test_include_special_programs_keeps_mfip_units(tmp_path, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))
    units, log = load_qc_units(
        2024, data_dir=tmp_path, include_special_programs=True
    )
    assert len(units) == 5
    assert log.total_excluded == 0
    assert 3 in {u.certified_size for u in units}


def test_nyscap_units_are_kept_and_other_ssi_cap_codes_excluded(
    tmp_path, trust_csv
) -> None:
    # NYSCAP (SSI_CAP = 4) follows the regular SNAP benefit determination
    # ("went through the standard editing process that non-SSI-CAP households
    # undergo" — FY2024 tech doc), so it is replayable; every other nonzero
    # code uses a separate benefit procedure and stays excluded.
    import csv as _csv
    import io as _io

    rows = []
    for ssi_cap in ("0", "1", "2", "3", "4"):
        row = dict(_ROW_ELDERLY_MAX_ALLOTMENT)
        row["SSI_CAP"] = ssi_cap
        row["STATE"] = "36"
        rows.append(row)
    buffer = _io.StringIO()
    writer = _csv.DictWriter(buffer, fieldnames=_FIXTURE_COLUMNS, restval=".")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    (tmp_path / "qc_pub_fy2024.csv").write_text(buffer.getvalue(), encoding="utf-8")
    trust_csv(tmp_path / "qc_pub_fy2024.csv")

    units, log = load_qc_units(2024, data_dir=tmp_path)
    assert log.total_loaded == 2  # SSI_CAP 0 and 4
    assert log.counts[EXCLUSION_SSI_CAP] == 3  # codes 1, 2, 3
    raw_codes = {unit.raw["SSI_CAP"] for unit in units}
    assert raw_codes == {"0", "4"}


def test_state_filter_scopes_without_counting_out_of_scope_rows(
    tmp_path, trust_csv
) -> None:
    trust_csv(_write_fixture(tmp_path))
    co_units, co_log = load_qc_units(2024, data_dir=tmp_path, state_fips=8)
    # Only the two Colorado rows are in scope; the Minnesota MFIP row is neither
    # loaded nor counted as an exclusion (it is out of scope).
    assert len(co_units) == 4
    assert co_log.total_loaded == 4
    assert co_log.total_excluded == 0


def test_month_filter_selects_a_single_sample_month(tmp_path, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))
    units, _ = load_qc_units(2024, data_dir=tmp_path, months=202402)
    assert [u.yrmonth for u in units] == [202402]


# ---------------------------------------------------------------------------
# Utility tier mapping
# ---------------------------------------------------------------------------


def test_sua1_maps_to_the_documented_utility_tiers() -> None:
    assert _utility_tier_from_sua1(1) is UtilityTier.NONE
    assert _utility_tier_from_sua1(3) is UtilityTier.HEATING_COOLING
    assert _utility_tier_from_sua1(4) is UtilityTier.HEATING_COOLING
    assert _utility_tier_from_sua1(8) is UtilityTier.HEATING_COOLING
    assert _utility_tier_from_sua1(5) is UtilityTier.LIMITED
    assert _utility_tier_from_sua1(6) is UtilityTier.TELEPHONE
    assert _utility_tier_from_sua1(7) is UtilityTier.ONE_UTILITY
    # Actual-expenses (2) and other (9) carry no standard allowance; missing
    # SUA1 (MFIP/SSI-CAP, excluded) also falls to none.
    assert _utility_tier_from_sua1(2) is UtilityTier.NONE
    assert _utility_tier_from_sua1(9) is UtilityTier.NONE
    assert _utility_tier_from_sua1(None) is UtilityTier.NONE


# ---------------------------------------------------------------------------
# Income source helpers
# ---------------------------------------------------------------------------


def test_member_income_fields_match_the_source_maps() -> None:
    # Guards against the declared QcMember float fields drifting away from the
    # earned/unearned source maps that drive parsing and the helpers.
    assert _member_income_field_names() == (
        set(EARNED_INCOME_SOURCES) | set(UNEARNED_INCOME_SOURCES)
    )
    assert len(EARNED_INCOME_SOURCES) == 4
    assert len(UNEARNED_INCOME_SOURCES) == 30


def test_earned_and_unearned_helpers_sum_the_right_subsets() -> None:
    member = QcMember(
        index=1,
        age=45,
        elderly_or_disabled=False,
        wages=800.0,
        self_employment=200.0,
        social_security=300.0,
        ssi=50.0,
        tanf=25.0,
    )
    assert member.earned_income() == 1000.0
    assert member.unearned_income() == 375.0


# ---------------------------------------------------------------------------
# Pins, download, verification, short-circuit
# ---------------------------------------------------------------------------


def test_unpinned_fiscal_year_is_refused_with_no_escape_hatch(tmp_path) -> None:
    _write_fixture(tmp_path, fiscal_year=2099)
    # Even with a readable file on disk, an unpinned year must not load.
    with pytest.raises(ValueError, match="No SNAP QC pin for fiscal year 2099") as excinfo:
        load_qc_units(2099, data_dir=tmp_path)
    # FY2023 has a ZIP pin and no CSV hash, so the message calls no year loadable.
    assert "Years with ZIP pins: [2023, 2024]" in str(excinfo.value)
    assert "Loadable" not in str(excinfo.value)


def test_download_names_axiom_and_verifies_hash(tmp_path, monkeypatch) -> None:
    csv_text = _fixture_csv_text()
    payload = _zip_bytes(csv_text)
    pin = SnapQcPin(
        fiscal_year=2024,
        url="https://snapqcdata.net/sites/default/files/2026-05/qcfy2024_csv.zip",
        sha256=hashlib.sha256(payload).hexdigest(),
        archive_member="qc_pub_fy2024.csv",
        csv_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest(),
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    captured: dict[str, object] = {}

    def fake_get(url, *, headers, timeout):
        captured.update(url=url, headers=headers, timeout=timeout)
        return _FakeResponse(payload)

    _install_fake_requests(monkeypatch, on_get=fake_get)
    path = _download_qc_csv(pin, tmp_path)

    assert path == tmp_path / "qc_pub_fy2024.csv"
    # The extracted CSV is byte-identical to the archived member and is loadable.
    assert path.read_bytes() == csv_text.encode("utf-8")
    downloaded_units, _ = load_qc_units(2024, data_dir=tmp_path)
    assert len(downloaded_units) == 4

    assert captured["url"] == pin.url
    headers = captured["headers"]
    # The download names the project and poses as no browser.
    assert headers == {"User-Agent": snap_qc.DOWNLOAD_USER_AGENT}
    assert headers["User-Agent"].startswith("axiom-oracles-snap-qc/")
    assert "axiom.org" in headers["User-Agent"]
    assert "Mozilla" not in headers["User-Agent"]


def test_download_raises_on_sha256_mismatch(tmp_path, monkeypatch) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = SnapQcPin(
        fiscal_year=2024,
        url="https://snapqcdata.net/qcfy2024_csv.zip",
        sha256="0" * 64,
        archive_member="qc_pub_fy2024.csv",
    )

    def fake_get(url, *, headers, timeout):
        return _FakeResponse(payload)

    _install_fake_requests(monkeypatch, on_get=fake_get)
    with pytest.raises(RuntimeError, match="failed its sha256 check"):
        _download_qc_csv(pin, tmp_path)


class _StatusResponse:
    """A response from ``url`` with an HTTP status whose ``raise_for_status`` raises."""

    def __init__(self, status_code: int, url: str):
        self.status_code = status_code
        self.url = url
        self.content = b""
        # No redirect led here, so the history is empty, as in requests.
        self.history = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        return None

    def raise_for_status(self) -> None:
        raise _FakeHTTPError(self.status_code)


class _FakeHTTPError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _csv_pinned(csv_text: str) -> SnapQcPin:
    """A FY2024 pin for a zip of ``csv_text`` that records the CSV's sha256 too.

    It zips the text itself, so it suits a test whose download is refused; a
    test that serves zip bytes pins those bytes.
    """
    return dataclasses.replace(
        _pin_for_payload(_zip_bytes(csv_text)),
        csv_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest(),
    )


def _assert_nothing_kept(*directories: Path) -> None:
    for directory in directories:
        assert not directory.exists() or list(directory.iterdir()) == []


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refused_download_stops_without_keeping_or_extracting(
    tmp_path, monkeypatch, status
) -> None:
    pin = _csv_pinned(_fixture_csv_text())
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    calls: list[dict[str, str]] = []

    def refusing_get(url, *, headers, timeout):
        calls.append(dict(headers))
        return _StatusResponse(status, url)

    _install_fake_requests(monkeypatch, on_get=refusing_get)
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        fetch_pinned_puf(2024, data_dir, archive_dir=archive_dir)

    # One requests.get call, under the project's own name, and no retry under
    # another.
    assert calls == [{"User-Agent": snap_qc.DOWNLOAD_USER_AGENT}]
    assert excinfo.value.status == status
    assert excinfo.value.url == pin.url
    assert excinfo.value.response_url == pin.url
    message = str(excinfo.value)
    assert f"snapqcdata.net refused the FY2024 download of {pin.url}" in message
    assert f"HTTP {status}" in message
    assert snap_qc.DOWNLOAD_USER_AGENT in message
    assert f"ARCHIVE/{pin.sha256}.zip" in message
    assert (
        "fetch-puf --fiscal-year 2024 --archive-dir ARCHIVE --data-dir=DIR" in message
    )
    # A year whose pin records csv_sha256 loads from fetch-puf's DIR, or from
    # any directory that holds the pinned CSV.
    assert f"Then pass DIR as data_dir or set {DATA_DIR_ENV_VAR} to it." in message
    assert f"qc_pub_fy2024.csv whose sha256 is {pin.csv_sha256}" in message
    assert "Mozilla" not in message
    _assert_nothing_kept(archive_dir, data_dir)


def test_a_refusal_for_a_year_without_a_csv_hash_names_only_the_archive_remedy(
    tmp_path, monkeypatch
) -> None:
    # FY2023's pin records no csv_sha256, so require_csv_pin refuses the year
    # before the loader looks in any directory, and a CSV directory cannot
    # help. fetch-puf with a stored zip can: it extracts the CSV and prints its
    # sha256.
    pin = SNAP_QC_PINS[2023]
    assert pin.csv_sha256 is None
    calls: list[str] = []

    def refusing_get(url, *, headers, timeout):
        calls.append(url)
        return _StatusResponse(403, url)

    _install_fake_requests(monkeypatch, on_get=refusing_get)
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        fetch_pinned_puf(2023, data_dir, archive_dir=archive_dir)

    assert calls == [pin.url]
    assert excinfo.value.status == 403
    message = str(excinfo.value)
    assert f"ARCHIVE/{pin.sha256}.zip" in message
    assert (
        "fetch-puf --fiscal-year 2023 --archive-dir ARCHIVE --data-dir=DIR" in message
    )
    assert "extracts qc_pub_fy2023.csv into DIR" in message
    assert "prints the CSV's sha256" in message
    assert "records no csv_sha256 for FY2023" in message
    assert DATA_DIR_ENV_VAR not in message
    assert "data_dir" not in message
    with pytest.raises(QcCsvVerificationError, match="no csv_sha256 for FY2023"):
        require_csv_pin(2023)
    _assert_nothing_kept(archive_dir, data_dir)


@_needs_flock
def test_a_refused_lazy_load_keeps_nothing_and_releases_the_cache_lock(
    tmp_path, monkeypatch
) -> None:
    pin = _csv_pinned(_fixture_csv_text())
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    cache = tmp_path / "cache"
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    monkeypatch.delenv(DATA_DIR_ENV_VAR, raising=False)
    calls: list[str] = []

    def refusing_get(url, *, headers, timeout):
        calls.append(url)
        return _StatusResponse(403, url)

    _install_fake_requests(monkeypatch, on_get=refusing_get)
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        load_qc_units(2024)

    assert excinfo.value.status == 403
    assert calls == [pin.url]
    # The lock file stays beside the CSV name, and nothing else was written.
    lock = cache / ".qc_pub_fy2024.csv.lock"
    assert sorted(path.name for path in cache.iterdir()) == [lock.name]
    # The loader released the lock: another open file takes it at once.
    fd = os.open(lock, os.O_WRONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def test_a_missing_posting_is_not_reported_as_a_refusal(tmp_path, monkeypatch) -> None:
    pin = _pin_for_payload(_zip_bytes(_fixture_csv_text()))

    def missing_get(url, *, headers, timeout):
        return _StatusResponse(404, url)

    _install_fake_requests(monkeypatch, on_get=missing_get)
    with pytest.raises(_FakeHTTPError) as excinfo:
        _download_qc_csv(pin, tmp_path)
    assert excinfo.value.status_code == 404
    assert list(tmp_path.iterdir()) == []


class _TransportBody(io.BytesIO):
    """A response body for the fake transport that counts its reads.

    With ``error`` set, every read raises it, as a body read does when the
    connection breaks off mid-body.
    """

    def __init__(self, data: bytes = b"", *, error: BaseException | None = None):
        super().__init__(data)
        self.error = error
        self.reads = 0

    def read(self, size=-1, **kwargs):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return super().read(size)


def _install_fake_transport(monkeypatch, answers):
    """Run the real ``requests`` library over a fake transport; return what it sends.

    ``answers`` maps a URL to its ``(status, headers, body)`` answer. The
    transport records every prepared request it gets, one per redirect hop,
    and the ``stream`` argument ``requests`` passed with it, and returns the
    two lists. It raises KeyError for a URL it does not know. Sessions run with
    ``trust_env`` off, so ``requests`` reads no proxy settings, netrc file or
    CA bundle from the environment, and no request leaves the process.
    ``requests`` is a declared dependency, so these tests import it rather
    than skip without it.
    """
    import requests
    from requests.adapters import HTTPAdapter
    from requests.structures import CaseInsensitiveDict

    sent = []
    streams = []

    def send(adapter, request, **kwargs):
        sent.append(request)
        streams.append(kwargs.get("stream"))
        status, headers, body = answers[request.url]
        response = requests.Response()
        response.status_code = status
        response.headers = CaseInsensitiveDict(headers)
        response.raw = body
        response.url = request.url
        response.request = request
        response.connection = adapter
        return response

    real_init = requests.Session.__init__

    def init(session):
        real_init(session)
        session.trust_env = False

    monkeypatch.setattr(requests.Session, "__init__", init)
    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setitem(sys.modules, "requests", requests)
    return sent, streams


def test_a_refusal_whose_body_breaks_off_still_raises_the_refusal(
    tmp_path, monkeypatch
) -> None:
    import requests

    pin = _csv_pinned(_fixture_csv_text())
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    broken = _TransportBody(
        error=requests.exceptions.ChunkedEncodingError("connection broken mid-body")
    )
    sent, streams = _install_fake_transport(monkeypatch, {pin.url: (403, {}, broken)})
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        fetch_pinned_puf(2024, data_dir, archive_dir=archive_dir)

    assert [request.url for request in sent] == [pin.url]
    assert streams == [True]
    # The refusal never touched the body, so the broken body could not hide it.
    assert broken.reads == 0
    assert excinfo.value.status == 403
    assert excinfo.value.url == pin.url
    assert excinfo.value.response_url == pin.url
    message = str(excinfo.value)
    assert f"snapqcdata.net refused the FY2024 download of {pin.url}" in message
    assert "HTTP 403" in message
    assert f"ARCHIVE/{pin.sha256}.zip" in message
    assert "fetch-puf --fiscal-year 2024 --archive-dir ARCHIVE" in message
    _assert_nothing_kept(archive_dir, data_dir)


_MIRROR_URL = "https://mirror.example/files/qcfy2024_csv.zip"


def test_a_redirect_to_another_host_that_refuses_names_that_host(
    tmp_path, monkeypatch
) -> None:
    pin = _csv_pinned(_fixture_csv_text())
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    refusal = _TransportBody(b"denied")
    sent, streams = _install_fake_transport(
        monkeypatch,
        {
            pin.url: (302, {"Location": _MIRROR_URL}, _TransportBody()),
            _MIRROR_URL: (403, {}, refusal),
        },
    )
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        fetch_pinned_puf(2024, data_dir, archive_dir=archive_dir)

    # requests followed the redirect: one streamed GET per hop, each under the
    # label and with no referer.
    assert [request.url for request in sent] == [pin.url, _MIRROR_URL]
    assert [request.method for request in sent] == ["GET", "GET"]
    assert streams == [True, True]
    for request in sent:
        assert request.headers["User-Agent"] == snap_qc.DOWNLOAD_USER_AGENT
        assert "Referer" not in request.headers
    assert refusal.reads == 0
    assert excinfo.value.status == 403
    assert excinfo.value.url == pin.url
    assert excinfo.value.response_url == _MIRROR_URL
    message = str(excinfo.value)
    assert f"pinned posting {pin.url} was redirected to {_MIRROR_URL}" in message
    assert "mirror.example refused it with HTTP 403" in message
    assert "snapqcdata.net refused" not in message
    _assert_nothing_kept(archive_dir, data_dir)


_SECRET_MIRROR_URL = (
    "https://user:secret@mirror.example/path/file.zip?session=SYNTHETICSESSION123#frag"
)


def test_a_redirected_refusal_prints_no_credentials_query_or_fragment(
    tmp_path, monkeypatch
) -> None:
    # A redirect can carry credentials or a session id, and the message
    # reaches stderr, so it prints the scheme, host and path alone. The
    # exception keeps the full URL.
    pin = _csv_pinned(_fixture_csv_text())
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    sent, streams = _install_fake_transport(
        monkeypatch,
        {
            pin.url: (302, {"Location": _SECRET_MIRROR_URL}, _TransportBody()),
            _SECRET_MIRROR_URL: (403, {}, _TransportBody(b"denied")),
        },
    )
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        fetch_pinned_puf(2024, data_dir, archive_dir=archive_dir)

    assert [request.url for request in sent] == [pin.url, _SECRET_MIRROR_URL]
    assert streams == [True, True]
    assert excinfo.value.status == 403
    assert excinfo.value.url == pin.url
    assert excinfo.value.response_url == _SECRET_MIRROR_URL
    message = str(excinfo.value)
    assert (
        f"pinned posting {pin.url} was redirected to "
        "https://mirror.example/path/file.zip, and mirror.example refused it "
        "with HTTP 403."
    ) in message
    for hidden in ("user", "secret", "SYNTHETICSESSION123", "?", "#frag"):
        assert hidden not in message
    _assert_nothing_kept(archive_dir, data_dir)


@pytest.mark.parametrize("status", [404, 500])
def test_redirected_http_errors_redact_urls(tmp_path, monkeypatch, status) -> None:
    import requests

    pin = dataclasses.replace(
        _csv_pinned(_fixture_csv_text()), url="https://posting.example/file.zip"
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    redirect = (
        "https://demo_user:demo_pass@mirror.example/path;sid=demo_path/"
        "file.zip;id=demo_file?session=demo_query#demo_fragment"
    )
    body = _TransportBody(b"error")
    sent, streams = _install_fake_transport(
        monkeypatch,
        {
            pin.url: (302, {"Location": redirect}, _TransportBody()),
            redirect: (status, {}, body),
        },
    )
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(requests.HTTPError) as excinfo:
        fetch_pinned_puf(2024, data_dir, archive_dir=archive_dir)

    assert [request.url for request in sent] == [pin.url, redirect]
    assert streams == [True, True]
    error = excinfo.value
    assert error.response.status_code == status
    assert error.response.url == redirect
    assert error.response.raw is body
    assert error.request is sent[-1]
    assert body.reads == 0
    assert body.closed
    _assert_nothing_kept(archive_dir, data_dir)

    for diagnostic in (str(error), "".join(traceback.format_exception(error))):
        assert "demo_" not in diagnostic
        assert str(status) in diagnostic
        assert "https://mirror.example/path/file.zip" in diagnostic


def test_a_respelled_url_without_a_redirect_is_not_called_a_redirect(
    tmp_path, monkeypatch
) -> None:
    # requests decodes %7E to ~ before it sends the GET, so the response's URL
    # differs from the pin's in spelling alone. Its history is empty, so the
    # message reports a direct refusal.
    pin = dataclasses.replace(
        _csv_pinned(_fixture_csv_text()),
        url="https://snapqcdata.net/sites/default/files/%7Earchive/qcfy2024_csv.zip",
    )
    respelled = pin.url.replace("%7E", "~")
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    sent, streams = _install_fake_transport(
        monkeypatch, {respelled: (403, {}, _TransportBody(b"denied"))}
    )
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "data"
    with pytest.raises(snap_qc.SnapQcDownloadRefused) as excinfo:
        fetch_pinned_puf(2024, data_dir, archive_dir=archive_dir)

    assert [request.url for request in sent] == [respelled]
    assert streams == [True]
    assert excinfo.value.url == pin.url
    assert excinfo.value.response_url == respelled
    assert respelled != pin.url
    message = str(excinfo.value)
    assert (
        f"snapqcdata.net refused the FY2024 download of {pin.url} with HTTP 403."
        in message
    )
    assert "redirect" not in message
    _assert_nothing_kept(archive_dir, data_dir)


_NO_URL_FORM = (snap_qc._UNPRINTABLE_URL, snap_qc._UNPRINTABLE_URL)


class _UnhashableUrl(str):
    """A ``str`` that ``urlsplit``'s cache cannot hash."""

    __hash__ = None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param(
            "https://h.example/a;jsessionid=X/f.zip;s=Y?q=1#f",
            ("h.example", "https://h.example/a/f.zip"),
            id="path-parameters",
        ),
        pytest.param(
            "https://u:p@[2001:db8::1]:8443/p?q=1",
            ("[2001:db8::1]", "https://[2001:db8::1]:8443/p"),
            id="ipv6-host",
        ),
        pytest.param("https://h.example:99999/p", _NO_URL_FORM, id="port-range"),
        pytest.param("https://h.example:http/p", _NO_URL_FORM, id="port-text"),
        pytest.param("/relative/path", _NO_URL_FORM, id="no-scheme-or-host"),
        pytest.param(None, _NO_URL_FORM, id="not-a-string"),
        pytest.param(
            _UnhashableUrl("https://h.example/p"), _NO_URL_FORM, id="str-subclass"
        ),
    ],
)
def test_the_message_url_form_cuts_path_parameters_and_never_raises(
    url, expected
) -> None:
    # The refusal message prints every URL through this helper, so it cuts
    # each path segment at its first ";", keeps an IPv6 host's brackets and
    # port, and gives the placeholder instead of raising.
    assert snap_qc._url_for_message(url) == expected


def test_a_redirected_download_streams_verifies_and_keeps_the_zip(
    tmp_path, monkeypatch
) -> None:
    csv_text = _fixture_csv_text()
    payload = _zip_bytes(csv_text)
    # Pin these zip bytes: a second _zip_bytes call can stamp another time.
    pin = dataclasses.replace(
        _pin_for_payload(payload),
        csv_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest(),
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    sent, streams = _install_fake_transport(
        monkeypatch,
        {
            pin.url: (302, {"Location": _MIRROR_URL}, _TransportBody()),
            _MIRROR_URL: (200, {}, _TransportBody(payload)),
        },
    )
    archive_dir = tmp_path / "archive"
    path = fetch_pinned_puf(2024, tmp_path / "data", archive_dir=archive_dir)

    # The zip's bytes pass the pin wherever a redirect took the download.
    assert path.read_bytes() == csv_text.encode("utf-8")
    assert (archive_dir / f"{pin.sha256}.zip").read_bytes() == payload
    assert [request.url for request in sent] == [pin.url, _MIRROR_URL]
    # requests passes the loader's stream=True to the send of each hop.
    assert streams == [True, True]
    for request in sent:
        assert request.headers["User-Agent"] == snap_qc.DOWNLOAD_USER_AGENT
        assert "Referer" not in request.headers


def _pin_for_payload(payload: bytes) -> SnapQcPin:
    return SnapQcPin(
        fiscal_year=2024,
        url="https://snapqcdata.net/sites/default/files/2026-05/qcfy2024_csv.zip",
        sha256=hashlib.sha256(payload).hexdigest(),
        archive_member="qc_pub_fy2024.csv",
    )


def test_fetch_pinned_puf_downloads_keeps_and_reuses_the_verified_zip(
    tmp_path, monkeypatch
) -> None:
    csv_text = _fixture_csv_text()
    payload = _zip_bytes(csv_text)
    pin = _pin_for_payload(payload)
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    calls: list[str] = []

    def fake_get(url, *, headers, timeout):
        calls.append(url)
        assert headers == {"User-Agent": snap_qc.DOWNLOAD_USER_AGENT}
        return _FakeResponse(payload)

    _install_fake_requests(monkeypatch, on_get=fake_get)
    archive_dir = tmp_path / "archive"
    path = fetch_pinned_puf(2024, tmp_path / "data", archive_dir=archive_dir)

    assert path == tmp_path / "data" / "qc_pub_fy2024.csv"
    assert path.read_bytes() == csv_text.encode("utf-8")
    kept = archive_dir / f"{pin.sha256}.zip"
    assert kept.read_bytes() == payload
    assert calls == [pin.url]

    # A second call reuses the kept zip (no network) and re-extracts, even
    # over a CSV that was tampered with in between.
    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("a verified kept zip must not be re-downloaded")

    _install_fake_requests(monkeypatch, on_get=exploding_get)
    path.write_text("tampered")
    again = fetch_pinned_puf(2024, tmp_path / "data", archive_dir=archive_dir)
    assert again.read_bytes() == csv_text.encode("utf-8")


def test_fetch_pinned_puf_replaces_a_kept_zip_that_fails_its_pin(
    tmp_path, monkeypatch
) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = _pin_for_payload(payload)
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    kept = archive_dir / f"{pin.sha256}.zip"
    kept.write_bytes(payload[:-10])  # a truncated cache restore
    calls: list[str] = []

    def fake_get(url, *, headers, timeout):
        calls.append(url)
        return _FakeResponse(payload)

    _install_fake_requests(monkeypatch, on_get=fake_get)
    fetch_pinned_puf(2024, tmp_path / "data", archive_dir=archive_dir)
    assert calls == [pin.url]
    assert kept.read_bytes() == payload


def test_fetch_pinned_puf_refuses_a_download_that_fails_its_pin(
    tmp_path, monkeypatch
) -> None:
    pin = SnapQcPin(
        fiscal_year=2024,
        url="https://snapqcdata.net/qcfy2024_csv.zip",
        sha256="0" * 64,
        archive_member="qc_pub_fy2024.csv",
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)

    def fake_get(url, *, headers, timeout):
        return _FakeResponse(_zip_bytes(_fixture_csv_text()))

    _install_fake_requests(monkeypatch, on_get=fake_get)
    archive_dir = tmp_path / "archive"
    with pytest.raises(RuntimeError, match="failed its sha256 check"):
        fetch_pinned_puf(2024, tmp_path / "data", archive_dir=archive_dir)
    # Nothing unverified is kept or extracted.
    assert not archive_dir.exists()
    assert not (tmp_path / "data" / "qc_pub_fy2024.csv").exists()
    assert list((tmp_path / "data").glob("*.partial")) == []


def test_fetch_pinned_puf_refuses_an_unpinned_year(tmp_path) -> None:
    with pytest.raises(ValueError, match="No SNAP QC pin for fiscal year 2099"):
        fetch_pinned_puf(2099, tmp_path)


def test_data_dir_short_circuits_the_download(tmp_path, monkeypatch, trust_csv) -> None:
    trust_csv(_write_fixture(tmp_path))

    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("download must not be attempted when data is local")

    _install_fake_requests(monkeypatch, on_get=exploding_get)
    units, log = load_qc_units(2024, data_dir=tmp_path)
    assert log.total_loaded == 4


def test_env_var_directory_short_circuits_the_download(
    tmp_path, monkeypatch, trust_csv
) -> None:
    trust_csv(_write_fixture(tmp_path))
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(tmp_path))

    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("download must not be attempted when data is local")

    _install_fake_requests(monkeypatch, on_get=exploding_get)
    units, _ = load_qc_units(2024)
    assert len(units) == 4


def test_exclusion_log_summary_is_readable() -> None:
    log = QcExclusionLog()
    log.record_loaded()
    log.record_excluded(EXCLUSION_MFIP)
    log.record_excluded(EXCLUSION_SSI_CAP)
    log.record_excluded(EXCLUSION_SSI_CAP)
    assert log.total_loaded == 1
    assert log.total_excluded == 3
    summary = log.summary()
    assert "Loaded 1 units; excluded 3." in summary
    assert "MFIP" in summary
    assert "SSI-CAP" in summary


# ---------------------------------------------------------------------------
# Live test against the real FY2024 file (skips cleanly without the env var)
# ---------------------------------------------------------------------------


def test_live_fy2024_row_counts() -> None:
    data_dir = os.environ.get(DATA_DIR_ENV_VAR)
    if not data_dir or not (Path(data_dir) / "qc_pub_fy2024.csv").exists():
        pytest.skip(f"{DATA_DIR_ENV_VAR} not set to a directory with the FY2024 PUF")

    # Reads through the env-var directory (no data_dir argument).
    units, log = load_qc_units(2024)
    assert log.total_loaded + log.total_excluded == 44_891
    assert log.counts[EXCLUSION_MFIP] == 98
    # SSI_CAP codes 1/2/3 (255 + 473 + 39); the 107 NYSCAP rows (code 4, all
    # New York) follow the regular benefit determination and are kept.
    assert log.counts[EXCLUSION_SSI_CAP] == 767
    assert log.total_loaded == 44_026
    assert len(units) == log.total_loaded
    # The loader read the CSV the pinned zip extracts to.
    assert log.source.sha256 == SNAP_QC_PINS[2024].csv_sha256
    assert log.source.size_bytes == 92_163_623

    co_units, co_log = load_qc_units(2024, state_fips=8)
    assert len(co_units) == 856

    ny_units, _ = load_qc_units(2024, state_fips=36)
    assert len(ny_units) == 847  # 740 regular + 107 NYSCAP

    ca_units, _ = load_qc_units(2024, state_fips=6)
    assert len(ca_units) == 883
    assert co_log.total_excluded == 0

    # Member income reproduces the QC-constructed unit aggregates exactly.
    for unit in co_units:
        fsearn = float(unit.raw["FSEARN"]) if unit.raw["FSEARN"] not in ("", ".") else 0.0
        fsunearn = (
            float(unit.raw["FSUNEARN"])
            if unit.raw["FSUNEARN"] not in ("", ".")
            else 0.0
        )
        assert abs(unit.earned_income() - fsearn) < 0.5
        assert abs(unit.unearned_income() - fsunearn) < 0.5


def test_deduction_columns_map_to_distinct_fields(tmp_path, trust_csv) -> None:
    directory = trust_csv(_write_fixture(tmp_path)).parent
    units, _ = load_qc_units(2024, data_dir=directory)
    unit = next(u for u in units if u.yrmonth == 202403)
    # Distinct nonzero values pin each column: a swapped mapping cannot pass.
    assert unit.medical_expenses == 130.0
    assert unit.expected.medical_deduction == 130.0
    assert unit.dependent_care_expense == 120.0
    assert unit.expected.dependent_care_deduction == 120.0
    assert unit.child_support_expense == 90.0
    assert unit.expected.child_support_deduction == 90.0
    assert unit.utility_amount == 91.0
    assert unit.utility_tier is UtilityTier.TELEPHONE


def test_homeless_deduction_claim_and_utility_amount(tmp_path, trust_csv) -> None:
    directory = trust_csv(_write_fixture(tmp_path)).parent
    units, _ = load_qc_units(2024, data_dir=directory)
    claimed = next(u for u in units if u.yrmonth == 202404)
    assert claimed.homeless is True
    assert claimed.homeless_deduction_claimed is True
    assert claimed.expected.shelter_deduction == 0.0  # zeroed for HOMEDED = 3
    actuals = next(u for u in units if u.yrmonth == 202402)
    assert actuals.homeless is True  # HOMEDED = 4
    assert actuals.homeless_deduction_claimed is False
    hcsua = next(u for u in units if u.yrmonth == 202401)
    assert hcsua.utility_amount == 560.0


def test_missing_benefit_and_size_rows_are_counted_exclusions(
    tmp_path, trust_csv
) -> None:
    rows = [dict(_ROW_ELDERLY_MAX_ALLOTMENT), dict(_ROW_ELDERLY_MAX_ALLOTMENT)]
    rows[0]["FSBEN"] = "."
    rows[1]["FSBEN"] = "291"
    rows[1]["CERTHHSZ"] = "."
    text = _fixture_csv_text_for_rows(rows)
    directory = tmp_path / "qc"
    directory.mkdir()
    (directory / "qc_pub_fy2024.csv").write_text(text)
    trust_csv(directory / "qc_pub_fy2024.csv")
    units, log = load_qc_units(2024, data_dir=directory)
    assert units == []
    assert log.counts[EXCLUSION_MISSING_BENEFIT] == 1
    assert log.counts[EXCLUSION_MISSING_SIZE] == 1


def test_raw_row_is_read_only(tmp_path, trust_csv) -> None:
    directory = trust_csv(_write_fixture(tmp_path)).parent
    units, _ = load_qc_units(2024, data_dir=directory)
    with pytest.raises(TypeError):
        units[0].raw["FSBEN"] = "999"


def test_unit_elderly_or_disabled_uses_file_counts(tmp_path, trust_csv) -> None:
    rows = [dict(_ROW_ELDERLY_MAX_ALLOTMENT), dict(_ROW_EARNER_SHELTER)]
    rows[0]["FSNELDER"] = "1"
    rows[0]["FSNDIS"] = "0"
    rows[1]["FSNELDER"] = "0"
    rows[1]["FSNDIS"] = "0"
    text = _fixture_csv_text_for_rows(rows)
    directory = tmp_path / "qc"
    directory.mkdir()
    (directory / "qc_pub_fy2024.csv").write_text(text)
    trust_csv(directory / "qc_pub_fy2024.csv")
    units, _ = load_qc_units(2024, data_dir=directory)
    by_month = {u.yrmonth: u for u in units}
    assert by_month[202401].unit_has_elderly_or_disabled is True
    assert by_month[202402].unit_has_elderly_or_disabled is False


# ---------------------------------------------------------------------------
# CSV verification against the pin's csv_sha256
# ---------------------------------------------------------------------------


def _stale_text() -> str:
    """A CSV that differs from the fixture the tests trust (one row only)."""
    return _fixture_csv_text_for_rows([_ROW_ELDERLY_MAX_ALLOTMENT])


def test_fy2024_pin_names_the_zip_and_the_csv_it_extracts_to() -> None:
    pin = SNAP_QC_PINS[2024]
    assert (
        pin.url == "https://snapqcdata.net/sites/default/files/2026-08/qcfy2024_csv.zip"
    )
    assert (
        pin.sha256 == "b8b29b8593f78aa51c48332c47d2d92fa5bbecf5346570acb45e26f2d9ebd2b5"
    )
    assert pin.archive_member == "qc_pub_fy2024.csv"
    # The sha256 of qc_pub_fy2024.csv inside that zip. A wrong value would make
    # every lazy download fail its extraction and download again on each try.
    assert (
        pin.csv_sha256
        == "e871a8e9caca0be72e2003b09bdf71e1d020984b52289d2b74c4c6b88c4f793b"
    )
    assert SNAP_QC_PINS[2023].csv_sha256 is None


def test_stale_csv_in_data_dir_is_refused_without_a_download(
    tmp_path, monkeypatch, trust_csv
) -> None:
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    trust_csv(_write_fixture(trusted))
    stale_dir = tmp_path / "stale"
    stale_dir.mkdir()
    stale = stale_dir / "qc_pub_fy2024.csv"
    stale.write_text(_stale_text(), encoding="utf-8")
    before = stale.read_bytes()
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    with pytest.raises(QcCsvVerificationError) as excinfo:
        load_qc_units(2024, data_dir=stale_dir)

    message = str(excinfo.value)
    assert str(stale) in message
    assert hashlib.sha256(before).hexdigest() in message
    assert SNAP_QC_PINS[2024].csv_sha256 in message
    assert SNAP_QC_PINS[2024].sha256 in message
    assert "fetch-puf --fiscal-year 2024 --archive-dir ARCHIVE" in message
    assert f"--data-dir={shlex.quote(str(stale_dir))}" in message
    assert "pass a data_dir" in message
    # The data_dir argument overrides the variable, so the message never
    # offers it as a remedy here.
    assert "AXIOM_SNAP_QC_DATA_DIR at" not in message
    assert excinfo.value.path == stale
    assert excinfo.value.actual == hashlib.sha256(before).hexdigest()
    assert excinfo.value.expected == SNAP_QC_PINS[2024].csv_sha256
    assert stale.read_bytes() == before


def test_stale_csv_in_the_default_cache_is_refused_without_a_download(
    tmp_path, monkeypatch, trust_csv
) -> None:
    trust_csv(_write_fixture(tmp_path))
    cache = tmp_path / "cache"
    cache.mkdir()
    stale = cache / "qc_pub_fy2024.csv"
    stale.write_text(_stale_text(), encoding="utf-8")
    before = stale.read_bytes()
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    monkeypatch.delenv(DATA_DIR_ENV_VAR, raising=False)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    with pytest.raises(QcCsvVerificationError) as excinfo:
        load_qc_units(2024)

    message = str(excinfo.value)
    assert str(stale) in message
    assert f"--data-dir={shlex.quote(str(cache))}" in message
    assert f"delete {stale}" in message
    assert "AXIOM_SNAP_QC_DATA_DIR at" in message
    assert stale.read_bytes() == before


def test_stale_csv_in_the_env_directory_is_refused(
    tmp_path, monkeypatch, trust_csv
) -> None:
    trust_csv(_write_fixture(tmp_path))
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    stale = env_dir / "qc_pub_fy2024.csv"
    stale.write_text(_stale_text(), encoding="utf-8")
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(env_dir))
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    with pytest.raises(QcCsvVerificationError) as excinfo:
        load_qc_units(2024)

    message = str(excinfo.value)
    assert str(stale) in message
    assert "point AXIOM_SNAP_QC_DATA_DIR at" in message
    assert "pass a data_dir" not in message
    archive_rule = (
        f"fetch-puf reuses ARCHIVE/{SNAP_QC_PINS[2024].sha256}.zip only when that "
        "zip's sha256 matches the pin; otherwise it deletes any zip at that name "
        "and downloads the posting."
    )
    assert archive_rule in message
    # The only deletion the message names is the kept zip's: it never tells
    # the reader to delete the CSV that AXIOM_SNAP_QC_DATA_DIR names.
    assert f"delete {stale}" not in message
    assert "delete" not in message.replace(archive_rule, "")


def test_stale_csv_stops_the_load_before_the_reader_starts(
    tmp_path, monkeypatch
) -> None:
    stale_dir = tmp_path / "stale"
    stale_dir.mkdir()
    (stale_dir / "qc_pub_fy2024.csv").write_text(_stale_text(), encoding="utf-8")
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    def exploding_reader(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the loader parsed rows before the hash check")

    monkeypatch.setattr(snap_qc.csv, "DictReader", exploding_reader)
    with pytest.raises(QcCsvVerificationError, match="does not match the FY2024 pin"):
        load_qc_units(2024, data_dir=stale_dir)


def test_data_dir_without_the_csv_never_falls_through(
    tmp_path, monkeypatch, trust_csv
) -> None:
    env_dir = tmp_path / "env"
    cache = tmp_path / "cache"
    for directory in (env_dir, cache):
        directory.mkdir()
        trust_csv(_write_fixture(directory))
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(env_dir))
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    with pytest.raises(FileNotFoundError) as excinfo:
        load_qc_units(2024, data_dir=empty)

    message = str(excinfo.value)
    assert message.startswith(f"{empty}, the directory the data_dir argument names")
    assert f"--data-dir={shlex.quote(str(empty))}" in message
    assert "pass a different data_dir" in message


def test_env_directory_without_the_csv_never_falls_through(
    tmp_path, monkeypatch, trust_csv
) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    trust_csv(_write_fixture(cache))
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(empty))
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    with pytest.raises(FileNotFoundError) as excinfo:
        load_qc_units(2024)

    message = str(excinfo.value)
    assert message.startswith(f"{empty}, the directory AXIOM_SNAP_QC_DATA_DIR names")
    assert "unset AXIOM_SNAP_QC_DATA_DIR" in message


def test_empty_env_variable_reads_the_default_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setenv(DATA_DIR_ENV_VAR, "")
    assert qc_csv_path(2024) == tmp_path / "cache" / "qc_pub_fy2024.csv"


def test_verified_csv_loads_and_records_its_source(tmp_path, trust_csv) -> None:
    path = trust_csv(_write_fixture(tmp_path))
    units, log = load_qc_units(2024, data_dir=tmp_path)

    assert [unit.case_id for unit in units] == [
        "2024-202401-0",
        "2024-202402-1",
        "2024-202403-3",
        "2024-202404-4",
    ]
    assert log.total_loaded == 4
    assert log.counts[EXCLUSION_MFIP] == 1
    assert log.source == QcCsvSource(
        file="qc_pub_fy2024.csv",
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        size_bytes=path.stat().st_size,
    )
    assert qc_csv_path(2024, tmp_path) == path


def test_fetch_pinned_puf_output_passes_the_loader(tmp_path, monkeypatch) -> None:
    csv_text = _fixture_csv_text()
    payload = _zip_bytes(csv_text)
    pin = dataclasses.replace(
        _pin_for_payload(payload),
        csv_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest(),
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / f"{pin.sha256}.zip").write_bytes(payload)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    path = fetch_pinned_puf(2024, tmp_path / "data", archive_dir=archive_dir)
    units, log = load_qc_units(2024, data_dir=tmp_path / "data")

    assert path == tmp_path / "data" / "qc_pub_fy2024.csv"
    assert len(units) == 4
    assert log.source.sha256 == pin.csv_sha256
    assert list((tmp_path / "data").glob("*.partial")) == []


def test_hand_extracted_csv_passes_the_loader(tmp_path, monkeypatch) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    hand = tmp_path / "hand"
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        extracted = Path(archive.extract("qc_pub_fy2024.csv", path=hand))
    pin = dataclasses.replace(
        _pin_for_payload(payload),
        csv_sha256=hashlib.sha256(extracted.read_bytes()).hexdigest(),
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    units, log = load_qc_units(2024, data_dir=hand)

    assert len(units) == 4
    assert log.source.sha256 == pin.csv_sha256


def test_extraction_refuses_a_csv_that_disagrees_with_the_pin(
    tmp_path, monkeypatch
) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(_pin_for_payload(payload), csv_sha256="d" * 64)

    def fake_get(url, *, headers, timeout):
        return _FakeResponse(payload)

    _install_fake_requests(monkeypatch, on_get=fake_get)
    with pytest.raises(QcCsvVerificationError, match="Correct csv_sha256") as excinfo:
        _download_qc_csv(pin, tmp_path)

    assert excinfo.value.expected == "d" * 64
    assert (
        excinfo.value.actual
        == hashlib.sha256(_fixture_csv_text().encode("utf-8")).hexdigest()
    )
    assert not (tmp_path / "qc_pub_fy2024.csv").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == []


def test_year_without_a_csv_hash_refuses_before_any_lookup(
    tmp_path, monkeypatch
) -> None:
    assert SNAP_QC_PINS[2023].csv_sha256 is None
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    monkeypatch.delenv(DATA_DIR_ENV_VAR, raising=False)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)

    def exploding_resolve(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("a year without a CSV hash must not look for a file")

    monkeypatch.setattr(snap_qc, "_resolve_csv_path", exploding_resolve)
    empty = tmp_path / "empty"
    empty.mkdir()
    with_csv = tmp_path / "with-csv"
    with_csv.mkdir()
    _write_fixture(with_csv, fiscal_year=2023)

    for data_dir in (None, empty, with_csv):
        with pytest.raises(
            QcCsvVerificationError, match="no csv_sha256 for FY2023"
        ) as excinfo:
            load_qc_units(2023, data_dir=data_dir)
        message = str(excinfo.value)
        assert "fetch-puf --fiscal-year 2023 --archive-dir ARCHIVE" in message
        assert excinfo.value.path is None
    assert list(cache.iterdir()) == []


def test_require_csv_pin_gives_the_loaders_refusals() -> None:
    assert require_csv_pin(2024) is SNAP_QC_PINS[2024]
    with pytest.raises(ValueError, match="No SNAP QC pin for fiscal year 2099"):
        require_csv_pin(2099)
    with pytest.raises(QcCsvVerificationError, match="no csv_sha256 for FY2023"):
        require_csv_pin(2023)


def _rewrite_in_place(path: Path, data: bytes) -> None:
    """Write ``data`` over ``path`` through its inode, then reset its times.

    The rewrite keeps the inode, the size and the modification time.
    """
    before = path.stat()
    assert len(data) == before.st_size
    with path.open("r+b") as handle:
        handle.write(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )


def _changed_month(data: bytes) -> bytes:
    """The fixture CSV with row 1's YRMONTH moved from 202402 to 202409."""
    assert data.count(b"202402") == 1
    return data.replace(b"202402", b"202409")


_FIXTURE_CASE_IDS = [
    "2024-202401-0",
    "2024-202402-1",
    "2024-202403-3",
    "2024-202404-4",
]


def test_qc_csv_sha256_reads_the_file_on_every_call(tmp_path) -> None:
    path = _write_fixture(tmp_path)
    original = path.read_bytes()
    assert qc_csv_sha256(path) == hashlib.sha256(original).hexdigest()

    changed = _changed_month(original)
    _rewrite_in_place(path, changed)
    assert qc_csv_sha256(path) == hashlib.sha256(changed).hexdigest()


def test_same_size_rewrite_between_loads_is_refused(tmp_path, trust_csv) -> None:
    path = trust_csv(_write_fixture(tmp_path))
    load_qc_units(2024, data_dir=tmp_path)
    _rewrite_in_place(path, _changed_month(path.read_bytes()))

    with pytest.raises(QcCsvVerificationError, match="does not match the FY2024 pin"):
        load_qc_units(2024, data_dir=tmp_path)


def test_appended_row_between_loads_is_refused(tmp_path, trust_csv) -> None:
    path = trust_csv(_write_fixture(tmp_path))
    load_qc_units(2024, data_dir=tmp_path)
    with path.open("a", encoding="utf-8", newline="") as handle:
        csv.DictWriter(handle, fieldnames=_FIXTURE_COLUMNS, restval=".").writerow(
            _ROW_ELDERLY_MAX_ALLOTMENT
        )

    with pytest.raises(QcCsvVerificationError, match="does not match the FY2024 pin"):
        load_qc_units(2024, data_dir=tmp_path)


def test_the_yielded_bytes_are_the_hashed_bytes_after_a_rewrite(
    tmp_path, trust_csv
) -> None:
    path = trust_csv(_write_fixture(tmp_path))
    original = path.read_bytes()

    with snap_qc.open_verified_qc_csv(2024, data_dir=tmp_path) as (handle, source):
        # A writer changes the file after the hash and before the first read.
        _rewrite_in_place(path, _changed_month(original))
        parsed = handle.read()

    assert parsed == original
    assert source == QcCsvSource(
        file="qc_pub_fy2024.csv",
        sha256=hashlib.sha256(original).hexdigest(),
        size_bytes=len(original),
    )
    assert source.sha256 == SNAP_QC_PINS[2024].csv_sha256
    assert path.read_bytes() != original


def test_a_rewrite_between_hash_and_parse_never_reaches_the_parser(
    tmp_path, monkeypatch, trust_csv
) -> None:
    path = trust_csv(_write_fixture(tmp_path))
    original = path.read_bytes()
    real_reader = csv.DictReader
    rewrites: list[Path] = []

    def rewrite_then_read(*args, **kwargs):
        # Runs after the hash check and before the parser reads a row.
        _rewrite_in_place(path, _changed_month(original))
        rewrites.append(path)
        return real_reader(*args, **kwargs)

    monkeypatch.setattr(snap_qc.csv, "DictReader", rewrite_then_read)
    units, log = load_qc_units(2024, data_dir=tmp_path)

    assert rewrites == [path]
    assert [unit.case_id for unit in units] == _FIXTURE_CASE_IDS
    assert log.source.sha256 == hashlib.sha256(original).hexdigest()
    assert log.source.size_bytes == len(original)


def test_a_csv_renamed_over_an_extraction_is_hashed_again(
    tmp_path, monkeypatch
) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / f"{pin.sha256}.zip").write_bytes(payload)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)
    data_dir = tmp_path / "data"

    extraction = fetch_pinned_puf_extraction(2024, data_dir, archive_dir=archive_dir)
    assert extraction == QcCsvExtraction(
        path=data_dir / "qc_pub_fy2024.csv",
        sha256=pin.csv_sha256,
        size_bytes=len(csv_bytes),
    )

    # Another process renames a same-size CSV with one changed cell over the
    # extraction and gives it the extraction's modification time.
    before = extraction.path.stat()
    swapped = _changed_month(csv_bytes)
    replacement = data_dir / "replacement.tmp"
    replacement.write_bytes(swapped)
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, extraction.path)
    assert extraction.path.stat().st_size == before.st_size

    with pytest.raises(QcCsvVerificationError) as excinfo:
        load_qc_units(2024, data_dir=data_dir)
    assert excinfo.value.actual == hashlib.sha256(swapped).hexdigest()
    assert excinfo.value.expected == pin.csv_sha256


def test_a_csv_renamed_over_an_extraction_before_any_stat_is_hashed_again(
    tmp_path, monkeypatch
) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / f"{pin.sha256}.zip").write_bytes(payload)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)
    data_dir = tmp_path / "data"
    destination = data_dir / "qc_pub_fy2024.csv"
    swapped = _changed_month(csv_bytes)
    assert len(swapped) == len(csv_bytes)
    real_replace = os.replace
    swaps: list[Path] = []

    def replace_then_swap(src, dst) -> None:
        # Another process renames a same-size CSV with one changed cell over
        # the destination right after the extraction's own rename, before
        # anything stats the path, so the swapped file holds the inode that
        # any later stat of the path reports.
        real_replace(src, dst)
        if Path(dst) == destination:
            replacement = data_dir / "replacement.tmp"
            replacement.write_bytes(swapped)
            real_replace(replacement, dst)
            swaps.append(Path(dst))

    monkeypatch.setattr(snap_qc.os, "replace", replace_then_swap)
    extraction = fetch_pinned_puf_extraction(2024, data_dir, archive_dir=archive_dir)
    monkeypatch.setattr(snap_qc.os, "replace", real_replace)

    assert swaps == [destination]
    assert extraction == QcCsvExtraction(
        path=destination, sha256=pin.csv_sha256, size_bytes=len(csv_bytes)
    )
    assert destination.read_bytes() == swapped

    with (
        pytest.raises(QcCsvVerificationError) as excinfo,
        snap_qc.open_verified_qc_csv(2024, data_dir),
    ):
        pass  # pragma: no cover - the hash check raises first
    assert excinfo.value.actual == hashlib.sha256(swapped).hexdigest()
    assert excinfo.value.expected == pin.csv_sha256


class _FirstReadWaits:
    """An archive member whose first read waits at a barrier."""

    def __init__(self, member, barrier: threading.Barrier) -> None:
        self._member = member
        self._barrier = barrier
        self._waited = False

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self._member.close()

    def read(self, size: int = -1) -> bytes:
        if not self._waited:
            self._waited = True
            self._barrier.wait()
        return self._member.read(size)


def test_concurrent_extractions_write_separate_partial_files(
    tmp_path, monkeypatch
) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    directory = tmp_path / "data"
    directory.mkdir()
    partials: list[list[str]] = []
    # Both extractions have created their partial files before either reads
    # the member; the barrier's action lists them at that moment.
    barrier = threading.Barrier(
        2,
        action=lambda: partials.append(
            sorted(path.name for path in directory.glob("*.partial"))
        ),
        timeout=10,
    )
    real_open = zipfile.ZipFile.open

    def open_member(self, name, *args, **kwargs):
        return _FirstReadWaits(real_open(self, name, *args, **kwargs), barrier)

    monkeypatch.setattr(zipfile.ZipFile, "open", open_member)
    results: list[QcCsvExtraction] = []
    errors: list[BaseException] = []

    def extract() -> None:
        try:
            results.append(snap_qc._extract_qc_csv(pin, payload, directory))
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            errors.append(exc)

    threads = [threading.Thread(target=extract) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert len(partials) == 1
    assert len(partials[0]) == 2
    assert [result.sha256 for result in results] == [pin.csv_sha256] * 2
    assert (directory / "qc_pub_fy2024.csv").read_bytes() == csv_bytes
    assert list(directory.glob("*.partial")) == []


#: The longest any wait in the lock tests may take; it stops a hang, and a
#: correct run never comes near it.
_HANG_GUARD_SECONDS = 120


def _assert_another_holder_has_the_lock(lock: Path) -> None:
    """Fail unless an open file other than this one holds an exclusive flock on ``lock``."""
    assert lock.is_file(), f"{lock} does not exist"
    fd = os.open(lock, os.O_WRONLY)
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def _wait_for(condition, what: str) -> None:
    deadline = time.monotonic() + _HANG_GUARD_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"{what} within {_HANG_GUARD_SECONDS} seconds")
        time.sleep(0.01)


@_needs_flock
def test_two_loaders_on_an_empty_cache_download_once(tmp_path, monkeypatch) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    cache = tmp_path / "cache"
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    monkeypatch.delenv(DATA_DIR_ENV_VAR, raising=False)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)
    fetches: list[str] = []
    fetching = threading.Event()
    second_asks = threading.Event()
    release = threading.Event()
    lock = cache / ".qc_pub_fy2024.csv.lock"
    real_flock = fcntl.flock

    def asking_flock(fd: int, operation: int) -> None:
        # The second loader signals from inside its own blocking flock
        # request on the cache lock file, which the first loader holds while
        # its fetch waits, so a second loader that skips the lock never
        # signals.
        if (
            threading.current_thread().name == "second"
            and operation == fcntl.LOCK_EX
            and os.path.samestat(os.fstat(fd), os.stat(lock))
        ):
            second_asks.set()
        return real_flock(fd, operation)

    def held_fetch(fetched_pin: SnapQcPin) -> bytes:
        fetches.append(threading.current_thread().name)
        fetching.set()
        if not release.wait(_HANG_GUARD_SECONDS):
            raise AssertionError("the test never released the fetch")
        return payload

    monkeypatch.setattr(fcntl, "flock", asking_flock)
    monkeypatch.setattr(snap_qc, "_fetch_verified_archive", held_fetch)
    results: list[tuple[list[str], QcCsvSource]] = []
    errors: list[BaseException] = []

    def load() -> None:
        try:
            units, log = load_qc_units(2024)
            results.append(([unit.case_id for unit in units], log.source))
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            errors.append(exc)

    first = threading.Thread(target=load, name="first", daemon=True)
    second = threading.Thread(target=load, name="second", daemon=True)
    started: list[threading.Thread] = []
    try:
        first.start()
        started.append(first)
        assert fetching.wait(_HANG_GUARD_SECONDS), "the first loader never fetched"
        # The first loader holds the lock while its fetch waits.
        _assert_another_holder_has_the_lock(cache / ".qc_pub_fy2024.csv.lock")
        second.start()
        started.append(second)
        assert second_asks.wait(_HANG_GUARD_SECONDS), "the second loader never asked"
    finally:
        release.set()
        for thread in started:
            thread.join(_HANG_GUARD_SECONDS)

    assert not any(thread.is_alive() for thread in started)
    assert errors == []
    assert fetches == ["first"]
    assert len(results) == 2
    assert results[0] == results[1]
    assert results[0][0] == _FIXTURE_CASE_IDS
    assert results[0][1].sha256 == pin.csv_sha256
    assert sorted(path.name for path in cache.iterdir()) == [
        ".qc_pub_fy2024.csv.lock",
        "qc_pub_fy2024.csv",
    ]


# A child process for the two-process lock test. It pins a small zip and
# points the loader's default cache at a temporary directory. It writes its
# asked file from inside its own blocking flock request on the cache lock
# file, so a child that skips the lock never writes it. Its archive fetch
# records its pid and waits for the test's release file.
_TWO_PROCESS_CHILD = """
import dataclasses, fcntl, hashlib, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from axiom_oracles.populations import snap_qc
cache, payload_file, fetches, asked, release = (Path(arg) for arg in sys.argv[2:7])
payload = payload_file.read_bytes()
with snap_qc.zipfile.ZipFile(snap_qc.io.BytesIO(payload)) as archive:
    csv_bytes = archive.read("qc_pub_fy2024.csv")
snap_qc.SNAP_QC_PINS[2024] = dataclasses.replace(
    snap_qc.SNAP_QC_PINS[2024],
    sha256=hashlib.sha256(payload).hexdigest(),
    archive_member="qc_pub_fy2024.csv",
    csv_sha256=hashlib.sha256(csv_bytes).hexdigest(),
)
snap_qc._cache_dir = lambda: cache
os.environ.pop(snap_qc.DATA_DIR_ENV_VAR, None)
lock = cache / ".qc_pub_fy2024.csv.lock"
real_flock = fcntl.flock


def asking_flock(fd, operation):
    if operation == fcntl.LOCK_EX and os.path.samestat(os.fstat(fd), os.stat(lock)):
        asked.write_text("asked")
    return real_flock(fd, operation)


def held_fetch(pin):
    with open(fetches, "a") as handle:
        handle.write(f"{os.getpid()}\\n")
    deadline = time.monotonic() + float(sys.argv[7])
    while not release.exists():
        if time.monotonic() > deadline:
            raise SystemExit("the test never released the fetch")
        time.sleep(0.01)
    return payload


fcntl.flock = asking_flock
snap_qc._fetch_verified_archive = held_fetch
with snap_qc.open_verified_qc_csv(2024) as (handle, source):
    assert handle.read() == csv_bytes
"""


@_needs_flock
def test_two_processes_on_an_empty_cache_download_once(tmp_path) -> None:
    repo = Path(snap_qc.__file__).resolve().parents[2]
    cache = tmp_path / "cache"
    payload_file = tmp_path / "payload.zip"
    payload_file.write_bytes(_zip_bytes(_fixture_csv_text()))
    fetches = tmp_path / "fetches.txt"
    asked = [tmp_path / f"asked-{index}" for index in range(2)]
    release = tmp_path / "release"
    script = tmp_path / "child.py"
    script.write_text(_TWO_PROCESS_CHILD)
    children: list[subprocess.Popen] = []

    def start(index: int) -> subprocess.Popen:
        child = subprocess.Popen(
            [
                sys.executable,
                "-I",
                str(script),
                str(repo),
                str(cache),
                str(payload_file),
                str(fetches),
                str(asked[index]),
                str(release),
                str(_HANG_GUARD_SECONDS),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        children.append(child)
        return child

    def fetched() -> list[str]:
        return fetches.read_text().splitlines() if fetches.exists() else []

    try:
        first = start(0)
        _wait_for(
            lambda: fetched() or first.poll() is not None,
            "the first child never fetched",
        )
        assert first.poll() is None, first.communicate()[1].decode()
        # The first child holds the lock while its fetch waits.
        _assert_another_holder_has_the_lock(cache / ".qc_pub_fy2024.csv.lock")
        second = start(1)
        _wait_for(
            lambda: asked[1].exists() or second.poll() is not None,
            "the second child never asked for the lock",
        )
        release.write_text("release")
        for child in children:
            _, err = child.communicate(timeout=_HANG_GUARD_SECONDS)
            assert child.returncode == 0, err.decode()
    finally:
        # Stop every child that still runs, then reap each one.
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            if child.returncode is None:
                try:
                    child.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.communicate(timeout=10)

    assert all(path.exists() for path in asked)
    assert fetched() == [str(first.pid)]
    assert sorted(path.name for path in cache.iterdir()) == [
        ".qc_pub_fy2024.csv.lock",
        "qc_pub_fy2024.csv",
    ]


def test_a_failed_kept_zip_write_leaves_no_partial_file(tmp_path, monkeypatch) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    monkeypatch.setattr(snap_qc, "_fetch_verified_archive", lambda fetched: payload)
    archive_dir = tmp_path / "archive"
    real_replace = os.replace

    def replace_fails_for_the_zip(src, dst) -> None:
        if Path(dst).parent == archive_dir:
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(snap_qc.os, "replace", replace_fails_for_the_zip)
    with pytest.raises(OSError, match="disk full"):
        snap_qc.fetch_pinned_puf_extraction(
            2024, tmp_path / "data", archive_dir=archive_dir
        )
    assert list(archive_dir.iterdir()) == []
    assert not (tmp_path / "data").exists()


def test_the_source_size_is_the_byte_count_the_loader_hashed(
    tmp_path, monkeypatch
) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    path = tmp_path / "qc_pub_fy2024.csv"
    path.write_bytes(csv_bytes)
    monkeypatch.setitem(
        SNAP_QC_PINS,
        2024,
        dataclasses.replace(
            SNAP_QC_PINS[2024], csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
        ),
    )
    real_sha256 = hashlib.sha256
    appended: list[Path] = []

    def append_then_hash(*args, **kwargs):
        # A writer appends a row after the read and before the loader records
        # the size.
        if not appended:
            with path.open("ab") as handle:
                handle.write(csv_bytes.splitlines(keepends=True)[-1])
            appended.append(path)
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(snap_qc.hashlib, "sha256", append_then_hash)
    with snap_qc.open_verified_qc_csv(2024, tmp_path) as (handle, source):
        assert handle.read() == csv_bytes

    assert appended == [path]
    assert source.size_bytes == len(csv_bytes)
    assert source.sha256 == real_sha256(csv_bytes).hexdigest()


def _cold_cache(tmp_path: Path, monkeypatch) -> tuple[SnapQcPin, Path, list[str]]:
    """Pin a small zip, point the default cache at an empty directory, and
    replace the archive fetch with one that records each call.

    Returns the pin, the cache directory and the list of fetched URLs.
    """
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    cache = tmp_path / "cache"
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)
    monkeypatch.delenv(DATA_DIR_ENV_VAR, raising=False)
    _install_fake_requests(monkeypatch, on_get=_exploding_get)
    fetches: list[str] = []

    def fetch(fetched_pin: SnapQcPin) -> bytes:
        fetches.append(fetched_pin.url)
        return payload

    monkeypatch.setattr(snap_qc, "_fetch_verified_archive", fetch)
    return pin, cache, fetches


def test_a_cold_cache_load_without_fcntl_downloads_without_a_lock(
    tmp_path, monkeypatch
) -> None:
    pin, cache, fetches = _cold_cache(tmp_path, monkeypatch)
    # With None in sys.modules, `import fcntl` raises ImportError, as it does
    # on native Windows.
    monkeypatch.setitem(sys.modules, "fcntl", None)

    units, log = load_qc_units(2024)

    assert [unit.case_id for unit in units] == _FIXTURE_CASE_IDS
    assert log.source.sha256 == pin.csv_sha256
    assert fetches == [pin.url]
    assert sorted(path.name for path in cache.iterdir()) == ["qc_pub_fy2024.csv"]


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks and fcntl")
def test_a_symlink_at_the_lock_file_name_stops_a_cold_cache_load(
    tmp_path, monkeypatch
) -> None:
    _, cache, fetches = _cold_cache(tmp_path, monkeypatch)
    cache.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    lock = cache / ".qc_pub_fy2024.csv.lock"
    lock.symlink_to(outside / "planted.lock")

    with pytest.raises(OSError, match="is a symlink or another file") as excinfo:
        load_qc_units(2024)

    assert str(lock) in str(excinfo.value)
    assert list(outside.iterdir()) == []
    assert fetches == []
    assert sorted(path.name for path in cache.iterdir()) == [lock.name]


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX FIFOs and fcntl")
def test_a_fifo_at_the_lock_file_name_stops_a_cold_cache_load(
    tmp_path, monkeypatch
) -> None:
    _, cache, fetches = _cold_cache(tmp_path, monkeypatch)
    cache.mkdir()
    lock = cache / ".qc_pub_fy2024.csv.lock"
    os.mkfifo(lock)
    errors: list[BaseException] = []

    def load() -> None:
        try:
            load_qc_units(2024)
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            errors.append(exc)

    # A write-only open of a FIFO without O_NONBLOCK waits for a reader, so
    # the load runs in a thread, and 30 seconds stand guard against a hang.
    loader = threading.Thread(target=load, daemon=True)
    loader.start()
    loader.join(30)
    if loader.is_alive():
        reader = os.open(lock, os.O_RDONLY | os.O_NONBLOCK)
        try:
            loader.join(30)
        finally:
            os.close(reader)
        pytest.fail("the lock-file open waited for a reader at the FIFO")

    assert len(errors) == 1
    assert isinstance(errors[0], OSError)
    assert "not a regular file" in str(errors[0])
    assert str(lock) in str(errors[0])
    assert fetches == []
    assert sorted(path.name for path in cache.iterdir()) == [lock.name]


@_needs_flock
def test_a_cold_cache_load_without_o_nofollow_stops_before_any_fetch(
    tmp_path, monkeypatch
) -> None:
    _, cache, fetches = _cold_cache(tmp_path, monkeypatch)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

    with pytest.raises(OSError, match="without following a symlink") as excinfo:
        load_qc_units(2024)

    assert str(cache / ".qc_pub_fy2024.csv.lock") in str(excinfo.value)
    assert fetches == []
    assert not cache.exists()


@_needs_flock
@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root opens a file whatever its mode",
)
def test_a_write_only_lock_file_still_locks(tmp_path, monkeypatch) -> None:
    pin, cache, fetches = _cold_cache(tmp_path, monkeypatch)
    cache.mkdir()
    lock = cache / ".qc_pub_fy2024.csv.lock"
    lock.write_bytes(b"")
    os.chmod(lock, 0o200)

    units, log = load_qc_units(2024)

    assert [unit.case_id for unit in units] == _FIXTURE_CASE_IDS
    assert log.source.sha256 == pin.csv_sha256
    assert fetches == [pin.url]
    assert stat.S_IMODE(lock.stat().st_mode) == 0o200


def _stub_verified_fetch(monkeypatch) -> tuple[SnapQcPin, bytes, bytes]:
    """Pin a small zip and replace the archive fetch with one that returns it.

    Returns the pin, the zip's bytes and the CSV's bytes.
    """
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    monkeypatch.setattr(snap_qc, "_fetch_verified_archive", lambda fetched: payload)
    return pin, payload, csv_bytes


def _extract_under_umask(umask: int, data_dir: Path, **kwargs) -> QcCsvExtraction:
    previous = os.umask(umask)
    try:
        return fetch_pinned_puf_extraction(2024, data_dir, **kwargs)
    finally:
        os.umask(previous)


@pytest.mark.skipif(os.name != "posix", reason="checks POSIX file modes")
@pytest.mark.parametrize(("umask", "mode"), [(0o022, 0o644), (0o027, 0o640)])
def test_a_new_extraction_and_a_kept_zip_take_the_umask_mode(
    tmp_path, monkeypatch, umask, mode
) -> None:
    pin, payload, csv_bytes = _stub_verified_fetch(monkeypatch)
    data_dir = tmp_path / "data"
    archive_dir = tmp_path / "archive"

    extraction = _extract_under_umask(umask, data_dir, archive_dir=archive_dir)

    kept = archive_dir / f"{pin.sha256}.zip"
    assert extraction.path.read_bytes() == csv_bytes
    assert kept.read_bytes() == payload
    assert stat.S_IMODE(extraction.path.stat().st_mode) == mode
    assert stat.S_IMODE(kept.stat().st_mode) == mode


@pytest.mark.skipif(os.name != "posix", reason="checks POSIX file modes and hard links")
@pytest.mark.parametrize("earlier_mode", [0o600, 0o640])
def test_a_refresh_rewrites_the_csv_in_place(
    tmp_path, monkeypatch, earlier_mode
) -> None:
    _, _, csv_bytes = _stub_verified_fetch(monkeypatch)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    earlier = data_dir / "qc_pub_fy2024.csv"
    earlier.write_bytes(b"an earlier extraction\n")
    os.chmod(earlier, earlier_mode)
    alias = tmp_path / "alias.csv"
    os.link(earlier, alias)
    before = earlier.stat()

    extraction = _extract_under_umask(0o022, data_dir)

    after = earlier.stat()
    assert extraction.path == earlier
    assert earlier.read_bytes() == csv_bytes
    # The refresh writes through the file's inode, so the hard link sees the
    # new bytes and the file keeps its mode.
    assert alias.read_bytes() == csv_bytes
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    assert after.st_nlink == 2
    assert stat.S_IMODE(after.st_mode) == earlier_mode
    assert sorted(path.name for path in data_dir.iterdir()) == [earlier.name]


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks and file modes")
def test_a_refresh_over_a_symlink_takes_the_umask_mode(tmp_path, monkeypatch) -> None:
    _, _, csv_bytes = _stub_verified_fetch(monkeypatch)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside.csv"
    outside.write_bytes(b"a file outside the data directory\n")
    outside.chmod(0o644)
    link = data_dir / "qc_pub_fy2024.csv"
    link.symlink_to(outside)

    extraction = _extract_under_umask(0o077, data_dir)

    # The rename replaces the link itself, and the new CSV takes neither the
    # link's mode nor the mode of the file it pointed to.
    assert extraction.path == link
    assert not link.is_symlink()
    assert link.read_bytes() == csv_bytes
    assert stat.S_IMODE(link.stat().st_mode) == 0o600
    assert outside.read_bytes() == b"a file outside the data directory\n"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644


class _InjectedFailure(Exception):
    """An error a test raises inside the writer."""


class _FailingWrites:
    """A file object over a wrapped descriptor whose writes raise."""

    def __init__(self, handle) -> None:
        self._handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self._handle.close()

    def write(self, data) -> int:
        raise _InjectedFailure("writing the partial file failed")


@pytest.mark.parametrize("stage", ["wrap", "write"])
@pytest.mark.parametrize("target", ["extraction", "kept zip"])
def test_a_failed_wrap_or_write_closes_the_descriptor_once(
    tmp_path, monkeypatch, target, stage
) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    monkeypatch.setitem(SNAP_QC_PINS, 2024, pin)
    monkeypatch.setattr(snap_qc, "_fetch_verified_archive", lambda fetched: payload)
    wrapped: list[int] = []
    closed: list[int] = []
    real_close = snap_qc._close_descriptor

    def failing_open(file, *args, **kwargs):
        if not isinstance(file, int):
            return open(file, *args, **kwargs)
        wrapped.append(file)
        if stage == "wrap":
            raise _InjectedFailure("wrapping the descriptor failed")
        return _FailingWrites(open(file, *args, **kwargs))

    def counting_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    # A module attribute named open shadows the builtin inside snap_qc alone.
    monkeypatch.setattr(snap_qc, "open", failing_open, raising=False)
    monkeypatch.setattr(snap_qc, "_close_descriptor", counting_close)
    data_dir = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    with pytest.raises(_InjectedFailure):
        if target == "extraction":
            snap_qc._extract_qc_csv(pin, payload, data_dir)
        else:
            fetch_pinned_puf_extraction(2024, data_dir, archive_dir=archive_dir)
    monkeypatch.undo()

    written = data_dir if target == "extraction" else archive_dir
    assert len(wrapped) == 1
    assert closed == wrapped
    assert list(written.iterdir()) == []
    with pytest.raises(OSError):
        os.fstat(wrapped[0])


def test_a_failed_digest_leaves_no_partial_file(tmp_path, monkeypatch) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = _pin_for_payload(payload)

    def failing_sha256(*args, **kwargs):
        raise _InjectedFailure("creating the sha256 failed")

    directory = tmp_path / "data"
    monkeypatch.setattr(snap_qc.hashlib, "sha256", failing_sha256)
    with pytest.raises(_InjectedFailure):
        snap_qc._extract_qc_csv(pin, payload, directory)
    monkeypatch.undo()

    assert list(directory.iterdir()) == []


def test_a_missing_archive_member_leaves_no_partial_file(tmp_path) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(_pin_for_payload(payload), archive_member="absent.csv")
    directory = tmp_path / "data"

    with pytest.raises(KeyError, match="absent.csv"):
        snap_qc._extract_qc_csv(pin, payload, directory)

    assert list(directory.iterdir()) == []


def _earlier_csv(directory: Path, data: bytes = b"an earlier extraction\n") -> Path:
    """A regular file at the CSV name, with a modification time in 2001."""
    directory.mkdir()
    earlier = directory / "qc_pub_fy2024.csv"
    earlier.write_bytes(data)
    os.utime(earlier, ns=(1_000_000_000 * 10**9, 1_000_000_000 * 10**9))
    return earlier


def test_a_refresh_whose_member_fails_its_pin_leaves_the_file_unchanged(
    tmp_path,
) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(_pin_for_payload(payload), csv_sha256="d" * 64)
    directory = tmp_path / "data"
    earlier = _earlier_csv(directory)
    before = earlier.stat()

    with pytest.raises(QcCsvVerificationError) as excinfo:
        snap_qc._extract_qc_csv(pin, payload, directory)

    message = str(excinfo.value)
    assert f"The extraction left {earlier} unchanged" in message
    assert "Correct csv_sha256 in SNAP_QC_PINS" in message
    after = earlier.stat()
    assert earlier.read_bytes() == b"an earlier extraction\n"
    assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    assert sorted(path.name for path in directory.iterdir()) == [earlier.name]


def test_a_failed_refresh_write_leaves_a_file_the_loader_refuses(
    tmp_path, monkeypatch
) -> None:
    pin, _, csv_bytes = _stub_verified_fetch(monkeypatch)
    data_dir = tmp_path / "data"
    earlier = _earlier_csv(data_dir, csv_bytes)
    before = earlier.stat()
    real_stream = snap_qc._stream_member

    def fail_while_writing(member, digest, handle=None):
        if handle is None:
            return real_stream(member, digest)
        handle.write(member.read(100))
        raise _InjectedFailure("the disk filled during the rewrite")

    monkeypatch.setattr(snap_qc, "_stream_member", fail_while_writing)
    with pytest.raises(_InjectedFailure):
        fetch_pinned_puf_extraction(2024, data_dir)
    monkeypatch.setattr(snap_qc, "_stream_member", real_stream)

    assert sorted(path.name for path in data_dir.iterdir()) == [earlier.name]
    assert earlier.stat().st_ino == before.st_ino
    assert earlier.read_bytes() == csv_bytes[:100]
    with pytest.raises(QcCsvVerificationError, match="does not match the FY2024 pin"):
        load_qc_units(2024, data_dir=data_dir)

    # Another fetch-puf run rewrites the file, and the loader then reads it.
    fetch_pinned_puf_extraction(2024, data_dir)
    assert earlier.read_bytes() == csv_bytes
    assert earlier.stat().st_ino == before.st_ino
    _, log = load_qc_units(2024, data_dir=data_dir)
    assert log.source.sha256 == pin.csv_sha256


def test_a_refresh_that_writes_other_bytes_than_it_verified_raises(
    tmp_path, monkeypatch
) -> None:
    _, _, csv_bytes = _stub_verified_fetch(monkeypatch)
    data_dir = tmp_path / "data"
    earlier = _earlier_csv(data_dir)
    real_stream = snap_qc._stream_member

    def write_changed_bytes(member, digest, handle=None):
        if handle is None:
            return real_stream(member, digest)
        return real_stream(io.BytesIO(_changed_month(member.read())), digest, handle)

    monkeypatch.setattr(snap_qc, "_stream_member", write_changed_bytes)
    with pytest.raises(QcCsvVerificationError) as excinfo:
        fetch_pinned_puf_extraction(2024, data_dir)
    monkeypatch.setattr(snap_qc, "_stream_member", real_stream)

    message = str(excinfo.value)
    assert "the file now holds bytes that the loader will refuse" in message
    assert "Run fetch-puf again" in message
    assert earlier.read_bytes() == _changed_month(csv_bytes)
    with pytest.raises(QcCsvVerificationError, match="does not match the FY2024 pin"):
        load_qc_units(2024, data_dir=data_dir)


@pytest.mark.skipif(
    not hasattr(os, "O_PATH") or not Path("/proc/self/fd").is_dir(),
    reason="needs Linux O_PATH and procfs",
)
@pytest.mark.parametrize("swap_fifo", [False, True])
def test_a_refresh_retries_a_leased_csv_without_reopening_its_name(
    tmp_path, monkeypatch, swap_fifo
) -> None:
    pin, payload, csv_bytes = _stub_verified_fetch(monkeypatch)
    directory = tmp_path / "data"
    earlier = _earlier_csv(directory)
    saved = tmp_path / "checked.csv"
    original = earlier.read_bytes()
    real_open = os.open
    flags_seen = []

    def open_with_lease(path, flags, *args, **kwargs):
        if path == earlier and flags & os.O_NONBLOCK:
            flags_seen.append(flags)
            raise BlockingIOError(errno.EWOULDBLOCK, "CSV is leased")
        if str(path).startswith("/proc/self/fd/"):
            flags_seen.append(flags)
            if swap_fifo:
                earlier.rename(saved)
                os.mkfifo(earlier)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_with_lease)
    if swap_fifo:
        with pytest.raises(OSError, match="changed during the refresh"):
            snap_qc._extract_qc_csv(pin, payload, directory)
        assert stat.S_ISFIFO(earlier.lstat().st_mode)
        assert saved.read_bytes() == original
    else:
        snap_qc._extract_qc_csv(pin, payload, directory)
        assert earlier.read_bytes() == csv_bytes
    assert [bool(flags & os.O_NONBLOCK) for flags in flags_seen] == [True, False]


@pytest.mark.skipif(
    not hasattr(os, "O_PATH") or not Path("/proc/self/fd").is_dir(),
    reason="needs Linux O_PATH and procfs",
)
@pytest.mark.parametrize("swap", ["fifo", "symlink", "file"])
def test_a_leased_csv_retry_refuses_a_name_swapped_before_it_pins_the_file(
    tmp_path, monkeypatch, swap
) -> None:
    # The swap lands between the lstat after the leased open and the O_PATH
    # open, so only the fstat of the O_PATH descriptor can stop the retry.
    # Without that check the /proc reopen of a FIFO would wait for a reader,
    # so the hook fails the test at any /proc open instead of letting it hang.
    pin, payload, _ = _stub_verified_fetch(monkeypatch)
    directory = tmp_path / "data"
    earlier = _earlier_csv(directory)
    saved = tmp_path / "checked.csv"
    original = earlier.read_bytes()
    real_open = os.open
    opens: list[str] = []

    def open_with_lease(path, flags, *args, **kwargs):
        if str(path).startswith("/proc/self/fd/"):
            opens.append("proc")
            raise AssertionError("the retry reopened a descriptor for a swapped name")
        if path == earlier and flags & os.O_NONBLOCK:
            opens.append("nonblock")
            raise BlockingIOError(errno.EWOULDBLOCK, "CSV is leased")
        if path == earlier and flags & os.O_PATH:
            opens.append("path")
            earlier.rename(saved)
            if swap == "fifo":
                os.mkfifo(earlier)
            elif swap == "symlink":
                earlier.symlink_to(saved)
            else:
                earlier.write_bytes(original)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_with_lease)
    with pytest.raises(OSError, match="changed during the refresh"):
        snap_qc._extract_qc_csv(pin, payload, directory)

    assert opens == ["nonblock", "path"]
    assert saved.read_bytes() == original
    if swap == "fifo":
        assert stat.S_ISFIFO(earlier.lstat().st_mode)
    elif swap == "symlink":
        assert earlier.is_symlink()
    else:
        assert earlier.read_bytes() == original
        assert earlier.stat().st_ino != saved.stat().st_ino


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX hard links and symlinks")
@pytest.mark.parametrize(
    "swap",
    [
        "file",
        "symlink",
        pytest.param(
            "fifo",
            marks=pytest.mark.skipif(
                not hasattr(os, "mkfifo"), reason="needs os.mkfifo"
            ),
        ),
    ],
)
def test_a_csv_name_swapped_during_a_refresh_stops_it_before_it_writes(
    tmp_path, monkeypatch, swap
) -> None:
    pin, payload, _ = _stub_verified_fetch(monkeypatch)
    directory = tmp_path / "data"
    earlier = _earlier_csv(directory)
    checked = tmp_path / "checked.csv"
    os.link(earlier, checked)
    other = tmp_path / "other.csv"
    other.write_bytes(b"a file another process put at the name\n")
    if swap == "symlink":
        # Without O_NOFOLLOW the open follows the symlink, and the fstat
        # check alone stops the write.
        monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    real_stream = snap_qc._stream_member
    swaps: list[str] = []

    def swap_then_stream(member, digest, handle=None):
        # Pass 1 runs after the lstat and before the open for writing.
        if handle is None and not swaps:
            if swap == "file":
                os.replace(other, earlier)
            elif swap == "symlink":
                earlier.unlink()
                earlier.symlink_to(other)
            else:
                earlier.unlink()
                os.mkfifo(earlier)
            swaps.append(swap)
        return real_stream(member, digest, handle)

    monkeypatch.setattr(snap_qc, "_stream_member", swap_then_stream)
    errors: list[BaseException] = []

    def refresh() -> None:
        try:
            snap_qc._extract_qc_csv(pin, payload, directory)
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            errors.append(exc)

    # A write-only open of a FIFO without O_NONBLOCK waits for a reader, so
    # the refresh runs in a thread, and 30 seconds stand guard against a hang.
    refresher = threading.Thread(target=refresh, daemon=True)
    refresher.start()
    refresher.join(30)
    if refresher.is_alive():
        reader = os.open(earlier, os.O_RDONLY | os.O_NONBLOCK)
        try:
            refresher.join(30)
        finally:
            os.close(reader)
        pytest.fail("the refresh's open waited for a reader at the FIFO")

    assert len(errors) == 1
    assert isinstance(errors[0], OSError)
    assert "changed during the refresh" in str(errors[0])
    assert str(earlier) in str(errors[0])
    assert swaps == [swap]
    assert checked.read_bytes() == b"an earlier extraction\n"
    if swap == "fifo":
        assert stat.S_ISFIFO(os.lstat(earlier).st_mode)
    else:
        assert earlier.read_bytes() == b"a file another process put at the name\n"
    assert sorted(path.name for path in directory.iterdir()) == [earlier.name]


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX hard links")
def test_a_csv_name_replaced_after_the_refresh_opens_it_is_reported(
    tmp_path, monkeypatch
) -> None:
    pin, payload, csv_bytes = _stub_verified_fetch(monkeypatch)
    directory = tmp_path / "data"
    earlier = _earlier_csv(directory)
    opened = tmp_path / "opened.csv"
    os.link(earlier, opened)
    other = tmp_path / "other.csv"
    other.write_bytes(b"a file another process put at the name\n")
    real_stream = snap_qc._stream_member
    replaced: list[str] = []

    def stream_then_replace(member, digest, handle=None):
        written = real_stream(member, digest, handle)
        if handle is not None:
            # Pass 2 holds the file open; another process renames a regular
            # file over its name.
            os.replace(other, earlier)
            replaced.append(earlier.name)
        return written

    monkeypatch.setattr(snap_qc, "_stream_member", stream_then_replace)
    with pytest.raises(OSError, match="changed after the refresh opened it") as excinfo:
        snap_qc._extract_qc_csv(pin, payload, directory)

    assert str(earlier) in str(excinfo.value)
    assert replaced == [earlier.name]
    # The refresh wrote the file it opened, which the hard link still names.
    assert opened.read_bytes() == csv_bytes
    assert earlier.read_bytes() == b"a file another process put at the name\n"
    assert sorted(path.name for path in directory.iterdir()) == [earlier.name]


_TAKEN_TOKEN = "0" * 16


def _taken_partial(directory: Path) -> Path:
    """Another writer's partial file, at the name the token ``_TAKEN_TOKEN`` gives."""
    directory.mkdir()
    taken = directory / f".qc_pub_fy2024.csv.{_TAKEN_TOKEN}.partial"
    taken.write_bytes(b"another writer's partial file\n")
    return taken


def test_a_taken_partial_name_makes_the_writer_draw_another(
    tmp_path, monkeypatch
) -> None:
    csv_bytes = _fixture_csv_text().encode("utf-8")
    payload = _zip_bytes(_fixture_csv_text())
    pin = dataclasses.replace(
        _pin_for_payload(payload), csv_sha256=hashlib.sha256(csv_bytes).hexdigest()
    )
    directory = tmp_path / "data"
    taken = _taken_partial(directory)
    tokens = iter([_TAKEN_TOKEN, "1" * 16])
    monkeypatch.setattr(snap_qc.secrets, "token_hex", lambda nbytes: next(tokens))

    extraction = snap_qc._extract_qc_csv(pin, payload, directory)

    assert extraction.path.read_bytes() == csv_bytes
    assert taken.read_bytes() == b"another writer's partial file\n"
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        [taken.name, "qc_pub_fy2024.csv"]
    )


def test_a_writer_stops_when_every_partial_name_it_draws_is_taken(
    tmp_path, monkeypatch
) -> None:
    payload = _zip_bytes(_fixture_csv_text())
    pin = _pin_for_payload(payload)
    directory = tmp_path / "data"
    taken = _taken_partial(directory)
    draws: list[int] = []

    def taken_token(nbytes: int) -> str:
        draws.append(nbytes)
        return _TAKEN_TOKEN

    monkeypatch.setattr(snap_qc.secrets, "token_hex", taken_token)
    with pytest.raises(FileExistsError, match="random partial-file names"):
        snap_qc._extract_qc_csv(pin, payload, directory)

    assert draws == [8] * snap_qc._PARTIAL_NAME_ATTEMPTS
    assert taken.read_bytes() == b"another writer's partial file\n"
    assert sorted(path.name for path in directory.iterdir()) == [taken.name]


def _printed_data_dir(message: str) -> str:
    """Return the ``--data-dir`` value of the fetch-puf command in ``message``.

    The value comes back as a POSIX shell would pass it, with its quoting
    removed.
    """
    prefix = "--archive-dir ARCHIVE --data-dir="
    start = message.index(prefix) + len(prefix)
    end = message.index(" from the repository root", start)
    (value,) = shlex.split(message[start:end])
    return value


@pytest.mark.parametrize(
    "cwd_error",
    [
        FileNotFoundError(errno.ENOENT, "working directory was removed"),
        PermissionError(errno.EACCES, "a directory above it denies search"),
        OSError(errno.ENAMETOOLONG, "working directory path too long"),
    ],
    ids=["removed", "unsearchable", "too-long"],
)
def test_a_missing_working_directory_keeps_the_csv_verification_error(
    tmp_path, monkeypatch, cwd_error
) -> None:
    directory = tmp_path / "-QC data"
    earlier = _earlier_csv(directory)
    monkeypatch.chdir(tmp_path)

    def missing_cwd():
        raise cwd_error

    with monkeypatch.context() as patch:
        patch.setattr(os, "getcwd", missing_cwd)
        with pytest.raises(QcCsvVerificationError, match="does not match") as excinfo:
            load_qc_units(2024, data_dir=Path(directory.name))

    assert excinfo.value.path == Path(directory.name) / earlier.name
    assert _printed_data_dir(str(excinfo.value)) == directory.name


def test_messages_quote_the_directory_and_name_the_year(
    tmp_path, monkeypatch, trust_csv
) -> None:
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    trust_csv(_write_fixture(trusted))
    stale_dir = tmp_path / "QC data"
    stale_dir.mkdir()
    (stale_dir / "qc_pub_fy2024.csv").write_text(_stale_text(), encoding="utf-8")
    empty = tmp_path / "empty QC data"
    empty.mkdir()
    _install_fake_requests(monkeypatch, on_get=_exploding_get)
    assert shlex.quote(str(stale_dir)) != str(stale_dir)

    with pytest.raises(QcCsvVerificationError) as excinfo:
        load_qc_units(2024, data_dir=stale_dir)
    message = str(excinfo.value)
    assert (
        "uv run scripts/snap_qc_replay.py fetch-puf --fiscal-year 2024 "
        f"--archive-dir ARCHIVE --data-dir={shlex.quote(str(stale_dir))} from the "
        "repository root (the command quotes the directory for a POSIX shell)."
    ) in message
    assert (
        f"fetch-puf reuses ARCHIVE/{SNAP_QC_PINS[2024].sha256}.zip only when that "
        "zip's sha256 matches the pin; otherwise it deletes any zip at that name "
        "and downloads the posting."
    ) in message
    assert "verification downloaded no replacement" in message
    assert "downloaded nothing" not in message

    with pytest.raises(FileNotFoundError) as excinfo:
        load_qc_units(2024, data_dir=empty)
    assert (
        "uv run scripts/snap_qc_replay.py fetch-puf --fiscal-year 2024 "
        f"--archive-dir ARCHIVE --data-dir={shlex.quote(str(empty))} from the "
        "repository root (the command quotes the directory for a POSIX shell)"
    ) in str(excinfo.value)

    # A relative directory, here one whose name starts with a dash, appears
    # by its absolute path joined to --data-dir=, so both the missing-file
    # and the mismatch command reach that directory from the repository root.
    (tmp_path / "-QC").mkdir()
    (tmp_path / "-QC stale").mkdir()
    (tmp_path / "-QC stale" / "qc_pub_fy2024.csv").write_text(
        _stale_text(), encoding="utf-8"
    )
    repository_root = tmp_path / "repository-root"
    repository_root.mkdir()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError) as excinfo:
        load_qc_units(2024, data_dir=Path("-QC"))
    missing = _printed_data_dir(str(excinfo.value))
    with pytest.raises(QcCsvVerificationError) as excinfo:
        load_qc_units(2024, data_dir=Path("-QC stale"))
    mismatched = _printed_data_dir(str(excinfo.value))
    monkeypatch.chdir(repository_root)
    for printed, name in ((missing, "-QC"), (mismatched, "-QC stale")):
        assert Path(printed).is_absolute(), printed
        assert Path(printed).samefile(tmp_path / name)

    with pytest.raises(QcCsvVerificationError) as excinfo:
        require_csv_pin(2023)
    assert (
        "From the repository root, run uv run scripts/snap_qc_replay.py fetch-puf "
        "--fiscal-year 2023 --archive-dir ARCHIVE --data-dir=DIR, which"
    ) in str(excinfo.value)
