"""The committed EUROMOD country-readiness matrix stays well-formed."""

from __future__ import annotations

import json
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
    models = f"{len(countries)} country models: the {len(members)} EU member states"
    if others:
        models += f" and {_listed(others)}"
    assert models in note
    assert f"{workaround} entries are ok_real_config_workaround" in note
    all_members = "all of them member states" in note
    assert all_members == (0 < workaround_members == workaround)
    assert f"{len(training)} are ok_training_name: {_listed(training)}." in note
    assert f"{workaround} of {len(countries)} country models" in note
    assert f"{workaround_members} of {len(members)} member states" in note
    if "SL" in countries:
        assert "Simpleland" in payload["note_sl"]
