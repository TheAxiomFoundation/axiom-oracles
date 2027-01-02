"""Scoped translation and an independent check against the installed US model."""

import csv
import inspect
import sys
import time
from contextlib import contextmanager
from hashlib import sha256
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
        system.variables_dir = root / "variables"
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
        loaded = set()
        installed = [Path(path) for group in files.values() for path in group]
        for name in sorted(set(spec["variables"])):
            if name not in files:
                # A few files define several variables under another file name.
                files[name] = [
                    path
                    for path in installed
                    if f"class {name}(Variable)" in path.read_text(encoding="utf-8")
                ]
            if len(files[name]) != 1:
                raise ValueError(f"missing or ambiguous installed variable {name}")
            path = files[name][0]
            if path not in loaded:
                system.add_variables_from_file(str(path))
                loaded.add(path)
            if name not in system.variables:
                raise ValueError(f"{path} did not define {name}")
        yield system
    finally:
        if temporary:
            for key in list(sys.modules):
                if key == package or key.startswith(package + "."):
                    del sys.modules[key]


def parameter_value(value):
    """Snapshot the actual rows read, including ordered lists and entire scales."""
    kind = type(value).__name__
    if kind == "MarginalRateTaxScale":
        return kind, tuple(value.thresholds), tuple(value.rates)
    if kind == "SingleAmountTaxScale":
        return kind, tuple(value.thresholds), tuple(value.amounts)
    if isinstance(value, (list, tuple)):
        return kind, tuple(map(parameter_value, value))
    return kind, value


def formula_at(system, name, period):
    try:
        v = system.variables[name]
        formula = v.get_formula(period)
        # Declarative sums have no Python formula. Check their class source
        # and the actual attributes, which reforms can replace at runtime.
        obj = formula if formula is not None else type(v)
        return (
            Path(inspect.getsourcefile(obj)).resolve(),
            sha256(inspect.getsource(obj).encode()).hexdigest(),
            v.adds,
            v.subtracts,
            v.defined_for,
            v.entity.key,
            v.definition_period,
            v.value_type.__name__,
            tuple(v.possible_values.__members__)
            if getattr(v, "possible_values", None)
            else (),
        )
    except (KeyError, TypeError, OSError, AttributeError) as exc:
        raise ValueError(f"{name}: cannot identify formula at {period}: {exc}") from exc


def check_country(system, period, reads, formulas):
    params = system.parameters(period)
    for path, expected in reads.items():
        value = params
        try:
            for key in path:
                value = value[key]
        except (KeyError, AttributeError, TypeError) as exc:
            raise ValueError(f"missing parameter {'.'.join(path)} at {period}") from exc
        if parameter_value(value) != expected:
            raise ValueError(f"parameter mismatch at {period}: {'.'.join(path)}")
    for name, expected in formulas.items():
        if formula_at(system, name, period) != expected:
            raise ValueError(f"formula mismatch at {period}: {name}")


def load_country():
    """Start the ordinary country import once in the fresh replay worker."""
    start = time.monotonic()
    from policyengine_us import Simulation

    if Simulation.default_tax_benefit_system_instance is None:
        raise ValueError("no default US system")
    return round(time.monotonic() - start, 3)
