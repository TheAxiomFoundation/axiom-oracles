"""Synthetic TAXSIM stdout streams for CSV header validation."""

import pytest

from axiom_oracles.adapters.taxsim.output import (
    TaxsimOutputError,
    parse_taxsim_stdout,
)


def test_duplicate_amount_column_is_rejected():
    text = "taxsimid,fiitax,fiitax\n1,100,0\n"
    with pytest.raises(TaxsimOutputError, match="duplicate"):
        parse_taxsim_stdout(text)


@pytest.mark.parametrize(
    ("text", "column"),
    [
        ("taxsimid,taxsimid,fiitax\n1,2,100\n", "taxsimid"),
        ("taxsimid, fiitax ,fiitax\n1,100,0\n", "fiitax"),
        ("taxsimid,extra,fiitax,extra\n1,a,100,b\n", "extra"),
        ("taxsimid,fiitax,fiitax\n1,100,100\n", "fiitax"),
        ("taxsimid,fiitax,fiitax\n", "fiitax"),
    ],
)
def test_duplicate_column_error_names_the_column(text, column):
    with pytest.raises(TaxsimOutputError, match=f"duplicate.*{column}"):
        parse_taxsim_stdout(text)


def test_duplicate_custom_id_column_is_rejected():
    with pytest.raises(TaxsimOutputError, match="duplicate.*case_id"):
        parse_taxsim_stdout("case_id,fiitax,case_id\n1,100,2\n", id_column="case_id")


@pytest.mark.parametrize("id_column", ["taxsimid", "case_id"])
def test_unique_columns_preserve_values_and_diagnostics(id_column):
    text = (
        " leading diagnostic\n"
        f"{id_column}, fiitax ,FIITAX,extra\n"
        "1,100,2.5,first\n"
        " between rows\n"
        "2.0,-10,0,second\n"
        " trailing diagnostic\n"
    )
    parsed = parse_taxsim_stdout(text, id_column=id_column)

    assert parsed.header == (id_column, "fiitax", "FIITAX", "extra")
    first, second = parsed.records
    assert first.values == {
        id_column: 1,
        "fiitax": 100,
        "FIITAX": 2.5,
        "extra": "first",
    }
    assert second.id_key == "2"
    assert second.values[id_column] == 2.0
    assert (first.line_number, second.line_number) == (3, 5)
    assert first.diagnostics == (" leading diagnostic",)
    assert second.diagnostics == (" between rows",)
    assert parsed.trailing_diagnostics == (" trailing diagnostic",)
