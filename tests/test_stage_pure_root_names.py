import pytest

from axiom_oracles.engine_compat import stage_pure_root


def test_stages_multipart_council_only(tmp_path):
    root = tmp_path / "rulespec-uk"
    council = "uk-isle-of-wight"
    (root / council).mkdir(parents=True)
    (root / council / "fixture").write_text("copied")
    (root / "programs").mkdir()
    staged = stage_pure_root(root, {council}, tmp_path / "stage")
    assert (staged / council / "fixture").read_text() == "copied"
    assert not (staged / "programs").exists()


def test_names_every_unstageable_request(tmp_path):
    root = tmp_path / "rulespec-uk"
    (root / "uk--bad").mkdir(parents=True)
    (root / "uk-file").touch()
    requested = {"uk--bad", "uk-missing", "uk-file", "../outside"}
    with pytest.raises(ValueError) as error:
        stage_pure_root(root, requested, tmp_path / "stage")
    assert all(name in str(error.value) for name in requested)
