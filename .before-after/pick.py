"""Print the modules under a root that have a companion test, in a fixed order that doesn't depend on any engine. usage: pick.py ROOT HOW_MANY (0: all)"""
import hashlib, sys
from pathlib import Path

root, many = Path(sys.argv[1]).resolve(), int(sys.argv[2])
if many:
    found = [p for p in root.rglob("*.test.yaml") if p.with_name(p.name[:-10] + ".yaml").is_file()]
    found.sort(key=lambda p: hashlib.sha256(str(p.relative_to(root)).encode()).hexdigest())
    print(" ".join(str(p.with_name(p.name[:-10] + ".yaml").relative_to(root)) for p in found[:many]))
