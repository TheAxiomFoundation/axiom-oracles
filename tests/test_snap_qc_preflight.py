"""The SNAP QC preflight script checks the CSV against the pin before pandas runs."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest

from axiom_oracles.populations import snap_qc

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_preflight():
    path = REPO_ROOT / "scripts" / "snap_qc_preflight.py"
    spec = importlib.util.spec_from_file_location("snap_qc_preflight", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """Point the default cache at tmp_path, clear the variable, block downloads."""
    monkeypatch.setattr(snap_qc, "_CSV_DIGESTS", {})
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.delenv(snap_qc.DATA_DIR_ENV_VAR, raising=False)

    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the preflight must not download")

    requests_stub = types.ModuleType("requests")
    requests_stub.get = exploding_get
    monkeypatch.setitem(sys.modules, "requests", requests_stub)
    # pandas must not load before the check passes.
    monkeypatch.setitem(sys.modules, "pandas", None)
    return tmp_path


def test_preflight_refuses_a_csv_that_fails_the_pin(isolated, monkeypatch):
    preflight = _load_preflight()
    data_dir = isolated / "data"
    data_dir.mkdir()
    stale = data_dir / "qc_pub_fy2024.csv"
    stale.write_bytes(b"STATE,YRMONTH\r\n8,202401\r\n")
    monkeypatch.setitem(
        snap_qc.SNAP_QC_PINS,
        2024,
        dataclasses.replace(snap_qc.SNAP_QC_PINS[2024], csv_sha256="d" * 64),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["snap_qc_preflight.py", "--state-fips", "8", "--data-dir", str(data_dir)],
    )

    with pytest.raises(SystemExit) as excinfo:
        preflight.main()

    message = str(excinfo.value.code)
    assert message.startswith(f"{stale} does not match the FY2024 pin")
    assert hashlib.sha256(stale.read_bytes()).hexdigest() in message
    assert "d" * 64 in message


def test_preflight_names_a_data_dir_without_the_csv(isolated, monkeypatch):
    preflight = _load_preflight()
    empty = isolated / "empty"
    empty.mkdir()
    monkeypatch.setattr(
        sys,
        "argv",
        ["snap_qc_preflight.py", "--state-fips", "8", "--data-dir", str(empty)],
    )

    with pytest.raises(SystemExit) as excinfo:
        preflight.main()

    assert str(excinfo.value.code).startswith(
        f"{empty}, the directory the data_dir argument names, holds no qc_pub_fy2024.csv"
    )


def test_preflight_never_downloads_into_an_empty_default_cache(isolated, monkeypatch):
    preflight = _load_preflight()
    cache = isolated / "cache"
    monkeypatch.setattr(sys, "argv", ["snap_qc_preflight.py", "--state-fips", "8"])

    with pytest.raises(SystemExit) as excinfo:
        preflight.main()

    message = str(excinfo.value.code)
    assert message.startswith(f"{cache}, the default cache, holds no qc_pub_fy2024.csv")
    assert "does not download" in message
    assert not cache.exists()


def test_preflight_names_the_call_that_downloads_into_the_default_cache(
    isolated, monkeypatch
):
    preflight = _load_preflight()
    cache = isolated / "cache"
    cache.mkdir()
    stale = cache / "qc_pub_fy2024.csv"
    stale.write_bytes(b"STATE,YRMONTH\r\n8,202401\r\n")
    monkeypatch.setitem(
        snap_qc.SNAP_QC_PINS,
        2024,
        dataclasses.replace(snap_qc.SNAP_QC_PINS[2024], csv_sha256="d" * 64),
    )
    monkeypatch.setattr(sys, "argv", ["snap_qc_preflight.py", "--state-fips", "8"])

    with pytest.raises(SystemExit) as excinfo:
        preflight.main()

    message = str(excinfo.value.code)
    assert message.startswith(f"{stale} does not match the FY2024 pin")
    assert (
        f"Or delete {stale}, and the next load_qc_units call downloads the "
        "pinned posting into this cache." in message
    )
