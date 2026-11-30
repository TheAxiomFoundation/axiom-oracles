"""The committed EUROMOD country-readiness matrix stays well-formed."""

from __future__ import annotations

import json
import re
from pathlib import Path

MATRIX = (
    Path(__file__).parents[1]
    / "axiom_oracles"
    / "data"
    / "euromod_country_readiness.json"
)

KNOWN_STATUSES = {
    "ok_training_name",
    "ok_real_config_workaround",
    "no_training_data",
    "fails",
    "load_error",
}

# The EU member states in EUROMOD's country codes (Greece is EL).
EU_MEMBER_STATES = frozenset(
    {
        "AT",
        "BE",
        "BG",
        "CY",
        "CZ",
        "DE",
        "DK",
        "EE",
        "EL",
        "ES",
        "FI",
        "FR",
        "HR",
        "HU",
        "IE",
        "IT",
        "LT",
        "LU",
        "LV",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SE",
        "SI",
        "SK",
    }
)


def test_matrix_parses_with_provenance_and_valid_statuses() -> None:
    payload = json.loads(MATRIX.read_text())
    assert payload["model_release"].startswith("EUROMOD_RELEASES_")
    assert payload["probed"]
    countries = payload["countries"]
    assert len(countries) >= 27  # the 27 EU member states plus non-members such as SL
    for code, entry in countries.items():
        assert len(code) == 2 and code.isupper()
        assert entry["status"] in KNOWN_STATUSES
        if entry["status"] == "ok_real_config_workaround":
            # the workaround requires both names
            assert entry["run_dataset"] and entry["run_dataset"] != entry[
                "training_dataset"
            ]


def test_every_probed_country_is_currently_runnable() -> None:
    payload = json.loads(MATRIX.read_text())
    not_runnable = {
        code: entry["status"]
        for code, entry in payload["countries"].items()
        if not entry["status"].startswith("ok")
    }
    assert not_runnable == {}, (
        "Countries regressed since the last probe; rerun "
        "scripts/probe_euromod_readiness.py and update the matrix + "
        "playbook: " + json.dumps(not_runnable)
    )


def _listed(codes: list[str]) -> str:
    if len(codes) == 1:
        return codes[0]
    return ", ".join(codes[:-1]) + " and " + codes[-1]


# A whole number: the lookbehind keeps "21" from matching inside "121" or "1,021".
NUMBER = r"(?<![\w.,-])(\d+)"


def _clauses(pattern: str, note: str) -> list[tuple[str, ...]]:
    return [match.groups() for match in re.finditer(pattern, note)]


def test_header_notes_match_the_entries() -> None:
    payload = json.loads(MATRIX.read_text())
    countries = payload["countries"]
    note = payload["note_counts"]
    statuses = [entry["status"] for entry in countries.values()]
    workaround = statuses.count("ok_real_config_workaround")
    training = sorted(
        code
        for code, entry in countries.items()
        if entry["status"] == "ok_training_name"
    )
    members = sorted(code for code in countries if code in EU_MEMBER_STATES)
    others = sorted(code for code in countries if code not in EU_MEMBER_STATES)
    workaround_members = sum(
        1
        for code in members
        if countries[code]["status"] == "ok_real_config_workaround"
    )
    assert members == sorted(EU_MEMBER_STATES)
    total = str(len(countries))
    assert _clauses(
        NUMBER
        + r" country models: the (\d+) EU member states(?: and ([A-Z ,and]+))?\b",
        note,
    ) == [(total, str(len(members)), _listed(others) if others else None)]
    assert _clauses(NUMBER + r" entries are ok_real_config_workaround\b", note) == [
        (str(workaround),)
    ]
    all_members = "all of them member states" in note
    assert all_members == (0 < workaround_members == workaround)
    assert _clauses(NUMBER + r" are ok_training_name: ([^.]+)\.", note) == [
        (str(len(training)), _listed(training))
    ]
    assert _clauses(NUMBER + r" of (\d+) country models\b", note) == [
        (str(workaround), total)
    ]
    assert _clauses(NUMBER + r" of (\d+) member states\b", note) == [
        (str(workaround_members), str(len(members)))
    ]
    if "SL" in countries:
        assert "Simpleland" in payload["note_sl"]
