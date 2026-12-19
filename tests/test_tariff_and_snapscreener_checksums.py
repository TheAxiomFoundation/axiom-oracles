"""Same-name-swap checksum enforcement for tariff panel reference CSVs and SnapScreener JS."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from axiom_oracles.bridges import snapscreener
from axiom_oracles.suites import us_tariff_panel

REPO_ROOT = Path(__file__).resolve().parent.parent
TARIFF_REF_DIR = REPO_ROOT / "reference" / "us-tariff-panel"


def _swap_preserving_size_and_mtime(path: Path, replacement: bytes) -> None:
    st = path.stat()
    assert len(replacement) == st.st_size
    assert hashlib.sha256(replacement).hexdigest() != hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(replacement)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_tariff_panel_rejects_same_name_swap_of_bridge_and_slice(tmp_path: Path) -> None:
    ref_dir = tmp_path / "us-tariff-panel"
    shutil.copytree(TARIFF_REF_DIR, ref_dir)

    # Committed reference directory verifies cleanly.
    bridge = us_tariff_panel.load_bridge(ref_dir)
    assert len(bridge) > 200
    intervals, _ = us_tariff_panel.load_reference(ref_dir)
    assert len(intervals) > 1000

    # Equal-length valid CSV swap on census_iso_bridge.csv under unchanged bridge_provenance.json.
    bridge_csv = ref_dir / "census_iso_bridge.csv"
    orig_bridge = bridge_csv.read_bytes()
    assert b",CA," in orig_bridge
    swapped_bridge = orig_bridge.replace(b",CA,", b",ZZ,", 1)
    _swap_preserving_size_and_mtime(bridge_csv, swapped_bridge)

    with pytest.raises(ValueError, match="sha256 mismatch"):
        us_tariff_panel.load_bridge(ref_dir)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        us_tariff_panel.load_reference(ref_dir)

    # Restore bridge; equal-length valid CSV swap on yale_panel_slice.csv.
    bridge_csv.write_bytes(orig_bridge)
    slice_csv = ref_dir / "yale_panel_slice.csv"
    orig_slice = slice_csv.read_bytes()
    assert b"7202111000" in orig_slice
    swapped_slice = orig_slice.replace(b"7202111000", b"7202111009", 1)
    _swap_preserving_size_and_mtime(slice_csv, swapped_slice)

    with pytest.raises(ValueError, match="sha256 mismatch"):
        us_tariff_panel.load_reference(ref_dir)

    # Malformed provenance pin fails closed.
    prov_path = ref_dir / "bridge_provenance.json"
    prov = json.loads(prov_path.read_text())
    prov["bridge_sha256"] = "not-a-sha"
    prov_path.write_text(json.dumps(prov))
    with pytest.raises(ValueError, match="invalid or missing"):
        us_tariff_panel.load_bridge(ref_dir)


def test_snapscreener_rejects_unpinned_and_same_name_swapped_js(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv(snapscreener.SNAPSCREENER_API_JS_SHA256_ENV, raising=False)
    marker = tmp_path / "eval-ran.marker"
    orig_js = (
        b"var SnapAPI = { SnapEstimateEntrypoint: class { calculate() { "
        b'return { status: "OK", estimated_eligibility: true, estimated_monthly_benefit: 10, '
        b"gross_income_result: 1, net_income_result: 1, errors: [] }; } } };\n"
    )
    swap_js = orig_js.replace(b"estimated_monthly_benefit: 10", b"estimated_monthly_benefit: 99")
    assert len(swap_js) == len(orig_js)

    api_js = tmp_path / "api.js"
    api_js.write_bytes(orig_js)
    pinned_sha = snapscreener.file_sha256(api_js)

    # Unpinned or malformed pin fails closed.
    with pytest.raises(ValueError, match="expected SHA-256 pin"):
        snapscreener.ensure_api_js(api_js=api_js)
    with pytest.raises(ValueError, match="invalid SnapScreener api.js SHA-256 pin"):
        snapscreener.ensure_api_js(api_js=api_js, expected_sha256="bad")

    # Matching pin succeeds (case-insensitive / padded).
    bundle = snapscreener.ensure_api_js(api_js=api_js, expected_sha256=f"  {pinned_sha.upper()} ")
    assert bundle.sha256 == pinned_sha

    if shutil.which("node") is not None:
        out = snapscreener.run_payloads(
            [{"state_or_territory": "CO"}],
            api_js=api_js,
            expected_sha256=pinned_sha,
        )
        assert out[0]["estimated_monthly_benefit"] == 10

    # Equal-length valid JS swap with preserved mtime fails closed before eval().
    _swap_preserving_size_and_mtime(api_js, swap_js)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        snapscreener.ensure_api_js(api_js=api_js, expected_sha256=pinned_sha)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        snapscreener.run_payloads(
            [{"state_or_territory": "CO"}],
            api_js=api_js,
            expected_sha256=pinned_sha,
        )
    assert not marker.exists()
