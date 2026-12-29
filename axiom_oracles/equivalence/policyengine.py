"""Load the selected installed US variables into PolicyEngine Core.

The full country initializer also loads unrelated state programs, surveys and
reforms. For these scoped checks use Core's public variable and parameter
loaders and its ordinary Simulation, with the same system for both runs.
"""

import csv
import sys
from contextlib import contextmanager
from importlib import metadata
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec
from pathlib import Path


@contextmanager
def model(spec):
    from policyengine_core.parameters import ParameterNode, load_parameter_file
    from policyengine_core.taxbenefitsystems import TaxBenefitSystem

    dist = metadata.distribution("policyengine-us")
    root = Path(dist.locate_file("policyengine_us")).resolve()
    files = {}
    for path, *_ in csv.reader(dist.read_text("RECORD").splitlines()):
        if path.startswith("policyengine_us/variables/") and path.endswith(".py"):
            files.setdefault(Path(path).stem, []).append(dist.locate_file(path))

    # Import the installed model API and entity definitions without running
    # the package's eager all-program system constructor. Restore the namespace.
    package = "policyengine_us"
    temporary = package not in sys.modules
    if temporary:
        module = module_from_spec(ModuleSpec(package, None, is_package=True))
        module.__path__ = [str(root)]
        module.__file__ = str(root / "__init__.py")
        sys.modules[package] = module
    try:
        from policyengine_us import entities

        if Path(entities.__file__).resolve().parent != root:
            raise ValueError("PolicyEngine source and distribution mismatch")
        system = TaxBenefitSystem(entities.entities)
        tree = ParameterNode("", data={})
        for name in spec["parameters"]:
            parent = tree
            *parts, key = name.split(".")
            prefix = []
            for part in parts:
                prefix.append(part)
                if part not in parent.children:
                    parent.add_child(part, ParameterNode(".".join(prefix), data={}))
                parent = parent.children[part]
            path = root / "parameters" / Path(*parts) / key
            if not path.is_dir():
                path = path.with_suffix(".yaml")
            parent.add_child(key, load_parameter_file(str(path), name))
        system.parameters = tree
        for name in sorted(set(spec["variables"])):
            if len(files.get(name, [])) != 1:
                raise ValueError(f"missing or ambiguous installed variable {name}")
            system.add_variables_from_file(str(files[name][0]))
        yield system
    finally:
        if temporary:
            for key in list(sys.modules):
                if key == package or key.startswith(package + "."):
                    del sys.modules[key]
