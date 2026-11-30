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


# EUROMOD country models that are not EU member states, by the name the note uses.
OTHER_MODELS = {"SL": "Simpleland"}


def _count_summary(countries: dict[str, dict]) -> str:
    """Write the whole ``note_counts`` text from the country entries."""

    def with_status(status: str) -> list[str]:
        return sorted(
            code for code, entry in countries.items() if entry["status"] == status
        )

    members = sorted(code for code in countries if code in EU_MEMBER_STATES)
    others = sorted(code for code in countries if code not in EU_MEMBER_STATES)
    workaround = with_status("ok_real_config_workaround")
    training = with_status("ok_training_name")
    workaround_members = [code for code in workaround if code in EU_MEMBER_STATES]
    scope = f"the {len(members)} EU member states"
    if others:
        scope += " and " + _listed(
            [f"{code} ({OTHER_MODELS[code]})" for code in others]
        )
    all_members = (
        ", all of them member states"
        if workaround and workaround_members == workaround
        else ""
    )
    return (
        f"{len(countries)} country models: {scope}. "
        f"{len(workaround)} entries are ok_real_config_workaround{all_members}; "
        f"{len(training)} are ok_training_name: {_listed(training)}. "
        f"So {len(workaround)} of {len(countries)} country models, and "
        f"{len(workaround_members)} of {len(members)} member states, failed under "
        "the training-data name and ran under a real dataset configuration name, "
        "with the bundled training rows as input."
    )


def test_header_notes_match_the_entries() -> None:
    payload = json.loads(MATRIX.read_text())
    countries = payload["countries"]
    members = {code for code in countries if code in EU_MEMBER_STATES}
    assert members == EU_MEMBER_STATES
    assert payload["note_counts"] == _count_summary(countries)
    if "SL" in countries:
        identity, _, _ = payload["note_sl"].partition(";")
        assert identity == (
            "SL is Simpleland, the sample country model that EUROMOD provides by "
            "default"
        )
