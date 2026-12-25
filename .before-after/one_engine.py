"""Run one engine over programs that weren't written for the change, and record every result.

usage: one_engine.py BINARY RULES_DIR ORACLES_DIR PROGRAMS_DIR OUT_JSON SECONDS
"""
import concurrent.futures as cf
import copy, hashlib, json, os, subprocess, sys, tempfile, time
from pathlib import Path

BIN, RULES, ORACLES, PROGRAMS, OUT = (Path(x).resolve() for x in sys.argv[1:6])
END = time.monotonic() + float(sys.argv[6])
TMP = Path(tempfile.mkdtemp(prefix="before-after-"))


def sha(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def run(args, stdin=None, limit=300):
    try:
        p = subprocess.run([str(BIN), *map(str, args)], input=stdin, capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    return p.returncode, p.stdout, p.stderr


def clean(text):
    return text.replace(str(TMP), "TMP").replace(str(RULES), "RULES").strip()[:600]


def compiled(path, command, program, roots):
    args = [command, "--program", program, "--output", path]
    for root in roots:
        args += ["--rulespec-root", root]
    code, _, err = run(args)
    if code:
        return {"error": clean(err)}, None
    artifact = json.loads(path.read_text())
    body = {k: v for k, v in artifact.items() if k not in ("engine_version", "engine_build")}
    return {"artifact": sha(body), "rules": len(body["program"].get("derived", []))}, artifact


def module(item):
    index, repo, path = item
    if time.monotonic() > END:
        return str(path.relative_to(RULES)), {"unreached": True}
    out = TMP / f"{index}.json"
    record, _ = compiled(out, "compile", path, [repo])
    out.unlink(missing_ok=True)
    return str(path.relative_to(RULES)), record


def results(code, out, err):
    if code:
        return {"error": clean(err)}
    body = json.loads(out)
    return {"results": sha(body["results"]), "count": len(body["results"])}


report = {"engine": json.loads(run(["capabilities"])[1])}

# 1. The New Zealand requests that axiom-oracles commits, on a fresh compile and on its committed artifact.
nz = ORACLES / "conformance/executable/nz-treasury-incomeexplorer"
report["nz"] = {}
fresh = TMP / "nz.json"
report["nz"]["compile-composed"], _ = compiled(fresh, "compile-composed", nz / "composition.yaml", [RULES / "nz-pinned/rulespec-nz"])
requests = json.loads((nz / "requests.json").read_text())["requests"]
for label, artifact, extra in (("fresh", fresh, []), ("committed", nz / "compiled-program.json", ["--accept-artifact-format", "2"])):
    if artifact.exists():
        for row in requests:
            for mode in ("explain", "fast"):
                request = dict(copy.deepcopy(row["request"]), mode=mode)
                report["nz"][f"{label} {row['id']} {mode}"] = results(*run(["run-compiled", "--artifact", artifact, *extra], json.dumps(request)))

# 2. Artifacts that are stored in the repositories: do they load?
empty = json.dumps({"mode": "explain", "dataset": {"inputs": [], "relations": []}, "queries": []})
report["stored"] = {}
for name, path in {
    "axiom-oracles co-snap": ORACLES / "axiom_oracles/adapters/axiom/artifacts/co-snap.compiled.json",
    "axiom-programs universal-credit": PROGRAMS / "artifacts/uk/universal-credit/fy-2026-27.compiled.json",
}.items():
    for extra in ([], ["--accept-artifact-format", "2"]):
        report["stored"][f"{name} {' '.join(extra)}".strip()] = results(*run(["run-compiled", "--artifact", path, *extra], empty))

# 3. Composed programs.
report["programs"] = {}
for base, root in ((ORACLES / "programs", RULES / "rulespec-us"), (RULES / "rulespec-us/programs", RULES / "rulespec-us"), (RULES / "rulespec-uk/programs", RULES / "rulespec-uk")):
    if base.is_dir():
        for i, path in enumerate(sorted(base.rglob("*.yaml"))):
            if path.name.endswith(".test.yaml"):
                continue
            key = f"{'oracles' if base.is_relative_to(ORACLES) else root.name} {path.relative_to(base)}"
            report["programs"][key], _ = compiled(TMP / f"p{i}.json", "compile-composed", path, [root])

# 4. Inputs made for the kinds of program that the changes can refuse. These are not evidence of coverage, only of the edge.
cells = json.loads((ORACLES / ".before-after/edges.json").read_text())
report["edges"] = {}
for name, cell in cells.items():
    for mode in ("explain", "fast"):
        code, out, err = run(["run"], json.dumps(dict(cell, mode=mode)))
        report["edges"][f"{name} {mode}"] = {"error": clean(err)} if code else {"outputs": [r["outputs"] for r in json.loads(out)["results"]]}

# 5. Every RuleSpec module, compiled alone.
items = []
for repo in sorted(RULES.glob("rulespec-*")):
    names = subprocess.check_output(["git", "-C", repo, "ls-files", "-z", "*.yaml"], text=True).split("\0")
    for name in names:
        path = repo / name
        if name and not name.endswith(".test.yaml") and "/.axiom/" not in "/" + name and b"format: rulespec/v1" in path.read_bytes()[:4000]:
            items.append((repo, path))
items.sort(key=lambda x: sha(str(x[1].relative_to(RULES)).encode()))  # a fixed shuffle, so a stop at the limit leaves a fair sample
started = time.monotonic()
with cf.ThreadPoolExecutor(os.cpu_count()) as pool:
    report["modules"] = dict(pool.map(module, ((i, *x) for i, x in enumerate(items))))
got = list(report["modules"].values())
print("modules", len(got), "compiled", sum("artifact" in r for r in got), "refused", sum("error" in r for r in got), "unreached", sum("unreached" in r for r in got), f"{time.monotonic() - started:.0f}s")
for part in ("nz", "stored", "programs", "edges"):
    print(part, len(report[part]), "refused", sum("error" in r for r in report[part].values()))
OUT.write_text(json.dumps(report, indent=1, sort_keys=True))
