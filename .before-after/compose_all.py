"""Compose every saved program once, as axiom-oracles' suites do, with one load of the rules. usage: compose_all.py RULESPEC_US ORACLES OUT_DIR"""
import json, sys, time
from pathlib import Path
from axiom_compose import compose, load_corpus_from_roots, load_spec

us, oracles, out = (Path(x).resolve() for x in sys.argv[1:4])
out.mkdir(parents=True)
t = time.monotonic()
try:
    corpus, how = load_corpus_from_roots([us]), "whole rulespec-us"
except ValueError as error:
    from axiom_compose import CorpusState
    corpus, how = CorpusState(), f"no rules loaded: {error}"
print(how, f"{time.monotonic() - t:.0f}s", flush=True)
index = {"how": how}
paths = [("axiom-oracles", oracles, p) for p in sorted((oracles / "programs").rglob("*.yaml"))]
paths += [("rulespec-us", us, p) for p in sorted((us / "programs").rglob("*.yaml")) if not p.name.endswith(".test.yaml")]
for i, (label, base, path) in enumerate(paths):
    name = f"{label} {path.relative_to(base)}"
    try:
        (out / f"{i}.yaml").write_bytes(compose(load_spec(path), corpus).source)
        index[name] = {"file": f"{i}.yaml"}
    except Exception as error:
        index[name] = {"compose": f"{type(error).__name__}: {error}"[:300]}
(out / "index.json").write_text(json.dumps(index))
print(sum("file" in v for v in index.values() if isinstance(v, dict)), "of", len(paths), "composed")
