"""SnapScreener diagnostic oracle support.

This adapter executes the public browser JavaScript bundle served by
tools.snapscreener.com. It is intentionally a diagnostic cross-check, not a
vendored dependency or authoritative source of law.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

SNAPSCREENER_API_JS_URL = "https://tools.snapscreener.com/api.js"
SNAPSCREENER_API_JS_SHA256_ENV = "AXIOM_SNAPSCREENER_API_JS_SHA256"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _normalize_sha256(expected_sha256: str | None) -> str:
    if expected_sha256 is None:
        raise ValueError(
            "SnapScreener api.js requires an expected SHA-256 pin "
            f"(pass expected_sha256 or set {SNAPSCREENER_API_JS_SHA256_ENV})"
        )
    normalized = expected_sha256.strip().lower() if isinstance(expected_sha256, str) else ""
    if not _SHA256_RE.fullmatch(normalized):
        raise ValueError(
            f"invalid SnapScreener api.js SHA-256 pin: expected 64-hex digest, got {expected_sha256!r}"
        )
    return normalized


def _verify_bytes(data: bytes, expected: str, label: str) -> str:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(
            f"SnapScreener api.js sha256 mismatch for {label}: "
            f"expected {expected}, got {actual}"
        )
    return actual


@dataclass(frozen=True)
class SnapScreenerBundle:
    path: Path
    url: str
    sha256: str


def ensure_api_js(
    *,
    api_js: Path | None = None,
    cache_dir: Path | None = None,
    expected_sha256: str | None = None,
) -> SnapScreenerBundle:
    """Resolve or fetch the public SnapScreener calculator bundle, verified by SHA-256."""
    pin = (
        expected_sha256
        if expected_sha256 is not None
        else os.environ.get(SNAPSCREENER_API_JS_SHA256_ENV)
    )
    expected = _normalize_sha256(pin)

    if api_js is not None:
        path = api_js.resolve()
        if not path.exists():
            raise FileNotFoundError(f"SnapScreener API bundle not found: {path}")
        actual = _verify_bytes(path.read_bytes(), expected, str(path))
        return SnapScreenerBundle(
            path=path,
            url=SNAPSCREENER_API_JS_URL,
            sha256=actual,
        )

    if cache_dir is None:
        cache_dir = Path.home() / ".cache" / "axiom-encode" / "snapscreener"
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "api.js"
    request = urllib.request.Request(
        SNAPSCREENER_API_JS_URL,
        headers={"User-Agent": "axiom-encode SnapScreener diagnostic oracle"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
    actual = _verify_bytes(payload, expected, SNAPSCREENER_API_JS_URL)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=cache_dir,
            prefix=".api.js.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return SnapScreenerBundle(
        path=path.resolve(),
        url=SNAPSCREENER_API_JS_URL,
        sha256=actual,
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as input_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def project_payloads(cases: Iterable[Any], *, state: str) -> list[dict[str, Any]]:
    return [project_payload(case, state=state) for case in cases]


def project_payload(case: Any, *, state: str) -> dict[str, Any]:
    outputs = case.pe_outputs
    utility_type = str(outputs.get("snap_utility_allowance_type", ""))
    payload = {
        "api": True,
        "state_or_territory": snapscreener_state_key(state, outputs),
        "household_size": int(amount(outputs.get("snap_unit_size", 1))),
        "monthly_job_income": amount(outputs.get("snap_earned_income", 0)),
        "monthly_non_job_income": amount(outputs.get("snap_unearned_income", 0)),
        "monthly_job_income_frequency": "3",
        "monthly_non_job_income_frequency": "3",
        "household_includes_elderly_or_disabled": bool(
            outputs.get("has_usda_elderly_disabled", False)
        ),
        "household_all_elderly_or_disabled": bool(
            outputs.get("has_usda_elderly_disabled", False)
        ),
        "all_citizens": True,
        "resources": amount(outputs.get("snap_assets", 0)),
        "dependent_care_costs": amount(outputs.get("snap_dependent_care_deduction", 0)),
        "medical_expenses_for_elderly_or_disabled": medical_expenses_for_deduction(
            amount(outputs.get("snap_excess_medical_expense_deduction", 0))
        ),
        "court_ordered_child_support_payments": amount(
            outputs.get("snap_child_support_deduction", 0)
            + outputs.get("snap_child_support_gross_income_deduction", 0)
        ),
        "rent_or_mortgage": amount(outputs.get("housing_cost", 0)),
        "homeowners_insurance_and_taxes": 0,
        "household_homeless": False,
        "wic_child": False,
        "wic_pregnant": False,
        "wic_postpartum": False,
        "monthly_utility_bills": 0,
        "noncitizen_number": 0,
        "noncitizen_lpr_plus_criteria_number": 0,
        "noneligible_monthly_income": 0,
        **utility_flags(utility_type),
    }
    return payload


def snapscreener_state_key(state: str, outputs: dict[str, Any]) -> str:
    state = state.upper()
    if state != "NY":
        return state

    region = str(outputs.get("snap_utility_region_str", ""))
    if region == "NY_NYC":
        area = "NYC"
    elif region == "NY_NAS":
        area = "NAS"
    else:
        area = "ONY"

    if amount(outputs.get("snap_dependent_care_deduction", 0)) > 0 or bool(
        outputs.get("has_usda_elderly_disabled", False)
    ):
        suffix = "DC"
    elif amount(outputs.get("snap_earned_income", 0)) > 0:
        suffix = "EI"
    else:
        suffix = "XX"
    return f"NY_{area}_{suffix}"


def utility_flags(utility_type: str) -> dict[str, bool]:
    flags = {
        "utility_electricity": False,
        "utility_gas": False,
        "utility_heating": False,
        "utility_phone": False,
        "utility_sewage": False,
        "utility_trash": False,
        "utility_water": False,
    }
    if utility_type == "SUA":
        flags["utility_heating"] = True
    elif utility_type in {"BUA", "LUA"}:
        flags["utility_electricity"] = True
    elif utility_type in {"TUA", "IUA"}:
        flags["utility_phone"] = True
    return flags


def medical_expenses_for_deduction(deduction: float) -> float:
    if deduction <= 0:
        return 0
    return deduction + 35


def amount(value: Any) -> float:
    if value is None:
        return 0.0
    value = float(value)
    if not math.isfinite(value):
        return 0.0
    return round(value, 6)


def run_payloads(
    payloads: list[dict[str, Any]],
    *,
    api_js: Path,
    expected_sha256: str | None = None,
) -> list[dict[str, Any]]:
    pin = (
        expected_sha256
        if expected_sha256 is not None
        else os.environ.get(SNAPSCREENER_API_JS_SHA256_ENV)
    )
    expected = _normalize_sha256(pin)
    resolved_api_js = Path(api_js).resolve()
    _verify_bytes(resolved_api_js.read_bytes(), expected, str(resolved_api_js))
    if not payloads:
        return []
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("Node.js is required to run the SnapScreener oracle")
    cmd = [node, "-e", NODE_RUNNER, "--", str(resolved_api_js), expected]
    result = subprocess.run(
        cmd,
        input=json.dumps(payloads),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        err = result.stderr.strip() or result.stdout.strip()
        if "sha256 mismatch" in err or "expected SHA-256 pin" in err:
            raise ValueError(err)
        raise RuntimeError(err)
    return json.loads(result.stdout)


NODE_RUNNER = r"""
const crypto = require("crypto");
const fs = require("fs");
const apiPath = process.argv[1];
const expectedSha256 = (process.argv[2] || "").trim().toLowerCase();

if (!/^[0-9a-f]{64}$/.test(expectedSha256)) {
  process.stderr.write(`SnapScreener api.js requires a valid 64-hex expected SHA-256 pin, got ${JSON.stringify(expectedSha256)}\n`);
  process.exit(1);
}
const apiBytes = fs.readFileSync(apiPath);
const actualSha256 = crypto.createHash("sha256").update(apiBytes).digest("hex");
if (actualSha256 !== expectedSha256) {
  process.stderr.write(`SnapScreener api.js sha256 mismatch: expected ${expectedSha256}, got ${actualSha256}\n`);
  process.exit(1);
}

globalThis.STATE_HAS_BBCE = false;
globalThis.ELIGIBILITY_TEST_METHOD_DISPLAYED = "";
globalThis.STATE_FULL_NAME = "";
globalThis.urlParams = new URLSearchParams("");
globalThis.CURRENT_PROFILE = {};
globalThis.$ = { extend: Object.assign };
globalThis.location = { pathname: "" };
globalThis.window = { goatcounter: { count() {} } };
globalThis.inFrame = false;
globalThis.snapscreenercom = false;
globalThis.smoothScroll = false;

var STATE_HAS_BBCE = globalThis.STATE_HAS_BBCE;
var ELIGIBILITY_TEST_METHOD_DISPLAYED = globalThis.ELIGIBILITY_TEST_METHOD_DISPLAYED;
var STATE_FULL_NAME = globalThis.STATE_FULL_NAME;
var urlParams = globalThis.urlParams;
var CURRENT_PROFILE = globalThis.CURRENT_PROFILE;
var $ = globalThis.$;
var location = globalThis.location;
var window = globalThis.window;
var inFrame = globalThis.inFrame;
var snapscreenercom = globalThis.snapscreenercom;
var smoothScroll = globalThis.smoothScroll;

eval(apiBytes.toString("utf8"));

let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", chunk => input += chunk);
process.stdin.on("end", () => {
  const payloads = JSON.parse(input);
  const results = payloads.map((payload) => {
    try {
      const result = new SnapAPI.SnapEstimateEntrypoint(payload).calculate();
      return {
        status: result.status,
        estimated_eligibility: result.estimated_eligibility,
        estimated_monthly_benefit: result.estimated_monthly_benefit,
        gross_income_result: result.gross_income_result,
        net_income_result: result.net_income_result,
        errors: result.errors || []
      };
    } catch (error) {
      return {
        status: "ERROR",
        estimated_eligibility: null,
        estimated_monthly_benefit: null,
        gross_income_result: null,
        net_income_result: null,
        errors: [String(error && error.stack ? error.stack : error)]
      };
    }
  });
  process.stdout.write(JSON.stringify(results));
});
"""
