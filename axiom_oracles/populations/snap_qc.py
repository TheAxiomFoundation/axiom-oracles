"""SNAP Quality Control public-use-file loader for administrative-grade parity.

The USDA SNAP Quality Control (QC) public-use file (PUF) holds a fiscal year's
monthly samples of active SNAP case reviews (no state had a stratified sample
in FY 2024; tech doc chapter III.A, Step 7, May PDF p.26). For every retained
review the file
carries a **constructed** benefit computation: Mathematica, under contract to
USDA, calculates the allotment ``FSBEN`` from the edited case record and the
fiscal year's parameters while editing the file (Step 12). The QC Minimodel
reads ``FSBEN`` as an input. ``FSBEN`` need not equal the benefit on the case
record: in the FY 2024 file it is within $5 of the issued benefit
(``RAWBEN``) for 556 of 856 Colorado units and of the reviewer-corrected
benefit (``BENFIX``) for 797. Replaying each unit's
inputs through an Axiom SNAP composition and comparing allotments (and stage
intermediates) against the QC-constructed values therefore tests whether Axiom
reproduces Mathematica's calculation from the edited inputs.

This module holds the loader, which pins each fiscal year's PUF (URL, zip
sha256, archive member and, once a maintainer records it, CSV sha256),
downloads and verifies it on demand, checks the CSV against its pin on every
load, parses the bytes it hashed with the standard-library :mod:`csv` reader
(each load reads the ~92 MB file whole
into memory), and projects each row into a :class:`QcUnit` — participating and
non-participating person records with per-source monthly income, the
household's shelter/utility/medical/dependent-care/child-support facts, the
categorical-eligibility and resource facts, and a :class:`QcExpected` holding
the QC-constructed benefit, income totals, deductions, screens, and error
finding. Units that use a separate benefit procedure (MFIP, SSI-CAP) are
excluded through a counted :class:`QcExclusionLog` rather than silently
dropped. The mapper/comparison harness lives in
:mod:`axiom_oracles.bridges.snap_qc_compare` (Lane B).

Fiscal-year gap
---------------
The loader refuses any fiscal year without a pin and offers no override. USDA
can replace a posting, as it replaced FY 2024 on 2026-08-18, and an unpinned
or moved file would then change the ground truth under a comparison without
notice. A pin can also record ``csv_sha256``, the sha256 of the CSV its zip
extracts to; the FY 2024 pin records one and the FY 2023 pin records none.
:func:`load_qc_units` refuses any year whose pin records no ``csv_sha256``.
For other years it checks the CSV against that hash before it reads a row, so
a CSV left on disk from an earlier posting stops the load.

Codebook citations
-------------------
Every mapped variable is cited to a page of the FY 2024 SNAP QC Technical
Documentation detailed codebook (Chapter V.B). Page numbers below are PDF pages
of that document (the ``===== PDF PAGE N =====`` markers in the archived
``tech-doc-full.txt``) in the May 2026 posting, where they equal the printed
page plus ten; in the August 2026 posting each is four pages later.

Case control and identification
    ``YRMONTH`` sample year+month (p74) -> ``yrmonth``;
    ``STATE`` FIPS code (p77) -> ``state_fips``;
    ``CERTHHSZ`` certified unit size (p75) -> ``certified_size``;
    ``HWGT`` monthly sample weight (p76) -> ``weight``;
    ``STATUS`` status of case error findings, 1/2/3 = correct/over/under (p74)
    -> ``expected.status``;
    ``AMTERR`` amount of benefit in error (p87) -> ``expected.error_amount``;
    ``MN_FIP`` MFIP participation (p73) and ``SSI_CAP`` SSI-CAP participation
    (p73) drive exclusions.

Person-level (i = 1..18)
    ``AGE`` age (p89) -> ``QcMember.age``;
    ``DIS`` disability, age <=59 (p89) and ``DIS64`` disability, age <=64 (p90)
    with age -> ``QcMember.elderly_or_disabled``.
    Earned income (the FSEARN components, p79): ``WAGES`` wages (p97),
    ``SLFEMP`` self-employment (p96), ``OTHERN`` other earned (p96),
    ``RENTMINC`` rental income when managing property >=20 h/wk (p96).
    Unearned income (the FSUNEARN components, p81): ``ALIMNY`` (p95),
    ``ANNUITY`` (p95), ``CONT`` contributions (p95), ``CSUPRT`` child support
    received (p95), ``DEEM`` deemed (p95), ``DIVER`` state diversion (p95),
    ``EDLOAN`` educational grants/loans (p95), ``ENERGY`` energy assistance
    (p95), ``FOSTER`` foster care (p95), ``GA`` general assistance (p95),
    ``GOVDIV`` (p95), ``GOVINTER`` (p95), ``GOVROY`` (p95), ``INTER`` interest
    (p96), ``OLDAGE`` (p96), ``OTHGOV`` other government (p96), ``OTHUN`` other
    unearned (p96), ``PENSION`` (p96), ``RENTINC`` passive rental (p96),
    ``SOCSEC`` Social Security (p96), ``SSI`` (p96), ``STRIKE`` (p96), ``SURV``
    survivor (p97), ``TANF`` (p97), ``TRUST`` (p97), ``UNEMP`` (p97), ``VET``
    veterans (p97), ``WCOMP`` workers' compensation (p97), ``UNK`` unknown
    source (p97), ``WGESUP`` wage supplementation (p97).

Household expenses and resources
    ``RENT`` rent/mortgage (p86) -> ``shelter_expense``;
    ``SUA1`` standard-utility-allowance usage (p86) -> ``utility_tier``
    (``SUA2`` proration, p86, does not change the tier);
    ``UTIL`` utility amount (p86) -> ``utility_amount`` — the QC-applied
    allowance, which the codebook notes SUA1 was edited for consistency with;
    when it disagrees with the tier's standard amount (an actual-expense or
    prorated allowance), the mapper treats ``UTIL`` as authoritative;
    ``FSMEDEXP`` reported medical expenses over $35 (p85) -> ``medical_expenses``;
    ``FSDEPDED`` dependent-care deduction (p84) -> ``dependent_care_expense``;
    ``FSCSEXP`` reported child-support payment (p84) -> ``child_support_expense``;
    ``LIQRESOR`` countable liquid assets (p82) -> ``liquid_resources``;
    ``CAT_ELIG`` categorical-eligibility status (p72) -> ``categorically_eligible``;
    ``HOMEDED`` homelessness indicator (p86; 1 = not homeless, 2 = homeless
    without the standard homeless shelter deduction, 3 = homeless receiving
    it, 4 = homeless applying actual expenses toward excess shelter) ->
    ``homeless`` (codes 2-4) and ``homeless_deduction_claimed`` (code 3;
    the constructed ``HOMELESS_DED`` is positive only for these units and
    ``FSSLTDED`` is zeroed for them by construction);
    ``HOMELESS_DED`` homeless shelter deduction applied (p86) ->
    ``homeless_deduction_amount`` — the whole-dollar deduction the Minimodel
    subtracted for ``HOMEDED = 3`` units, which jurisdictions whose
    composition takes a claimed-amount input (California) feed directly.

Expected (QC-constructed benefit computation)
    ``FSBEN`` final calculated benefit (p87) -> ``benefit``;
    ``FSGRINC`` final gross income (p79) -> ``gross_income``;
    ``FSNETINC`` final net income (p80) -> ``net_income``;
    ``FSSTDDED`` standard deduction (p85) -> ``standard_deduction``;
    ``FSERNDED`` earned-income deduction (p84) -> ``earned_income_deduction``;
    ``FSMEDDED`` medical deduction (p84) -> ``medical_deduction``;
    ``FSDEPDED`` dependent-care deduction (p84) -> ``dependent_care_deduction``;
    ``FSCSDED`` child-support deduction (p84) -> ``child_support_deduction``;
    ``FSSLTDED`` calculated excess shelter deduction (p85) -> ``shelter_deduction``;
    ``MINIMUM_BEN`` minimum benefit amount (p87) -> ``minimum_benefit``;
    ``FSMINBEN`` received minimum benefit (p87) -> ``received_minimum_benefit``;
    ``GROSSCRN`` gross income screen (p87) -> ``gross_screen``;
    ``NETSCRN`` net income screen (p88) -> ``net_screen``;
    ``FSGRTEST`` passes gross test (p87) -> ``passes_gross_test``;
    ``FSNETEST`` passes net test (p87) -> ``passes_net_test``.

Codebook ambiguities resolved
------------------------------
* ``shelter_deduction`` maps to **FSSLTDED**, not the reported ``SHELDED``.
  ``SHELDED`` (p86) is the reported, pre-edit shelter deduction and the
  codebook entry itself says "See FSSLTDED for the final value." FSSLTDED
  (p85) is the calculated excess shelter deduction that enters ``FSTOTDED``
  and the benefit formula, so it is the value an engine's excess-shelter
  deduction should reproduce (and the value that matches the worked example's
  672 shelter deduction).
* ``dependent_care_expense`` and ``expected.dependent_care_deduction`` both
  derive from ``FSDEPDED`` because SNAP deducts dependent-care costs one-for-one
  (no cap), so the deducted amount equals the expense; ``FSDEPDED`` is the
  edited value that enters ``FSTOTDED`` (``DPCOSTi`` is the per-person reported
  cost, which the codebook, p90, warns is inconsistent with ``FSDEPDED``).
* ``utility_tier`` derives from ``SUA1``, empirically cross-checked against the
  Colorado FY2024 ``UTIL`` amounts: SUA1 3/4/8 -> heating_cooling (HCSUA 560),
  5 -> limited (LUA 356), 6 -> telephone (91), 7 -> one_utility (single-utility
  67), 1 -> none (0). SUA1 2 ("actual expenses") and 9 ("other") have no
  standard-allowance equivalent and do not occur in the Colorado sample; they
  map to ``none`` (documented, dispositioned) rather than inventing a tier.

Member semantics (important for the mapper, Lane B)
---------------------------------------------------
``QcUnit.members`` holds every person slot with data (``FSAFILi`` or ``AGEi``
present), which includes non-participating members (e.g. an ineligible
noncitizen whose income is counted). This is deliberate: summing member
``earned_income()`` and ``unearned_income()`` reproduces the QC-constructed
``FSEARN``/``FSUNEARN`` exactly for every FY2024 row. It also means
``len(members)`` can exceed ``certified_size``: ``certified_size``
(``CERTHHSZ``) counts only participating members (``FSAFILi == 1``) and is what
governs the SNAP household size, so the mapper must use ``certified_size`` for
``household_size`` — never ``len(members)``. Every source column stays
available read-only on ``QcUnit.raw`` (a mapping proxy over the row) so
mismatch triage and disposition evidence can quote the exact QC record; the
memory cost is one wide row dict per loaded unit, acceptable at state scope
and worth revisiting before whole-file national runs.
"""

from __future__ import annotations

import contextlib
import csv
import errno
import hashlib
import io
import os
import secrets
import shlex
import stat
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import BinaryIO, Mapping
from urllib.parse import urlsplit

# ---------------------------------------------------------------------------
# Pins
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SnapQcPin:
    """A content pin for one fiscal year's SNAP QC public-use file.

    ``url`` names one ``snapqcdata.net`` CSV-zip posting, ``sha256`` the
    expected hash of the downloaded **zip**, ``archive_member`` the CSV name
    inside it, and ``csv_sha256`` the hash of that member once extracted
    (``None`` until a maintainer records it). The loader hashes the zip on
    every download, and on every load it hashes the CSV bytes it then parses,
    so a replaced posting, a corrupt transfer or a CSV left from another
    posting stops the load with an error.
    """

    fiscal_year: int
    url: str
    sha256: str
    archive_member: str
    csv_sha256: str | None = None


#: Verified pins (recorded 2026-07-08). The loader refuses any fiscal year
#: without a pin. USDA can replace a posting, as it replaced FY2024 on
#: 2026-08-18, so each pin names one posting by its URL and zip sha256, and
#: csv_sha256 names the CSV that zip extracts to. The loader refuses a CSV whose
#: sha256 differs from csv_sha256, and any CSV for a year whose pin records none.
SNAP_QC_PINS: dict[int, SnapQcPin] = {
    # FY2024 re-pinned 2026-09-22 to the August 18, 2026 re-posting, which
    # "replace[s] earlier versions posted in May 2026" with corrections to the
    # FYWGT and HWGT weighting variables (snapqcdata.net/datafiles). Diffed
    # against the May posting (zip sha256 0f3230a4...263f4, recorded
    # 2026-07-08): identical header (1,177 columns) and 44,891 rows in the same
    # order (STATE/YRMONTH/HHLDNO/CASE keys match position by position); only
    # HWGT and FYWGT (16,948 rows each) and HWGT_OLD and FYWGT_OLD (10,072 rows
    # each) changed. FSBEN and every input column are unchanged.
    2024: SnapQcPin(
        fiscal_year=2024,
        url="https://snapqcdata.net/sites/default/files/2026-08/qcfy2024_csv.zip",
        sha256="b8b29b8593f78aa51c48332c47d2d92fa5bbecf5346570acb45e26f2d9ebd2b5",
        archive_member="qc_pub_fy2024.csv",
        csv_sha256="e871a8e9caca0be72e2003b09bdf71e1d020984b52289d2b74c4c6b88c4f793b",
    ),
    # FY2023 has no CSV hash yet, so the loader refuses to load that year.
    2023: SnapQcPin(
        fiscal_year=2023,
        url="https://snapqcdata.net/sites/default/files/2025-03/qcfy2023_csv.zip",
        sha256="cf79d4d2152b332a4ebd26c49320e3d64fbf65b918b53168d50a52c7bea20648",
        archive_member="qc_pub_fy2023.csv",
    ),
}


#: The user agent a SNAP QC download sends: the project's name and site, not a
#: browser's. ``snapqcdata.net`` has refused clients that do not look like a
#: browser with HTTP 403. When it refuses this one, the download stops with
#: :class:`SnapQcDownloadRefused`, which asks for a stored copy of the pinned
#: zip. The loader tries no other identity and sends no referer. ``requests``
#: follows redirects, and each redirect hop gets the same label and no referer.
DOWNLOAD_USER_AGENT = "axiom-oracles-snap-qc/1 (+https://axiom.org)"

#: HTTP statuses that mean the host refused the client, not that the file moved.
_REFUSAL_STATUSES = frozenset({401, 403, 429})

#: What a refusal message prints for a URL :func:`_url_for_message` cannot render.
_UNPRINTABLE_URL = "<unprintable URL>"

#: Default on-disk cache for downloaded PUFs.
_CACHE_SUBPATH = Path(".cache/axiom-oracles/snap-qc")

#: Environment override: the directory the loader reads ``qc_pub_fy{YYYY}.csv``
#: from when no data_dir argument names one. The loader checks a CSV there
#: against its pin and stops when the directory lacks the file.
DATA_DIR_ENV_VAR = "AXIOM_SNAP_QC_DATA_DIR"

#: The setting name the loader's messages use for an explicit data_dir.
_DATA_DIR_ARGUMENT = "the data_dir argument"

_COPY_CHUNK_BYTES = 8 * 1024 * 1024

#: Random names a writer tries for its partial file before it gives up.
_PARTIAL_NAME_ATTEMPTS = 100


class QcCsvVerificationError(RuntimeError):
    """The loader could not match a SNAP QC CSV to its fiscal year's pin.

    ``path`` names the file (``None`` when the loader stopped before it looked
    for one), ``expected`` the CSV sha256 the pin records and ``actual`` the
    sha256 the loader computed (``None`` when it computed none). The loader
    raises it for a CSV whose hash differs from the pin, a year whose pin
    records no CSV hash, and an extraction whose member disagrees with the
    pin.
    """

    def __init__(
        self,
        message: str,
        *,
        path: Path | None,
        expected: str | None,
        actual: str | None,
    ) -> None:
        super().__init__(message)
        self.path = path
        self.expected = expected
        self.actual = actual


class SnapQcDownloadRefused(RuntimeError):
    """A pinned download ended on HTTP 401, 403 or 429.

    ``status`` is the HTTP status, ``url`` the pinned posting and
    ``response_url`` the full URL that answered with that status. The two can
    differ after a redirect, or in spelling alone, since ``requests``
    normalizes a URL before it sends it. They can also be equal after a
    redirect, when the last hop leads back to the posting.
    The message prints each URL without userinfo, path parameters, query or
    fragment (see :func:`_url_for_message`). The loader raises it once it has
    the final response's status, before it reads that response's body or
    keeps or extracts anything. It retries nothing: the remedy is a stored
    copy of the pinned zip.
    """

    def __init__(
        self, message: str, *, url: str, response_url: str, status: int
    ) -> None:
        super().__init__(message)
        self.url = url
        self.response_url = response_url
        self.status = status


@dataclass(frozen=True)
class QcCsvSource:
    """The file name, sha256 and size in bytes of the CSV one load read.

    ``file`` holds the base name alone, so reports that copy it carry no local
    directory.
    """

    file: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class QcCsvExtraction:
    """The CSV one extraction wrote, with the sha256 and byte count it computed.

    The extraction hashes and counts the member's bytes as it writes them, so
    a caller can report both without reading the file again.
    """

    path: Path
    sha256: str
    size_bytes: int


# ---------------------------------------------------------------------------
# Income source maps (drive both parsing and the earned/unearned helpers)
# ---------------------------------------------------------------------------

#: QcMember attribute -> per-person CSV column prefix for the four earned-income
#: sources (the FSEARN components; codebook p79).
EARNED_INCOME_SOURCES: dict[str, str] = {
    "wages": "WAGES",
    "self_employment": "SLFEMP",
    "other_earned": "OTHERN",
    "rental_self_employment": "RENTMINC",
}

#: QcMember attribute -> per-person CSV column prefix for the thirty
#: unearned-income sources (the FSUNEARN components; codebook p81).
UNEARNED_INCOME_SOURCES: dict[str, str] = {
    "alimony": "ALIMNY",
    "annuities": "ANNUITY",
    "contributions": "CONT",
    "child_support": "CSUPRT",
    "deemed": "DEEM",
    "diversion": "DIVER",
    "education": "EDLOAN",
    "energy_assistance": "ENERGY",
    "foster_care": "FOSTER",
    "general_assistance": "GA",
    "government_dividends": "GOVDIV",
    "government_interest": "GOVINTER",
    "government_royalties": "GOVROY",
    "interest": "INTER",
    "old_age": "OLDAGE",
    "other_government": "OTHGOV",
    "other_unearned": "OTHUN",
    "pension": "PENSION",
    "rental_passive": "RENTINC",
    "social_security": "SOCSEC",
    "ssi": "SSI",
    "striker": "STRIKE",
    "survivor": "SURV",
    "tanf": "TANF",
    "trust": "TRUST",
    "unemployment": "UNEMP",
    "veterans": "VET",
    "workers_compensation": "WCOMP",
    "unknown_source": "UNK",
    "wage_supplementation": "WGESUP",
}


# ---------------------------------------------------------------------------
# Utility tier
# ---------------------------------------------------------------------------


class UtilityTier(Enum):
    """Which standard utility allowance a unit uses, derived from ``SUA1``."""

    HEATING_COOLING = "heating_cooling"
    LIMITED = "limited"
    ONE_UTILITY = "one_utility"
    TELEPHONE = "telephone"
    NONE = "none"


#: ``SUA1`` code (codebook p86) -> tier. Codes 3/4/8 are HCSUA variants; 5 is the
#: lower/limited standard; 6 is telephone-only; 7 is individual/single-utility
#: standards; 1 is no utilities. Codes 2 ("actual expenses") and 9 ("other")
#: carry no standard allowance and do not occur in the Colorado sample, so they
#: fall to ``NONE`` (see the module docstring).
_SUA1_TO_UTILITY_TIER: dict[int, UtilityTier] = {
    1: UtilityTier.NONE,
    2: UtilityTier.NONE,
    3: UtilityTier.HEATING_COOLING,
    4: UtilityTier.HEATING_COOLING,
    5: UtilityTier.LIMITED,
    6: UtilityTier.TELEPHONE,
    7: UtilityTier.ONE_UTILITY,
    8: UtilityTier.HEATING_COOLING,
    9: UtilityTier.NONE,
}


def _utility_tier_from_sua1(sua1: int | None) -> UtilityTier:
    if sua1 is None:
        return UtilityTier.NONE
    return _SUA1_TO_UTILITY_TIER.get(sua1, UtilityTier.NONE)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QcMember:
    """One person record within a QC unit.

    ``age`` is ``None`` when the review did not report it. The per-source
    monthly income fields default to ``0.0`` (a missing income cell means no
    income of that source, matching how the QC unit-income aggregates
    blind-sum the person slots). ``elderly_or_disabled`` is true when the member
    is age 60 or older or is flagged disabled (``DISi`` or ``DIS64_i``).
    """

    index: int
    age: int | None
    elderly_or_disabled: bool
    # Earned-income sources (FSEARN components).
    wages: float = 0.0
    self_employment: float = 0.0
    other_earned: float = 0.0
    rental_self_employment: float = 0.0
    # Unearned-income sources (FSUNEARN components).
    alimony: float = 0.0
    annuities: float = 0.0
    contributions: float = 0.0
    child_support: float = 0.0
    deemed: float = 0.0
    diversion: float = 0.0
    education: float = 0.0
    energy_assistance: float = 0.0
    foster_care: float = 0.0
    general_assistance: float = 0.0
    government_dividends: float = 0.0
    government_interest: float = 0.0
    government_royalties: float = 0.0
    interest: float = 0.0
    old_age: float = 0.0
    other_government: float = 0.0
    other_unearned: float = 0.0
    pension: float = 0.0
    rental_passive: float = 0.0
    social_security: float = 0.0
    ssi: float = 0.0
    striker: float = 0.0
    survivor: float = 0.0
    tanf: float = 0.0
    trust: float = 0.0
    unemployment: float = 0.0
    veterans: float = 0.0
    workers_compensation: float = 0.0
    unknown_source: float = 0.0
    wage_supplementation: float = 0.0

    def earned_income(self) -> float:
        """Sum of the member's earned-income sources (reproduces FSEARN)."""
        return sum(getattr(self, attr) for attr in EARNED_INCOME_SOURCES)

    def unearned_income(self) -> float:
        """Sum of the member's unearned-income sources (reproduces FSUNEARN)."""
        return sum(getattr(self, attr) for attr in UNEARNED_INCOME_SOURCES)


@dataclass(frozen=True)
class QcExpected:
    """The QC-constructed benefit computation the replay scores a unit against.

    Every field is a variable Mathematica constructs while editing the file,
    except ``dependent_care_deduction`` (``FSDEPDED``, a reported deduction the
    editing adjusts) and the reviewer's error finding in
    ``status``/``error_amount``. A value is ``None`` when the source column is
    coded missing for the unit; for the loaded (non-excluded) population these
    are populated.
    """

    benefit: float | None
    gross_income: float | None
    net_income: float | None
    standard_deduction: float | None
    earned_income_deduction: float | None
    medical_deduction: float | None
    dependent_care_deduction: float | None
    child_support_deduction: float | None
    shelter_deduction: float | None
    minimum_benefit: float | None
    received_minimum_benefit: bool | None
    gross_screen: float | None
    net_screen: float | None
    passes_gross_test: bool | None
    passes_net_test: bool | None
    status: int | None
    error_amount: float | None


@dataclass(frozen=True)
class QcUnit:
    """A single SNAP QC case review projected into oracle inputs + QC values."""

    case_id: str
    fiscal_year: int
    yrmonth: int
    state_fips: int
    certified_size: int | None
    members: tuple[QcMember, ...]
    shelter_expense: float | None
    utility_tier: UtilityTier
    utility_amount: float | None
    medical_expenses: float | None
    dependent_care_expense: float | None
    child_support_expense: float | None
    homeless: bool | None
    homeless_deduction_claimed: bool | None
    #: Unit-level elderly-or-disabled status from the file's own constructed
    #: counts (FSNELDER, elderly members in the unit, PDF p.79; FSNDIS,
    #: non-elderly members with disabilities in the unit, PDF p.79). This is
    #: authoritative over any member-derived flag: ``members`` includes
    #: non-participants whose income counts but whose age or disability does
    #: not confer unit status (observed on real rows).
    unit_has_elderly_or_disabled: bool | None
    categorically_eligible: bool | None
    liquid_resources: float | None
    weight: float | None
    expected: QcExpected
    raw: Mapping[str, str]
    #: The homeless shelter deduction the Minimodel applied (``HOMELESS_DED``,
    #: whole dollars; positive only for ``HOMEDED = 3`` units). Jurisdictions
    #: whose composition takes a claimed-amount input (California's
    #: ``snap_claimed_homeless_shelter_deduction``) feed this directly.
    #: Declared last with a default so existing constructors stay valid.
    homeless_deduction_amount: float | None = None

    def earned_income(self) -> float:
        """Total earned income across members (reproduces FSEARN)."""
        return sum(member.earned_income() for member in self.members)

    def unearned_income(self) -> float:
        """Total unearned income across members (reproduces FSUNEARN)."""
        return sum(member.unearned_income() for member in self.members)


# ---------------------------------------------------------------------------
# Exclusion log
# ---------------------------------------------------------------------------

#: Unit uses the Minnesota Family Investment Program benefit procedure (MN_FIP).
EXCLUSION_MFIP = "mfip"
#: Unit uses an SSI Combined Application Project benefit procedure. NYSCAP
#: (``SSI_CAP = 4``) is *not* excluded: unlike the standard-benefit and
#: standardized-shelter CAPs, NYSCAP units "went through the standard editing
#: process that non-SSI-CAP households undergo" (FY 2024 tech doc chapter III,
#: SSI-CAP benefit calculations, PDF p.42) and "all SNAP deductions apply" to
#: them (chapter IV footnote 36, PDF p.50), so their FSBEN comes from the same
#: file-editing benefit calculation as non-CAP units.
EXCLUSION_SSI_CAP = "ssi_cap"
#: Data-quality guard: no constructed benefit to replay (FSBEN missing or 0).
EXCLUSION_MISSING_BENEFIT = "missing_benefit"
#: Data-quality guard: no certified unit size to drive household_size.
EXCLUSION_MISSING_SIZE = "missing_certified_size"

#: Human-readable descriptions for :meth:`QcExclusionLog.summary`.
_EXCLUSION_DESCRIPTIONS = {
    EXCLUSION_MFIP: "MFIP unit (separate benefit procedure; MN_FIP=1)",
    EXCLUSION_SSI_CAP: (
        "SSI-CAP unit (separate benefit procedure; SSI_CAP not in {0, 4} — "
        "NYSCAP follows the regular benefit determination and is kept)"
    ),
    EXCLUSION_MISSING_BENEFIT: "no constructed benefit (FSBEN missing or 0)",
    EXCLUSION_MISSING_SIZE: "no certified unit size (CERTHHSZ missing or 0)",
}


@dataclass
class QcExclusionLog:
    """Counts every unit dropped from a load, by reason, alongside the kept count.

    Each excluded unit is counted once, under the first matching reason in the
    priority order MFIP -> SSI-CAP -> missing-benefit, so the per-reason counts
    sum to :attr:`total_excluded` and ``total_loaded + total_excluded`` equals
    the number of in-scope rows scanned. Rows filtered out by the requested
    ``state_fips``/``months`` scope are out of scope and are not counted here.
    :func:`load_qc_units` sets ``source`` to the name, sha256 and size of the
    CSV it read.
    """

    counts: Counter[str] = field(default_factory=Counter)
    total_loaded: int = 0
    source: QcCsvSource | None = None

    def record_loaded(self) -> None:
        self.total_loaded += 1

    def record_excluded(self, reason: str) -> None:
        self.counts[reason] += 1

    @property
    def total_excluded(self) -> int:
        return sum(self.counts.values())

    def summary(self) -> str:
        lines = [
            f"Loaded {self.total_loaded} units; "
            f"excluded {self.total_excluded}."
        ]
        for reason, count in sorted(self.counts.items()):
            description = _EXCLUSION_DESCRIPTIONS.get(reason, reason)
            lines.append(f"  {count:>7,d}  {description}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Cell parsing helpers (missing "." -> None)
# ---------------------------------------------------------------------------


def _cell(value: str | None) -> str | None:
    """Return a stripped cell, or ``None`` for a missing (``.``) or empty cell."""
    if value is None:
        return None
    stripped = value.strip()
    if stripped in {"", "."}:
        return None
    return stripped


def _num(value: str | None) -> float | None:
    cell = _cell(value)
    return None if cell is None else float(cell)


def _int(value: str | None) -> int | None:
    cell = _cell(value)
    # Some numeric codes are stored with a trailing ".0"; go through float.
    return None if cell is None else int(float(cell))


def _flag(value: str | None) -> bool | None:
    """Interpret a 0/1 indicator cell as a bool, missing as ``None``."""
    code = _int(value)
    return None if code is None else code == 1


# ---------------------------------------------------------------------------
# Download / cache resolution
# ---------------------------------------------------------------------------


def _cache_dir() -> Path:
    return Path.home() / _CACHE_SUBPATH


def _csv_name(fiscal_year: int) -> str:
    return f"qc_pub_fy{fiscal_year}.csv"


def qc_csv_sha256(path: str | Path) -> str:
    """Return the sha256 of the file at ``path``, reading it in chunks.

    Each call reads the whole file again; the module keeps no digests.
    """
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _csv_location(
    fiscal_year: int, data_dir: str | Path | None
) -> tuple[Path, str | None]:
    """Return the CSV path the loader reads and the setting that named its directory.

    The ``data_dir`` argument comes first, then :data:`DATA_DIR_ENV_VAR`; an
    empty string counts as unset. The setting comes back as ``None`` for the
    default cache.
    """
    name = _csv_name(fiscal_year)
    if data_dir:
        return Path(data_dir).expanduser() / name, _DATA_DIR_ARGUMENT
    env_dir = os.environ.get(DATA_DIR_ENV_VAR)
    if env_dir:
        return Path(env_dir).expanduser() / name, DATA_DIR_ENV_VAR
    return _cache_dir() / name, None


def qc_csv_path(fiscal_year: int, data_dir: str | Path | None = None) -> Path:
    """Return the path :func:`load_qc_units` reads for ``fiscal_year``.

    It checks no pin and touches no file, so a probe can call it for any year.
    """
    return _csv_location(fiscal_year, data_dir)[0]


def _verify_sha256(data: bytes, *, expected: str, source: str) -> None:
    """Raise unless ``data`` hashes to ``expected`` (loud integrity gate)."""
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise RuntimeError(
            f"SNAP QC file {source} failed its sha256 check: expected "
            f"{expected}, got {actual}. The pinned snapqcdata.net posting was "
            "moved or the download is corrupt — refusing to run a comparison "
            "against an unverified ground truth. Delete the cached download and "
            "retry, or update SNAP_QC_PINS if this is an intended, verified "
            "re-pin."
        )


def _fetch_verified_archive(pin: SnapQcPin) -> bytes:
    """Download a pinned PUF zip and return its bytes once they pass the pin.

    ``requests`` follows redirects and sends each hop the same label and no
    referer. The GET streams (``stream=True``), and ``requests`` streams every
    hop, but it reads the body of each redirect response before it sends the
    next GET, so only the final response's body stays unread until the call
    has its status. A refusal status (401, 403 or 429) raises
    :class:`SnapQcDownloadRefused` without reading that body, so a refusal
    whose body breaks off still reports its status and remedy. The final
    response can come from a URL other than the pin's; when the response's
    ``history`` records a redirect, the refusal names both. Any other error
    status raises ``requests.HTTPError`` with the status and the final URL
    from :func:`_url_for_message`. The exception keeps the original response.
    A success reads the whole body and checks it against the pin's zip sha256.
    The ``with`` block closes the response either way.

    ``requests`` is imported lazily inside this function so the rest of the
    loader (and its tests) never require the dependency at import time and can
    patch it through :mod:`sys.modules`, mirroring
    :mod:`axiom_oracles.populations.populace_us`.
    """
    import requests

    with requests.get(
        pin.url,
        headers={"User-Agent": DOWNLOAD_USER_AGENT},
        timeout=300,
        stream=True,
    ) as response:
        status = response.status_code
        if status in _REFUSAL_STATUSES:
            raise SnapQcDownloadRefused(
                _refused_message(
                    pin, status, response.url, redirected=bool(response.history)
                ),
                url=pin.url,
                response_url=response.url,
                status=status,
            )
        try:
            response.raise_for_status()
        except requests.HTTPError as error:
            # Replace the message in place so no chained error prints the raw URL.
            _, url = _url_for_message(response.url)
            error.args = (f"HTTP {status} for {url}",)
            raise
        payload = response.content
    _verify_sha256(payload, expected=pin.sha256, source=pin.url)
    return payload


def _url_for_message(url: object) -> tuple[str, str]:
    """Return a URL's host and its ``scheme://host[:port]/path`` form for a message.

    A redirect can carry credentials or a session identifier in its URL, and
    an HTTP error message reaches stderr and CI logs. The form drops the userinfo
    (``user:password@``), the query and the fragment, and cuts each path
    segment at its first ``;``, where a server can put a session parameter.
    It keeps the scheme, the host (an IPv6 address inside its brackets), the
    port and the path as sent, percent escapes included, so a token inside a
    plain path segment still prints. The call never raises: for a value that
    is not a plain ``str``, that ``urlsplit`` rejects, that has no scheme or host,
    whose port is not a number from 0 to 65535, or that renders with a
    character that is not printable, it returns :data:`_UNPRINTABLE_URL` as
    both host and form.
    """
    unprintable = (_UNPRINTABLE_URL, _UNPRINTABLE_URL)
    # A subclass can override what urlsplit calls, its hash for one.
    if type(url) is not str:
        return unprintable
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return unprintable
    if not parts.scheme or not host:
        return unprintable
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    path = "/".join(segment.split(";", 1)[0] for segment in parts.path.split("/"))
    shown = f"{parts.scheme}://{netloc}{path}"
    if not shown.isprintable():
        return unprintable
    return host, shown


def _refused_message(
    pin: SnapQcPin, status: int, response_url: str, *, redirected: bool
) -> str:
    """Explain a refused download and name the stored-copy remedies that work.

    ``redirected`` says whether ``requests`` followed a redirect to reach the
    refusing response, which its ``history`` records. Only then does the
    message say so and name the URL that answered apart from the pinned
    posting, since ``requests`` can also respell a URL without a redirect (it
    decodes ``%7E`` to ``~``, for example). The message prints each URL
    through :func:`_url_for_message`. It offers a directory that holds the
    CSV as a remedy only for a pin that records ``csv_sha256``, because the
    loader refuses every CSV for a year whose pin records none
    (:func:`require_csv_pin`).
    """
    year = pin.fiscal_year
    responder, answered = _url_for_message(response_url)
    posting = _url_for_message(pin.url)[1]
    if not redirected:
        refusal = (
            f"{responder} refused the FY{year} download of {posting} with "
            f"HTTP {status}."
        )
    else:
        refusal = (
            f"The FY{year} download of the pinned posting {posting} was "
            f"redirected to {answered}, and {responder} refused it with "
            f"HTTP {status}."
        )
    remedy = (
        "Use a stored copy of the pinned zip instead: put a zip whose sha256 is "
        f"{pin.sha256} at ARCHIVE/{pin.sha256}.zip and run "
        f"{_fetch_puf_command(year, None)} from the repository root."
    )
    if pin.csv_sha256 is None:
        remedy += (
            " That command checks the zip against the pin, extracts "
            f"{_csv_name(year)} into DIR without a download and prints the "
            f"CSV's sha256. The pin records no csv_sha256 for FY{year}, so the "
            f"loader reads no FY{year} CSV until a maintainer records that hash "
            "in SNAP_QC_PINS."
        )
    else:
        remedy += (
            " That command checks the zip against the pin and the extracted CSV "
            "against the pin's csv_sha256, without a download. Then pass DIR "
            f"as data_dir or set {DATA_DIR_ENV_VAR} to it. A directory that "
            f"already holds a {_csv_name(year)} whose sha256 is "
            f"{pin.csv_sha256} works the same way, with no fetch-puf run."
        )
    return (
        f"{refusal} SNAP QC downloads name themselves {DOWNLOAD_USER_AGENT!r} "
        "and do not pose as a browser, so the download stops here and the "
        f"loader retries nothing. {remedy}"
    )


def _exclusive_partial(target: Path) -> tuple[int, Path]:
    """Create an empty hidden file beside ``target``; return its descriptor and path.

    The file's name carries 16 random hex digits from :mod:`secrets`, and
    ``O_EXCL`` makes the create fail when the name already exists, so two
    writers, in two processes or two threads of one process, never write the
    same partial file; on a clash the call draws another name, up to
    :data:`_PARTIAL_NAME_ATTEMPTS` times. The call asks for mode 0666, and
    the process umask removes bits from it, so the partial file takes the
    mode the process gives any new file: 0644 under umask 022 in a directory
    without a default ACL, since a directory's default ACL can also shape a
    new file's access. The file keeps that mode when a rename publishes it.
    The caller owns the raw descriptor: it wraps the descriptor in a file
    object with ``closefd=False``, so the wrapper never closes it, and closes
    it once, through :func:`_close_descriptor`, in its own ``finally``.
    """
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        # Native Windows translates line endings in a descriptor opened
        # without O_BINARY; the flag is 0 on POSIX.
        | getattr(os, "O_BINARY", 0)
    )
    for _ in range(_PARTIAL_NAME_ATTEMPTS):
        partial = target.with_name(f".{target.name}.{secrets.token_hex(8)}.partial")
        try:
            return os.open(partial, flags, 0o666), partial
        except FileExistsError:
            continue
    raise FileExistsError(
        f"{_PARTIAL_NAME_ATTEMPTS} random partial-file names beside {target} "
        "already exist, so the writer created none."
    )


def _stream_member(member: BinaryIO, digest, handle: BinaryIO | None = None) -> int:
    """Read ``member`` in chunks into ``digest`` and return the byte count.

    When the caller passes ``handle``, the call also writes each chunk to it.
    The chunks keep the ~92 MB member out of memory; the caller already holds
    the compressed payload for its sha256 check.
    """
    size = 0
    while chunk := member.read(_COPY_CHUNK_BYTES):
        digest.update(chunk)
        size += len(chunk)
        if handle is not None:
            handle.write(chunk)
    return size


def _close_descriptor(fd: int) -> None:
    """Close a raw descriptor that an extraction opened."""
    os.close(fd)


def _names_checked_file(found: os.stat_result, checked: os.stat_result) -> bool:
    """Whether ``found`` is a regular file with the device and inode of ``checked``."""
    return stat.S_ISREG(found.st_mode) and (found.st_dev, found.st_ino) == (
        checked.st_dev,
        checked.st_ino,
    )


def _refresh_qc_csv(
    pin: SnapQcPin, payload: bytes, destination: Path, existing: os.stat_result
) -> QcCsvExtraction:
    """Rewrite the regular file at ``destination`` in place with the pinned member.

    ``existing`` holds the :func:`os.lstat` result that found the regular
    file. Pass 1 streams the member once, computes its sha256 and byte count,
    and writes nothing. When the pin records ``csv_sha256`` and the member
    hashes to another value, the call raises :class:`QcCsvVerificationError`
    and the file keeps its bytes. Pass 2 opens the existing file for writing,
    with no create and no truncate, with ``O_NOFOLLOW`` where the platform
    defines it, and with ``O_NONBLOCK`` where it defines that, so a FIFO put
    at the name after the lstat cannot hold the open until a reader arrives.
    A Linux lease can make that open fail with ``EWOULDBLOCK``. When the name
    still holds the checked regular file, the refresh pins the inode with an
    ``O_PATH`` descriptor and retries through procfs without ``O_NONBLOCK``.
    It checks the name again after waiting for the lease and before writing.
    When the open fails and the name no longer holds the file ``existing``
    records, the call raises :class:`OSError` saying the name changed. It
    then checks that the descriptor names a regular file with the device and
    inode number that ``existing`` records; when it names another file, the
    call raises :class:`OSError` before it writes. Otherwise it clears
    ``O_NONBLOCK`` on the descriptor, so the writes block as they would
    without it, truncates the file and streams the member into it again
    through one file object, hashing and counting the bytes as it writes them.
    Before it closes the descriptor, it checks with :func:`os.lstat` that the
    name still names a regular file with the descriptor's device and inode
    number, and raises :class:`OSError` when the name changed after the open.
    So the name still named the written file when the call checked it, just
    before closing it; a swap after that check, before the call returns, goes
    unseen here. The check covers the name alone: it cannot stop another
    writer that opened the same file from changing its bytes, and the
    loader's hash check on every read keeps such bytes from the parser.
    The file keeps its inode, so its owner, group, ordinary permission bits,
    ACLs and hard links stay as they were; the filesystem may clear its
    set-user-ID and set-group-ID bits on the write, as it may on any in-place
    write. The refresh needs write permission on the
    file, not on the directory. Once the truncate succeeds, a rewrite that
    stops before it writes every byte leaves an incomplete copy whose bytes
    fail the loader's hash check, so :func:`open_verified_qc_csv` and
    :func:`load_qc_units` refuse it until another ``fetch-puf`` run rewrites
    it. When pass 2 hashes or counts other bytes than pass 1, the call raises
    :class:`QcCsvVerificationError`, since the file then holds bytes that the
    loader refuses.
    """
    flags = os.O_WRONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    nonblock = getattr(os, "O_NONBLOCK", 0)
    flags |= nofollow | nonblock
    changed = (
        f"The CSV name {destination} changed during the refresh: it no longer "
        "names the regular file the refresh checked, so the extraction wrote "
        "nothing. Run fetch-puf again."
    )
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        digest = hashlib.sha256()
        with archive.open(pin.archive_member) as member:
            size = _stream_member(member, digest)
        actual = digest.hexdigest()
        if pin.csv_sha256 is not None and actual != pin.csv_sha256:
            raise QcCsvVerificationError(
                f"The FY{pin.fiscal_year} zip matched its pin, but its member "
                f"{pin.archive_member} hashes to sha256 {actual} and the pin's "
                f"csv_sha256 names {pin.csv_sha256}. The extraction left "
                f"{destination} unchanged. Correct csv_sha256 in SNAP_QC_PINS.",
                path=destination,
                expected=pin.csv_sha256,
                actual=actual,
            )
        # O_NOFOLLOW, where the platform defines it, makes the open refuse a
        # symlink at the name, and O_NONBLOCK makes an open of a FIFO with no
        # reader fail at once instead of waiting; the fstat check below is
        # the guard on all platforms.
        retried = False
        try:
            fd = os.open(destination, flags)
        except OSError as exc:
            try:
                still_checked = _names_checked_file(os.lstat(destination), existing)
            except FileNotFoundError:
                still_checked = False
            except OSError:
                still_checked = None
            if still_checked is False:
                raise OSError(changed) from exc
            if not (
                still_checked
                and nonblock
                and exc.errno == errno.EWOULDBLOCK
                and hasattr(os, "O_PATH")
            ):
                raise
            # O_PATH opens a swapped-in FIFO without waiting. Its descriptor
            # keeps the checked inode available for the blocking open.
            path_fd = os.open(destination, os.O_PATH | nofollow)
            try:
                if not _names_checked_file(os.fstat(path_fd), existing):
                    raise OSError(changed)
                fd = os.open(
                    f"/proc/self/fd/{path_fd}", flags & ~(nonblock | nofollow)
                )
            finally:
                os.close(path_fd)
            retried = True
        try:
            opened = os.fstat(fd)
            if not _names_checked_file(opened, existing):
                raise OSError(changed)
            if retried:
                try:
                    current = os.lstat(destination)
                except FileNotFoundError as exc:
                    raise OSError(changed) from exc
                if not _names_checked_file(current, opened):
                    raise OSError(changed)
            elif nonblock:
                # The descriptor names the checked regular file, so the
                # writes below block as they would without the flag.
                os.set_blocking(fd, True)
            os.ftruncate(fd, 0)
            rewritten = hashlib.sha256()
            with (
                archive.open(pin.archive_member) as member,
                open(fd, "wb", closefd=False) as handle,
            ):
                written = _stream_member(member, rewritten, handle)
            # The descriptor is still open here, so no other file can take
            # its inode number while the call checks the name.
            try:
                now = os.lstat(destination)
            except FileNotFoundError:
                now = None
            if now is None or not _names_checked_file(now, opened):
                raise OSError(
                    f"The CSV name {destination} changed after the refresh "
                    "opened it: the refresh wrote to the file it opened, and "
                    "the name no longer names that file, so the extraction "
                    "cannot say what the name holds. Run fetch-puf again."
                )
        finally:
            _close_descriptor(fd)
    if (rewritten.hexdigest(), written) != (actual, size):
        raise QcCsvVerificationError(
            f"The refresh of {destination} wrote {written} bytes with sha256 "
            f"{rewritten.hexdigest()} after it verified {size} bytes with sha256 "
            f"{actual}, so the file now holds bytes that the loader will refuse. "
            "Run fetch-puf again.",
            path=destination,
            expected=pin.csv_sha256,
            actual=rewritten.hexdigest(),
        )
    return QcCsvExtraction(path=destination, sha256=actual, size_bytes=size)


def _extract_qc_csv(
    pin: SnapQcPin, payload: bytes, directory: Path
) -> QcCsvExtraction:
    """Write the pinned member of a verified zip to ``qc_pub_fy{YYYY}.csv``.

    When that name in ``directory`` already holds a regular file,
    :func:`_refresh_qc_csv` rewrites the file in place, keeping its inode.
    When the name holds nothing, a symlink, or another file that is not a
    regular file, the call writes a new file. It creates the sha256 and opens
    the archive member before it creates a hidden partial file that it alone
    writes (see :func:`_exclusive_partial`), so a failure in either step
    leaves no partial file behind. The member streams into the partial file
    while the sha256 and a byte count run over its bytes. When the pin
    records ``csv_sha256`` and the bytes hash to another value, the call
    raises :class:`QcCsvVerificationError`. The call closes the partial
    file's descriptor once, whether or not the write succeeds. When wrapping
    the descriptor, reading the member, writing or closing the partial file,
    the pin check or the rename raises, the call tries to delete its partial
    file before the error propagates; when that delete fails, its error
    propagates instead and the partial file stays.
    Otherwise the call renames the partial file onto the name, so the new
    file replaces a symlink there and the symlink's target keeps its bytes.
    The new file takes the mode the process gives any new file. Either way
    the call returns the path with the digest and byte count it computed. It
    records nothing for later reads, so every load hashes the file again.
    """
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / _csv_name(pin.fiscal_year)
    try:
        existing = os.lstat(destination)
    except FileNotFoundError:
        existing = None
    if existing is not None and stat.S_ISREG(existing.st_mode):
        return _refresh_qc_csv(pin, payload, destination, existing)
    digest = hashlib.sha256()
    with (
        zipfile.ZipFile(io.BytesIO(payload)) as archive,
        archive.open(pin.archive_member) as member,
    ):
        fd, partial = _exclusive_partial(destination)
        try:
            try:
                with open(fd, "wb", closefd=False) as handle:
                    size = _stream_member(member, digest, handle)
            finally:
                _close_descriptor(fd)
            actual = digest.hexdigest()
            if pin.csv_sha256 is not None and actual != pin.csv_sha256:
                raise QcCsvVerificationError(
                    f"The FY{pin.fiscal_year} zip matched its pin, but its member "
                    f"{pin.archive_member} hashes to sha256 {actual} and the pin's "
                    f"csv_sha256 names {pin.csv_sha256}. The extraction added no "
                    f"file to {directory}. Correct csv_sha256 in SNAP_QC_PINS.",
                    path=destination,
                    expected=pin.csv_sha256,
                    actual=actual,
                )
            extraction = QcCsvExtraction(
                path=destination, sha256=actual, size_bytes=size
            )
            os.replace(partial, destination)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    return extraction


def _download_qc_csv(pin: SnapQcPin, cache_dir: Path) -> Path:
    """Download, verify, and extract a pinned PUF; return the local CSV path."""
    return _extract_qc_csv(pin, _fetch_verified_archive(pin), cache_dir).path


@contextlib.contextmanager
def _cache_lock(destination: Path) -> Iterator[None]:
    """Hold an exclusive lock on a lock file beside ``destination``.

    The lock file, ``.qc_pub_fy{YYYY}.csv.lock``, stays in the directory.
    :func:`fcntl.flock` ties the lock to this call's open file, so a loader in
    another process, or in another thread of this one, waits until this call
    releases it. The call opens the lock file write-only, so an existing lock
    file that grants write access alone still works. It opens the file with
    ``O_NOFOLLOW`` and ``O_NONBLOCK`` and raises an error that names the lock
    file when that name holds a symlink or anything else that is not a
    regular file, so a symlink at that name cannot make the call create or
    open a file elsewhere, and a FIFO there cannot hold the open until a
    reader arrives. On a platform that provides :mod:`fcntl` but no
    ``os.O_NOFOLLOW``, the call raises an error that names the lock file
    before it creates the directory or any file, so the loader downloads
    nothing there. On a platform without :mod:`fcntl`, such as native Windows,
    the call takes no lock and creates no lock file, so loaders that start
    together on an empty cache there can each download the posting; the
    caller still checks for the CSV again inside the block.
    """
    try:
        import fcntl  # POSIX; imported here so the rest of the module imports anywhere
    except ImportError:
        fcntl = None

    lock_path = destination.with_name(f".{destination.name}.lock")
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if fcntl is not None and nofollow is None:
        raise OSError(
            f"This platform provides fcntl but no os.O_NOFOLLOW, so the loader "
            f"cannot open the lock file {lock_path} without following a symlink, "
            "and it neither locks nor downloads. Write a verified extraction "
            "with fetch-puf and pass its directory as data_dir or set "
            f"{DATA_DIR_ENV_VAR} to it."
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    refusal = (
        f"{lock_path} is a symlink or another file that is not a regular file, "
        "so the loader neither locks on it nor downloads beside it. Remove it "
        "and load again."
    )
    # O_NONBLOCK keeps a FIFO at the name from holding the open until a reader
    # arrives; flock still waits, since only LOCK_NB makes it return early.
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | nofollow
        | os.O_NONBLOCK
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(lock_path, flags, 0o666)
    except OSError as exc:
        try:
            nonregular = not stat.S_ISREG(os.lstat(lock_path).st_mode)
        except OSError:
            nonregular = False
        if nonregular:
            raise OSError(refusal) from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(refusal)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _fetch_puf_command(fiscal_year: int, data_dir: Path | None) -> str:
    """Return the ``fetch-puf`` command that writes a verified CSV to ``data_dir``.

    The command runs from the repository root with the repository's ``uv run``
    launcher. It names ``data_dir`` by its absolute path, joined to the
    working directory of the process that builds the message when the
    caller gave a relative one, so the command reaches the same directory
    from the repository root. If the working directory cannot be read,
    for example because it was removed or a directory above it denies
    search, the command uses the path as given. It quotes that path for a POSIX
    shell and joins it to ``--data-dir=``, so a value that starts with ``-``
    stays the option's value. With ``data_dir`` None the command names the
    placeholder ``DIR``.
    """
    if data_dir is not None:
        try:
            data_dir = data_dir.absolute()
        except OSError:
            pass
    value = "DIR" if data_dir is None else shlex.quote(str(data_dir))
    return (
        "uv run scripts/snap_qc_replay.py fetch-puf "
        f"--fiscal-year {fiscal_year} --archive-dir ARCHIVE --data-dir={value}"
    )


def _pin_for(fiscal_year: int) -> SnapQcPin:
    """Return the fiscal year's pin, refusing unpinned years outright."""
    pin = SNAP_QC_PINS.get(fiscal_year)
    if pin is None:
        raise ValueError(
            f"No SNAP QC pin for fiscal year {fiscal_year}. Years with ZIP "
            f"pins: {sorted(SNAP_QC_PINS)}. Add a verified SnapQcPin "
            "(url, zip sha256, archive member and csv_sha256) to SNAP_QC_PINS "
            "to load another year. The loader has no unpinned-load override, "
            "because USDA can replace a posting and an unpinned file could "
            "change the ground truth without notice."
        )
    return pin


def require_csv_pin(fiscal_year: int) -> SnapQcPin:
    """Return the fiscal year's pin once it records a ``csv_sha256``.

    It raises :class:`ValueError` for a year without a pin and
    :class:`QcCsvVerificationError` for a pin without a CSV hash, the two
    refusals :func:`open_verified_qc_csv` and :func:`load_qc_units` give
    before they look for a file. It touches no file, so a caller can check
    the year before it probes for the CSV.
    """
    pin = _pin_for(fiscal_year)
    if pin.csv_sha256 is None:
        raise QcCsvVerificationError(
            f"SNAP_QC_PINS records no csv_sha256 for FY{fiscal_year}, so the "
            "loader will neither read nor download its CSV. From the repository "
            f"root, run {_fetch_puf_command(fiscal_year, None)}, which checks the "
            "zip against its pin and prints the extracted CSV's sha256, and "
            "record that hash as the pin's csv_sha256.",
            path=None,
            expected=None,
            actual=None,
        )
    return pin


def fetch_pinned_puf_extraction(
    fiscal_year: int,
    data_dir: str | Path,
    *,
    archive_dir: str | Path | None = None,
) -> QcCsvExtraction:
    """Materialize a pinned fiscal year's PUF CSV into ``data_dir``.

    This checks the zip against its pin on every call, so a persisted download
    (a CI cache restore, a shared directory) can never stand in for an
    unverified ground truth. With ``archive_dir`` the verified zip is kept
    there, named by its pinned sha256, and reused by later calls; a kept zip
    that no longer verifies (a truncated restore, bit rot) is discarded and
    downloaded afresh, and a fresh download that fails its pin still raises.
    The call always extracts the CSV again and returns its path with the
    sha256 and byte count the extraction computed as it wrote the file. When
    the pin records ``csv_sha256``, the extraction checks the member against
    it; a member that fails that check raises :class:`QcCsvVerificationError`
    and leaves a CSV already in ``data_dir`` unchanged (:func:`_extract_qc_csv`
    describes how the call cleans up its partial file). For such a pin,
    :func:`load_qc_units` and the comparison runner then read ``data_dir``
    when the data_dir argument or
    :data:`DATA_DIR_ENV_VAR` names it. For a pin without ``csv_sha256``
    (FY2023), the extraction checks the zip but not the CSV, the returned
    sha256 is the value to record as the pin's ``csv_sha256``, and
    :func:`load_qc_units` refuses the year until a maintainer records it.
    When ``data_dir`` already holds the CSV as a regular file, the extraction
    rewrites that file in place, so it keeps its inode, owner, group,
    ordinary permission bits, ACLs and hard links; the filesystem may clear
    its set-user-ID and set-group-ID bits on the write, as it may on any
    in-place write (see :func:`_refresh_qc_csv`). A new
    CSV and a newly kept zip each reach their names through a partial file of
    their own (:func:`_exclusive_partial`) and take the mode the process
    gives any new file.
    """
    pin = _pin_for(fiscal_year)
    payload: bytes | None = None
    archive: Path | None = None
    if archive_dir is not None:
        archive = Path(archive_dir) / f"{pin.sha256}.zip"
        if archive.exists():
            kept = archive.read_bytes()
            if hashlib.sha256(kept).hexdigest() == pin.sha256:
                payload = kept
            else:
                archive.unlink()
    if payload is None:
        payload = _fetch_verified_archive(pin)
        if archive is not None:
            archive.parent.mkdir(parents=True, exist_ok=True)
            fd, partial = _exclusive_partial(archive)
            try:
                try:
                    with open(fd, "wb", closefd=False) as handle:
                        handle.write(payload)
                finally:
                    _close_descriptor(fd)
                os.replace(partial, archive)
            except BaseException:
                partial.unlink(missing_ok=True)
                raise
    return _extract_qc_csv(pin, payload, Path(data_dir))


def fetch_pinned_puf(
    fiscal_year: int,
    data_dir: str | Path,
    *,
    archive_dir: str | Path | None = None,
) -> Path:
    """Materialize a pinned fiscal year's PUF CSV into ``data_dir``; return its path.

    :func:`fetch_pinned_puf_extraction` does the work and also returns the
    sha256 and byte count the extraction computed.
    """
    return fetch_pinned_puf_extraction(
        fiscal_year, data_dir, archive_dir=archive_dir
    ).path


def _resolve_csv_path(
    pin: SnapQcPin, data_dir: str | Path | None, *, download: bool
) -> tuple[Path, str | None]:
    """Return the PUF CSV path and the setting that named its directory.

    When the ``data_dir`` argument or :data:`DATA_DIR_ENV_VAR` names a
    directory, the loader reads that directory and raises
    :class:`FileNotFoundError` when it lacks the CSV, with no fall-back to the
    default cache and no download. With neither set, the loader reads the
    default cache and, when ``download`` allows it, downloads the pinned
    posting into the cache when the cache lacks the file. The download runs
    under :func:`_cache_lock`, and the loader checks for the file again once
    it holds the lock. When loaders start together on an empty cache, the
    first to take the lock downloads the posting, extracts the CSV and
    renames it into the cache, and the others then read the file it wrote,
    so they download the posting once. When that loader's download,
    extraction or rename fails, the next loader to take the lock downloads
    again. On a platform with :mod:`fcntl` but no ``os.O_NOFOLLOW`` the lock
    raises before any download, and on a platform without :mod:`fcntl` it
    does nothing, so loaders that start together there can each download
    the posting (see :func:`_cache_lock`).
    """
    path, setting = _csv_location(pin.fiscal_year, data_dir)
    if path.exists():
        return path, setting
    directory = path.parent
    if setting is not None:
        remedy = (
            "pass a different data_dir."
            if setting == _DATA_DIR_ARGUMENT
            else f"unset {DATA_DIR_ENV_VAR} to read the default cache."
        )
        raise FileNotFoundError(
            f"{directory}, the directory {setting} names, holds no {path.name}. "
            "The loader reads that directory and never falls back to the "
            "default cache or downloads. Write a verified extraction there by "
            f"running {_fetch_puf_command(pin.fiscal_year, directory)} from the "
            "repository root (the command quotes the directory for a POSIX shell), or "
            f"{remedy}"
        )
    if not download:
        raise FileNotFoundError(
            f"{directory}, the default cache, holds no {path.name}, and this "
            "caller does not download. Write a verified extraction by running "
            f"{_fetch_puf_command(pin.fiscal_year, None)} from the repository "
            f"root, and pass DIR as data_dir or set {DATA_DIR_ENV_VAR} to it."
        )
    with _cache_lock(path):
        # Another loader may have written the file while this one waited.
        if not path.exists():
            _download_qc_csv(pin, directory)
    return path, None


def _mismatch_message(
    pin: SnapQcPin, path: Path, actual: str, setting: str | None
) -> str:
    message = (
        f"{path} does not match the FY{pin.fiscal_year} pin: the file hashes to "
        f"sha256 {actual}, and the pinned posting {pin.url} (zip sha256 "
        f"{pin.sha256}) extracts to sha256 {pin.csv_sha256}. The loader read no "
        "rows, and verification downloaded no replacement. To rewrite the file "
        "with a verified extraction, run "
        f"{_fetch_puf_command(pin.fiscal_year, path.parent)} from the repository "
        "root (the command quotes the directory for a POSIX shell). fetch-puf reuses "
        f"ARCHIVE/{pin.sha256}.zip only when that zip's sha256 matches the pin; "
        "otherwise it deletes any zip at that name and downloads the posting."
    )
    if setting == _DATA_DIR_ARGUMENT:
        return (
            f"{message} Or pass a data_dir that holds the CSV extracted from the "
            "pinned zip."
        )
    if setting == DATA_DIR_ENV_VAR:
        return (
            f"{message} Or point {DATA_DIR_ENV_VAR} at a directory that holds the "
            "CSV extracted from the pinned zip."
        )
    return (
        f"{message} Or point {DATA_DIR_ENV_VAR} at a directory that holds the CSV "
        f"extracted from the pinned zip. Or delete {path}, and the next "
        "load_qc_units call downloads the pinned posting into this cache."
    )


@contextlib.contextmanager
def open_verified_qc_csv(
    fiscal_year: int,
    data_dir: str | Path | None = None,
    *,
    download: bool = True,
) -> Iterator[tuple[BinaryIO, QcCsvSource]]:
    """Read a fiscal year's PUF CSV once and yield those bytes if they match the pin.

    The function reads the whole file through one handle into memory (about
    92 MB for FY2024), hashes those bytes and compares the hash with the
    pin's ``csv_sha256``. On a match the context manager yields an
    in-memory binary handle over the same bytes, positioned at the start, and
    a :class:`QcCsvSource` with the file name, that hash and the byte count.
    The caller parses the bytes the function hashed, so a write to the file
    after the read cannot reach the parser. It raises
    :class:`QcCsvVerificationError` for a year whose pin records no
    ``csv_sha256`` (:func:`require_csv_pin`, before any lookup or download)
    and for a CSV whose hash differs from the pin (with no download to
    replace it).
    """
    pin = require_csv_pin(fiscal_year)
    path, setting = _resolve_csv_path(pin, data_dir, download=download)
    with open(path, "rb") as handle:
        data = handle.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != pin.csv_sha256:
        raise QcCsvVerificationError(
            _mismatch_message(pin, path, actual, setting),
            path=path,
            expected=pin.csv_sha256,
            actual=actual,
        )
    source = QcCsvSource(file=path.name, sha256=actual, size_bytes=len(data))
    with io.BytesIO(data) as snapshot:
        yield snapshot, source


# ---------------------------------------------------------------------------
# Row -> QcUnit projection
# ---------------------------------------------------------------------------


def _slot_present(row: dict[str, str], index: int) -> bool:
    """A person slot exists when its affiliation or age cell carries a value."""
    return (
        _cell(row.get(f"FSAFIL{index}")) is not None
        or _cell(row.get(f"AGE{index}")) is not None
    )


def _member_from_slot(row: dict[str, str], index: int) -> QcMember:
    income = {
        attr: (_num(row.get(f"{prefix}{index}")) or 0.0)
        for attr, prefix in {
            **EARNED_INCOME_SOURCES,
            **UNEARNED_INCOME_SOURCES,
        }.items()
    }
    age = _int(row.get(f"AGE{index}"))
    disabled = (
        _flag(row.get(f"DIS{index}")) is True
        or _flag(row.get(f"DIS64_{index}")) is True
    )
    elderly = age is not None and age >= 60
    return QcMember(
        index=index,
        age=age,
        elderly_or_disabled=elderly or disabled,
        **income,
    )


def _homeless_from_homeded(homeded: int | None) -> bool | None:
    # HOMEDED (p86): 1 = not homeless; 2 = homeless without the standard
    # homeless shelter deduction; 3 = homeless receiving it; 4 = homeless
    # applying actual expenses toward the excess shelter deduction.
    return None if homeded is None else homeded != 1


def _unit_elderly_or_disabled(row: dict[str, str]) -> bool | None:
    # FSNELDER counts elderly (60+) unit members; FSNDIS counts non-elderly
    # unit members with disabilities. Either positive makes the unit
    # elderly-or-disabled for the shelter cap, medical entitlement, and
    # gross-test path.
    elder = _num(row.get("FSNELDER"))
    disabled = _num(row.get("FSNDIS"))
    if elder is None and disabled is None:
        return None
    return bool((elder or 0) > 0 or (disabled or 0) > 0)


def _homeless_deduction_claimed(homeded: int | None) -> bool | None:
    # HOMEDED = 3 is the only code that receives the standard homeless shelter
    # deduction; the constructed HOMELESS_DED (p86) is positive only for these
    # units, and FSSLTDED (p85) is set to 0 for them by construction.
    return None if homeded is None else homeded == 3


def _categorically_eligible(cat_elig: int | None) -> bool | None:
    # CAT_ELIG (p72): 0 = not categorically eligible; 1/2/3 = categorically
    # eligible (traditional, BBCE, or recoded pure cash assistance).
    return None if cat_elig is None else cat_elig != 0


def _build_expected(row: dict[str, str]) -> QcExpected:
    return QcExpected(
        benefit=_num(row.get("FSBEN")),
        gross_income=_num(row.get("FSGRINC")),
        net_income=_num(row.get("FSNETINC")),
        standard_deduction=_num(row.get("FSSTDDED")),
        earned_income_deduction=_num(row.get("FSERNDED")),
        medical_deduction=_num(row.get("FSMEDDED")),
        dependent_care_deduction=_num(row.get("FSDEPDED")),
        child_support_deduction=_num(row.get("FSCSDED")),
        shelter_deduction=_num(row.get("FSSLTDED")),
        minimum_benefit=_num(row.get("MINIMUM_BEN")),
        received_minimum_benefit=_flag(row.get("FSMINBEN")),
        gross_screen=_num(row.get("GROSSCRN")),
        net_screen=_num(row.get("NETSCRN")),
        passes_gross_test=_flag(row.get("FSGRTEST")),
        passes_net_test=_flag(row.get("FSNETEST")),
        status=_int(row.get("STATUS")),
        error_amount=_num(row.get("AMTERR")),
    )


def _build_unit(
    row: dict[str, str],
    *,
    fiscal_year: int,
    yrmonth: int,
    state_fips: int,
    row_index: int,
) -> QcUnit:
    members = tuple(
        _member_from_slot(row, index)
        for index in range(1, 19)
        if _slot_present(row, index)
    )
    return QcUnit(
        case_id=f"{fiscal_year}-{yrmonth}-{row_index}",
        fiscal_year=fiscal_year,
        yrmonth=yrmonth,
        state_fips=state_fips,
        certified_size=_int(row.get("CERTHHSZ")),
        members=members,
        shelter_expense=_num(row.get("RENT")),
        utility_tier=_utility_tier_from_sua1(_int(row.get("SUA1"))),
        utility_amount=_num(row.get("UTIL")),
        medical_expenses=_num(row.get("FSMEDEXP")),
        dependent_care_expense=_num(row.get("FSDEPDED")),
        child_support_expense=_num(row.get("FSCSEXP")),
        homeless=_homeless_from_homeded(_int(row.get("HOMEDED"))),
        homeless_deduction_claimed=_homeless_deduction_claimed(
            _int(row.get("HOMEDED"))
        ),
        homeless_deduction_amount=_num(row.get("HOMELESS_DED")),
        unit_has_elderly_or_disabled=_unit_elderly_or_disabled(row),
        categorically_eligible=_categorically_eligible(_int(row.get("CAT_ELIG"))),
        liquid_resources=_num(row.get("LIQRESOR")),
        weight=_num(row.get("HWGT")),
        expected=_build_expected(row),
        raw=MappingProxyType(dict(row)),
    )


def _exclusion_reason(
    row: dict[str, str],
    *,
    include_special_programs: bool,
) -> str | None:
    """First matching exclusion reason for a row, or ``None`` to keep it.

    The public file already dropped incomplete reviews, ineligible units, and
    zero-size units during editing (tech doc III.B), so the loader does not
    re-apply eligibility filters; it only removes units whose benefit is
    produced by a separate procedure (MFIP, SSI-CAP) and guards against rows
    that cannot be replayed at all: no constructed benefit to compare
    (FSBEN missing or zero — the file's minimum is $1, so either means the
    recomputation is absent), or no certified size to drive household_size.
    """
    if not include_special_programs:
        if _int(row.get("MN_FIP")) == 1:
            return EXCLUSION_MFIP
        ssi_cap = _int(row.get("SSI_CAP"))
        # NYSCAP (SSI_CAP = 4) stays: those units are edited under the regular
        # SNAP benefit determination ("went through the standard editing
        # process that non-SSI-CAP households undergo" — FY 2024 tech doc,
        # SSI-CAP benefit calculations), so FSBEN is replayable. Every other
        # nonzero code uses a separate benefit procedure with deductions and
        # net income coded missing.
        if ssi_cap is not None and ssi_cap not in (0, 4):
            return EXCLUSION_SSI_CAP
    if _num(row.get("FSBEN")) in (None, 0.0):
        return EXCLUSION_MISSING_BENEFIT
    if _int(row.get("CERTHHSZ")) in (None, 0):
        return EXCLUSION_MISSING_SIZE
    return None


def load_qc_units(
    fiscal_year: int,
    *,
    state_fips: int | None = None,
    months: int | list[int] | tuple[int, ...] | set[int] | None = None,
    data_dir: str | Path | None = None,
    include_special_programs: bool = False,
) -> tuple[list[QcUnit], QcExclusionLog]:
    """Load a fiscal year's SNAP QC public-use file into units + an exclusion log.

    Only pinned fiscal years load (:data:`SNAP_QC_PINS`); an unpinned year
    raises. ``state_fips`` and ``months`` (a YRMONTH int or collection of them)
    restrict the load to a scope; rows outside the scope are skipped and are not
    counted in the log. Within scope, MFIP and SSI-CAP units are excluded and
    counted unless ``include_special_programs`` is set. The loader reads the
    ~92 MB CSV into memory once, checks those bytes against the pin's
    ``csv_sha256`` (:func:`open_verified_qc_csv`), parses the same bytes with
    the standard-library reader and records the file's name, sha256 and size
    on the log's ``source``. It releases the bytes when parsing ends.
    """
    if months is not None and isinstance(months, int):
        months = (months,)
    month_filter = set(months) if months is not None else None

    log = QcExclusionLog()
    units: list[QcUnit] = []

    # The same decoding as open(path, newline="", encoding="utf-8"), over the
    # bytes the loader hashed.
    with (
        open_verified_qc_csv(fiscal_year, data_dir) as (handle, source),
        io.TextIOWrapper(handle, encoding="utf-8", newline="") as text,
    ):
        reader = csv.DictReader(text)
        for row_index, row in enumerate(reader):
            state_code = _int(row.get("STATE"))
            yrmonth = _int(row.get("YRMONTH"))
            # Scope filtering (out-of-scope rows are not exclusions).
            if state_fips is not None and state_code != state_fips:
                continue
            if month_filter is not None and yrmonth not in month_filter:
                continue

            reason = _exclusion_reason(
                row, include_special_programs=include_special_programs
            )
            if reason is not None:
                log.record_excluded(reason)
                continue

            units.append(
                _build_unit(
                    row,
                    fiscal_year=fiscal_year,
                    yrmonth=yrmonth if yrmonth is not None else 0,
                    state_fips=state_code if state_code is not None else 0,
                    row_index=row_index,
                )
            )
            log.record_loaded()

    log.source = source
    return units, log


def _member_income_field_names() -> set[str]:
    """The QcMember float fields that hold per-source income (drift guard)."""
    return {
        f.name
        for f in fields(QcMember)
        if f.name not in {"index", "age", "elderly_or_disabled"}
    }


__all__ = [
    "DATA_DIR_ENV_VAR",
    "DOWNLOAD_USER_AGENT",
    "EARNED_INCOME_SOURCES",
    "EXCLUSION_MFIP",
    "EXCLUSION_MISSING_BENEFIT",
    "EXCLUSION_SSI_CAP",
    "QcCsvExtraction",
    "QcCsvSource",
    "QcCsvVerificationError",
    "QcExclusionLog",
    "QcExpected",
    "QcMember",
    "QcUnit",
    "SNAP_QC_PINS",
    "SnapQcDownloadRefused",
    "SnapQcPin",
    "UNEARNED_INCOME_SOURCES",
    "UtilityTier",
    "fetch_pinned_puf",
    "fetch_pinned_puf_extraction",
    "load_qc_units",
    "open_verified_qc_csv",
    "qc_csv_path",
    "qc_csv_sha256",
    "require_csv_pin",
]
