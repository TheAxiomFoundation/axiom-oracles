"""usage: more.py BINARIES_DIR RULES_DIR EDGES OUT COMPOSED_DIR. Composed programs, made-up edges, and cyclic artifacts written by the older engine and read by both."""
import concurrent.futures as cf
import hashlib, json, subprocess, sys, tempfile
from pathlib import Path

BINS, RULES, EDGES, OUT, COMPOSED = (Path(x).resolve() for x in sys.argv[1:6])
TMP = Path(tempfile.mkdtemp(prefix="more-"))
SHAS = {"353 before": "c2bf7902766cc1ded7dd6b1c3ad1ecff22876214", "353 after": "d51c2634d92517f40d4348264de0330a5848589c", "354 before": "ac82bad532aeb06f3590fb1f0ce8b3f1e9b76ffa", "354 after": "ba853644847fc3815e8ff176ead6954ce6434097"}
BIN = {k: BINS / f"engine-{v}" / "axiom-rules-engine" for k, v in SHAS.items()}
clean = lambda t: t.replace(str(TMP), "TMP").replace(str(RULES), "RULES").strip()[:500]


def run(which, args, stdin=None):
    p = subprocess.run([str(BIN[which]), *map(str, args)], input=stdin, capture_output=True, text=True, timeout=600)
    return p.returncode, p.stdout, p.stderr


def digest(path):
    d = json.loads(path.read_text())
    return hashlib.sha256(json.dumps({k: v for k, v in d.items() if k not in ("engine_version", "engine_build")}, sort_keys=True).encode()).hexdigest()


report = {"programs": {}, "edges": {}, "cycles": {}, "engines": {k: json.loads(run(k, ["capabilities"])[1])["engine_build"] for k in BIN}}


def program(item):
    name, entry = item
    if "file" not in entry:
        return name, entry
    row = {}
    for which in BIN:
        out = TMP / f"{Path(entry['file']).stem}-{which.replace(' ', '-')}.json"
        code, _, err = run(which, ["compile-composed", "--program", COMPOSED / entry["file"], "--rulespec-root", RULES / "rulespec-us", "--output", out])
        row[which] = {"error": clean(err)} if code else {"artifact": digest(out), "rules": len(json.loads(out.read_text())["program"]["derived"])}
        out.unlink(missing_ok=True)
    return name, row


index = json.loads((COMPOSED / "index.json").read_text())
report["how"] = index.pop("how")
with cf.ThreadPoolExecutor(4) as pool:
    report["programs"] = dict(pool.map(program, index.items()))

# Modules that carry module.kind: the plain compile command refuses them, so they go through compile-composed from outside the checkout.
def kept(item):
    i, name = item
    copy = TMP / f"kept-{i}.yaml"
    copy.write_bytes((RULES / name).read_bytes())
    row = {}
    for which in BIN:
        out = TMP / f"kept-{i}-{which.replace(' ', '-')}.json"
        code, _, err = run(which, ["compile-composed", "--program", copy, "--rulespec-root", RULES / name.split("/")[0], "--output", out])
        row[which] = {"error": clean(err)} if code else {"artifact": digest(out), "rules": len(json.loads(out.read_text())["program"]["derived"])}
        out.unlink(missing_ok=True)
    return name, row


names = json.loads(Path(__file__).with_name("composed-in-tree.json").read_text())
with cf.ThreadPoolExecutor(4) as pool:
    report["kept"] = dict(pool.map(kept, enumerate(names)))

for name, cell in json.loads(EDGES.read_text()).items():
    for mode in ("explain", "fast"):
        for which in BIN:
            code, out, err = run(which, ["run"], json.dumps(dict(cell, mode=mode)))
            report["edges"].setdefault(f"{name} | {mode}", {})[which] = {"error": clean(err)} if code else {k: v.get("value") for k, v in json.loads(out)["results"][0]["outputs"].items()}

HEAD = """format: rulespec/v1
inputs:
  - {name: vouched, entity: Person, dtype: Boolean}
  - {name: listed, entity: Household, dtype: Boolean}
rules:
  - name: member_of
    kind: data_relation
    data_relation: {arity: 2, arguments: [Person, Household]}
  - name: sponsor_of
    kind: data_relation
    data_relation: {arity: 2, arguments: [Person, Person]}
"""
derived = lambda name, source, cur, rel, slots, formula: f"""  - name: {name}
    kind: derived_relation
    derived_relation: {{arity: 2, slot_entities: [{slots}], current_slot: {cur}, related_slot: {rel}, source_relation: {source}}}
    versions:
      - effective_from: 2026-01-01
        formula: {formula}
"""
total = lambda relation, entity: f"""  - name: total
    kind: derived
    entity: {entity}
    dtype: Integer
    period: Month
    versions:
      - effective_from: 2026-01-01
        formula: len({relation})
"""
modules = {
    "one relation reads itself": HEAD + derived("selected", "sponsor_of", 0, 1, "Person, Person", "candidate.vouched or only_related(selected, vouched) == true") + total("selected", "Person"),
    "two relations read each other": HEAD + derived("in_house", "member_of", 1, 0, "Person, Household", "only_related(of_person, listed) == true") + derived("of_person", "member_of", 0, 1, "Person, Household", "only_related(in_house, vouched) == true") + total("in_house", "Household"),
    "control, no cycle": HEAD + derived("of_person", "member_of", 0, 1, "Person, Household", "listed") + derived("in_house", "member_of", 1, 0, "Person, Household", "only_related(of_person, listed) == true") + total("in_house", "Household"),
}
empty = json.dumps({"mode": "explain", "dataset": {"inputs": [], "relations": []}, "queries": []})
for i, (name, text) in enumerate(modules.items()):
    root = TMP / f"m{i}" / "rulespec-us"
    path = root / "us/policies/made-up/cycle.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    row = report["cycles"][name] = {}
    for which in BIN:
        out = TMP / f"m{i}-{which[:3]}-{which[4:]}.json"
        code, _, err = run(which, ["compile", "--program", path, "--rulespec-root", root, "--output", out])
        row[f"{which}: compiles"] = clean(err) if code else "yes"
    for pr in ("353", "354"):
        old = TMP / f"m{i}-{pr}-before.json"
        if old.exists():
            for which in (f"{pr} before", f"{pr} after"):
                code, _, err = run(which, ["run-compiled", "--artifact", old], empty)
                row[f"{which}: loads the artifact that the older engine wrote"] = clean(err) if code else "yes"
OUT.write_text(json.dumps(report, indent=1, sort_keys=True))
print(json.dumps({"edges": report["edges"], "cycles": report["cycles"]}, indent=1))
