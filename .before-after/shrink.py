"""Keep what a comparison needs from an engine-pin-diff report: counts, every case's classes, and each non-PASS row in full."""
import hashlib, json, sys
from collections import Counter

d = json.load(open(sys.argv[1]))
digest = lambda v: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()[:16]
cases, moved = [], []
kinds = Counter()
for c in d["cases"]:
    o = c["outcomes"]
    same = {m: o["old"].get(m) == o["new"].get(m) for m in o["old"]}
    answered = {s: sorted(m for m, v in o[s].items() if "value" in v) for s in o}
    kinds[(c["kind"], "same" if all(same.values()) else "moved", "answered" if answered["old"] else "refused before", "answered" if answered["new"] else "refused after")] += 1
    cases.append([c["module"], c["name"], c["kind"], digest(o["old"]), digest(o["new"])])
    if not all(same.values()):
        moved.append({k: c[k] for k in ("module", "name", "kind", "output", "period_start", "outcomes", "comparisons")})
out = {
    "engines": {k: v["ref"] for k, v in d["engines"].items()}, "repository_commit": d["repository_commit"], "root": d["root"].rsplit("/", 2)[-2:],
    "counts": d.get("counts"), "modules": len(d["modules"]),
    "modules_compiled": {s: sum(m["compile_errors"].get(s) is None for m in d["modules"] if "compile_errors" in m) for s in ("old", "new")},
    "compile_errors_differ": [m for m in d["modules"] if m.get("compile_errors", {}).get("old") != m.get("compile_errors", {}).get("new")],
    "kinds": {" | ".join(k): v for k, v in sorted(kinds.items())}, "moved": moved, "cases": cases,
    "incomplete": Counter(str(e.get("error"))[:140] for e in d.get("incomplete", [])).most_common(40),
}
json.dump(out, open(sys.argv[2], "w"), indent=1)
print(json.dumps({k: out[k] for k in ("engines", "root", "counts", "modules", "modules_compiled", "kinds")}, indent=1), "moved", len(moved))
