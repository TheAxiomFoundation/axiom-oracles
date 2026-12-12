"""The committed EUROMOD country-readiness matrix stays well-formed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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


def _parse_matrix(text: str) -> dict:
    def unique_keys(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key: {key}")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=unique_keys)


@pytest.fixture
def matrix() -> dict:
    return _parse_matrix(MATRIX.read_text())


@pytest.mark.parametrize(
    "text",
    [
        '{"note_counts": "wrong", "note_counts": "right"}',
        '{"note_sl": "wrong", "note_sl": "right"}',
        '{"countries": {"SL": {}, "SL": {}}}',
        '{"countries": {"SL": {"status": "fails", "status": "ok_training_name"}}}',
    ],
)
def test_matrix_rejects_duplicate_keys(text: str) -> None:
    with pytest.raises(ValueError, match="duplicate key"):
        _parse_matrix(text)


def _check_country(code: str, entry: dict) -> None:
    assert len(code) == 2 and code.isupper()
    status = entry["status"]
    assert status in KNOWN_STATUSES

    # The probe can stop before it records one or both names.
    training = entry.get("training_dataset")
    if status not in {"load_error", "no_training_data"} or training is not None:
        assert training == f"{code}_training_data"
    system = entry.get("latest_system")
    if status != "load_error" or system is not None:
        assert isinstance(system, str)
        country, _, name = system.partition("_")
        assert country == code and name

    if status == "ok_real_config_workaround":
        # the workaround requires both names
        assert entry["run_dataset"] and entry["run_dataset"] != training


def test_matrix_parses_with_provenance_and_valid_statuses(matrix: dict) -> None:
    assert matrix["model_release"].startswith("EUROMOD_RELEASES_")
    assert matrix["probed"]
    countries = matrix["countries"]
    assert len(countries) >= 27  # the 27 EU member states plus non-members such as SL
    for code, entry in countries.items():
        _check_country(code, entry)


def test_same_status_records_cannot_trade_places() -> None:
    countries = {
        code: {
            "status": "ok_training_name",
            "training_dataset": f"{code}_training_data",
            "latest_system": system,
        }
        for code, system in (("BG", "BG_2025"), ("SL", "SL_1996"))
    }
    for code, entry in countries.items():
        _check_country(code, entry)
    countries["BG"], countries["SL"] = countries["SL"], countries["BG"]
    for code, entry in countries.items():
        with pytest.raises(AssertionError):
            _check_country(code, entry)


@pytest.mark.parametrize("field", ["training_dataset", "latest_system"])
def test_workaround_names_must_match_the_country(field: str) -> None:
    entry = {
        "status": "ok_real_config_workaround",
        "training_dataset": "DE_training_data",
        "latest_system": "DE_2025",
        "run_dataset": "DE_2024_b1_2015_03_e2",
    }
    _check_country("DE", entry)
    entry[field] = entry[field].replace("DE", "BE")
    with pytest.raises(AssertionError):
        _check_country("DE", entry)


def test_every_probed_country_is_currently_runnable(matrix: dict) -> None:
    not_runnable = {
        code: entry["status"]
        for code, entry in matrix["countries"].items()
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
SL_IDENTITY = (
    "SL is Simpleland, the sample country model that EUROMOD provides by default"
)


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
    training_list = f": {_listed(training)}" if training else ""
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
        f"{len(training)} are ok_training_name{training_list}. "
        f"So {len(workaround)} of {len(countries)} country models, and "
        f"{len(workaround_members)} of {len(members)} member states, failed under "
        "the training-data name and ran under a real dataset configuration name, "
        "with the bundled training rows as input."
    )


def _check_header_notes(matrix: dict) -> None:
    countries = matrix["countries"]
    members = {code for code in countries if code in EU_MEMBER_STATES}
    assert members == EU_MEMBER_STATES
    assert matrix["note_counts"] == _count_summary(countries)
    if "SL" in countries:
        assert "note_sl" in matrix, "SL requires note_sl"
    if "note_sl" in matrix:
        assert isinstance(matrix["note_sl"], str)
        identity, _, _ = matrix["note_sl"].partition(";")
        assert identity == SL_IDENTITY


def test_header_notes_match_the_entries(matrix: dict) -> None:
    _check_header_notes(matrix)


def test_sl_requires_a_note(matrix: dict) -> None:
    matrix["countries"].setdefault("SL", {"status": "ok_training_name"})
    matrix["note_counts"] = _count_summary(matrix["countries"])
    matrix.pop("note_sl", None)
    with pytest.raises(AssertionError, match="note_sl"):
        _check_header_notes(matrix)


def test_sl_note_still_identifies_simpleland_without_sl(matrix: dict) -> None:
    matrix["countries"].pop("SL", None)
    matrix["note_counts"] = _count_summary(matrix["countries"])
    matrix.pop("note_sl", None)
    _check_header_notes(matrix)
    matrix["note_sl"] = SL_IDENTITY
    _check_header_notes(matrix)
    matrix["note_sl"] = "SI is Simpleland"
    with pytest.raises(AssertionError):
        _check_header_notes(matrix)


def test_count_summary_without_training_successes() -> None:
    countries = {code: {"status": "ok_real_config_workaround"} for code in ("BE", "DE")}
    summary = _count_summary(countries)
    assert "; 0 are ok_training_name. So 2 of 2 country models," in summary
