"""Same-name-swap checksum enforcement for tariff panel reference CSVs and SnapScreener JS."""

from __future__ import annotations

import hashlib
import io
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
    assert (
        hashlib.sha256(replacement).hexdigest()
        != hashlib.sha256(path.read_bytes()).hexdigest()
    )
    path.write_bytes(replacement)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_tariff_panel_rejects_same_name_swap_of_bridge_and_slice(
    tmp_path: Path,
) -> None:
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

    # Restore slice; malformed extract_sha256 pin in yale_panel_provenance.json fails closed.
    slice_csv.write_bytes(orig_slice)
    panel_prov_path = ref_dir / "yale_panel_provenance.json"
    panel_prov = json.loads(panel_prov_path.read_text(encoding="utf-8"))
    panel_prov["extract_sha256"] = "not-a-sha"
    panel_prov_path.write_text(json.dumps(panel_prov), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid or missing"):
        us_tariff_panel.load_reference(ref_dir)

    # Malformed bridge_sha256 pin in bridge_provenance.json fails closed.
    bridge_prov_path = ref_dir / "bridge_provenance.json"
    bridge_prov = json.loads(bridge_prov_path.read_text(encoding="utf-8"))
    bridge_prov["bridge_sha256"] = "not-a-sha"
    bridge_prov_path.write_text(json.dumps(bridge_prov), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid or missing"):
        us_tariff_panel.load_bridge(ref_dir)


def _equal_length_js_pair(marker: Path) -> tuple[bytes, bytes]:
    marker_literal = json.dumps(str(marker))
    body = (
        "var SnapAPI = { SnapEstimateEntrypoint: class { calculate() { "
        'return { status: "OK", estimated_eligibility: true, estimated_monthly_benefit: 10, '
        "gross_income_result: 1, net_income_result: 1, errors: [] }; } } };\n"
    )
    evil_prefix = f'require("fs").writeFileSync({marker_literal}, "ran");\n'
    pad_len = len(evil_prefix.encode("utf-8")) - 3  # "//" + "\n"
    assert pad_len > 0
    benign_prefix = "//" + ("a" * pad_len) + "\n"
    orig_js = (benign_prefix + body).encode("utf-8")
    swap_js = (evil_prefix + body).encode("utf-8")
    assert len(swap_js) == len(orig_js)
    return orig_js, swap_js


def test_snapscreener_rejects_unpinned_and_same_name_swapped_js(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv(snapscreener.SNAPSCREENER_API_JS_SHA256_ENV, raising=False)
    marker = tmp_path / "eval-ran.marker"
    orig_js, swap_js = _equal_length_js_pair(marker)

    api_js = tmp_path / "api.js"
    api_js.write_bytes(orig_js)
    pinned_sha = snapscreener.file_sha256(api_js)

    # Unpinned or malformed pin fails closed in both ensure_api_js and run_payloads
    # (including when payloads is empty).
    with pytest.raises(ValueError, match="expected SHA-256 pin"):
        snapscreener.ensure_api_js(api_js=api_js)
    with pytest.raises(ValueError, match="invalid SnapScreener api.js SHA-256 pin"):
        snapscreener.ensure_api_js(api_js=api_js, expected_sha256="bad")
    with pytest.raises(ValueError, match="expected SHA-256 pin"):
        snapscreener.run_payloads([], api_js=api_js)
    with pytest.raises(ValueError, match="invalid SnapScreener api.js SHA-256 pin"):
        snapscreener.run_payloads([], api_js=api_js, expected_sha256="bad")

    # Matching pin succeeds (case-insensitive / padded) and env var is honored by run_payloads.
    bundle = snapscreener.ensure_api_js(
        api_js=api_js, expected_sha256=f"  {pinned_sha.upper()} "
    )
    assert bundle.sha256 == pinned_sha

    assert shutil.which("node") is not None, "Node.js must be available for SnapScreener tests"
    monkeypatch.setenv(snapscreener.SNAPSCREENER_API_JS_SHA256_ENV, pinned_sha)
    out = snapscreener.run_payloads([{"state_or_territory": "CO"}], api_js=api_js)
    assert out[0]["estimated_monthly_benefit"] == 10
    monkeypatch.delenv(snapscreener.SNAPSCREENER_API_JS_SHA256_ENV, raising=False)

    # Dash-prefixed relative path is passed safely after `--` to Node.
    dash_js = tmp_path / "-api.js"
    dash_js.write_bytes(orig_js)
    monkeypatch.chdir(tmp_path)
    dash_out = snapscreener.run_payloads(
        [{"state_or_territory": "CO"}],
        api_js=Path("-api.js"),
        expected_sha256=pinned_sha,
    )
    assert dash_out[0]["estimated_monthly_benefit"] == 10

    # Equal-length valid JS swap with preserved mtime fails closed in Python pre-check.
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

    # Exercise the Node-side pre-eval SHA-256 gate directly (TOCTOU window: file swapped
    # after Python's pre-check passes) and confirm eval() never runs.
    api_js.write_bytes(orig_js)
    real_subprocess_run = snapscreener.subprocess.run

    def swap_before_node(cmd, *args, **kwargs):
        _swap_preserving_size_and_mtime(api_js, swap_js)
        return real_subprocess_run(cmd, *args, **kwargs)

    monkeypatch.setattr(snapscreener.subprocess, "run", swap_before_node)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        snapscreener.run_payloads(
            [{"state_or_territory": "CO"}],
            api_js=api_js,
            expected_sha256=pinned_sha,
        )
    assert not marker.exists()


def test_ensure_api_js_download_verifies_before_writing_cache(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv(snapscreener.SNAPSCREENER_API_JS_SHA256_ENV, raising=False)
    cache_dir = tmp_path / "cache"
    orig_js = b"var SnapAPI = { version: 1 };\n"
    swap_js = b"var SnapAPI = { version: 9 };\n"
    assert len(swap_js) == len(orig_js)
    pinned_sha = hashlib.sha256(orig_js).hexdigest()

    class _FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    # Mismatched HTTP download fails closed and writes nothing to cache_dir.
    monkeypatch.setattr(
        snapscreener.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeResponse(swap_js),
    )
    with pytest.raises(ValueError, match="sha256 mismatch"):
        snapscreener.ensure_api_js(cache_dir=cache_dir, expected_sha256=pinned_sha)
    assert not (cache_dir / "api.js").exists()

    # Matching HTTP download writes atomically to cache_dir/api.js.
    monkeypatch.setattr(
        snapscreener.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeResponse(orig_js),
    )
    bundle = snapscreener.ensure_api_js(cache_dir=cache_dir, expected_sha256=pinned_sha)
    assert bundle.path == (cache_dir / "api.js").resolve()
    assert bundle.sha256 == pinned_sha
    assert (cache_dir / "api.js").read_bytes() == orig_js

    # Subsequent mismatched HTTP download leaves the existing verified cache intact.
    monkeypatch.setattr(
        snapscreener.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeResponse(swap_js),
    )
    with pytest.raises(ValueError, match="sha256 mismatch"):
        snapscreener.ensure_api_js(cache_dir=cache_dir, expected_sha256=pinned_sha)
    assert (cache_dir / "api.js").read_bytes() == orig_js
