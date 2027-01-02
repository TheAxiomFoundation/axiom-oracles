"""Quantifier-free queries. Dollars are rationals over integral cents."""

import hashlib
from fractions import Fraction

import cvc5
import z3

from .graph import CMP, evaluate, make, nodes

# Short tries for each planted error, each from another solver seed.
SEEDS, QUICK = 12, 2000


class Unknown(RuntimeError):
    pass


def denominator(x):
    """Common denominator for this arithmetic term on integer inputs."""
    import math

    if z3.is_rational_value(x):
        return x.denominator_as_long()
    if z3.is_to_real(x):
        return 1
    if z3.is_add(x) or z3.is_app_of(x, z3.Z3_OP_ITE):
        return math.lcm(*(denominator(a) for a in x.children() if not z3.is_bool(a)))
    if z3.is_mul(x):
        return math.prod(map(denominator, x.children()))
    return 0  # unknown, so retain the tie check


def term(op, args):
    if op == "round":
        scale = 10 ** args[1].as_fraction().numerator
        y = z3.simplify(args[0] * scale)
        step = denominator(y)
        if step == 1:
            return args[0]
        half = y + z3.RealVal("1/2")
        up = z3.ToReal(z3.ToInt(half))
        if step % 2 == 0:
            odd = up != 2 * z3.ToReal(z3.ToInt(up / 2))
            up = z3.If(z3.And(up == half, odd), up - 1, up)
        return up / scale
    if op in CMP:
        return CMP[op](*args)
    if op == "if":
        return z3.If(*args)
    if op == "not":
        return z3.Not(*args)
    if op == "or":
        return z3.Or(*args)
    if op == "and":
        return z3.And(*args)
    if op == "add":
        return z3.Sum(args)
    if op == "mul":
        return args[0] * args[1]
    if op == "sub":
        return args[0] - args[1]
    if op == "div":
        return args[0] / args[1]
    if op == "floor":
        return z3.ToReal(z3.ToInt(args[0]))
    if op == "ceil":
        return -z3.ToReal(z3.ToInt(-args[0]))
    if op in {"min", "max"}:
        value = args[0]
        for x in args[1:]:
            value = z3.If(value <= x if op == "min" else value >= x, value, x)
        return value
    raise ValueError(f"unsupported solver operation {op}")


def encode(root, cache):
    if root in cache:
        return cache[root]
    if root.op == "input":
        if root.kind == "bool":
            result = z3.Bool(root.value)
        else:
            result = z3.ToReal(z3.Int(root.value))
            if root.kind == "money":
                result = result / 100
    elif root.op in {"number", "bool", "fixed"}:
        result = (
            z3.BoolVal(root.value)
            if root.kind == "bool"
            else z3.RealVal(str(root.value))
        )
    else:
        result = term(root.op, [encode(a, cache) for a in root.args])
    cache[root] = z3.simplify(result)
    return cache[root]


def confirm(smt, timeout):
    other = cvc5.Solver(cvc5.TermManager())
    other.setOption("tlimit-per", str(timeout))
    parser = cvc5.InputParser(other)
    parser.setStringInput(cvc5.InputLanguage.SMT_LIB_2_6, smt, "equivalence")
    while True:
        command = parser.nextCommand()
        if command.isNull():
            break
        response = command.invoke(other, parser.getSymbolManager())
        if response.strip() not in {"", "success"}:
            raise Unknown(f"cvc5 parsing: {response}")
    answer = other.checkSat()
    if not answer.isUnsat():
        raise Unknown(f"Z3 unsat, cvc5 {answer}")


def check(expr, timeout, seed=0):
    solver = z3.Solver()
    solver.set(timeout=timeout, random_seed=seed)
    solver.add(expr)
    smt = "(set-logic ALL)\n" + solver.sexpr()
    # Both parsers consume the same bytes, including declarations and casts.
    solver.reset()
    solver.from_string(smt)
    answer = solver.check()
    if answer == z3.unknown:
        raise Unknown(f"Z3: {solver.reason_unknown()}")
    if answer == z3.unsat:
        confirm(smt, timeout)
    return (solver.model() if answer == z3.sat else None), hashlib.sha256(
        smt.encode()
    ).hexdigest()


def household(case, model):
    values = {}
    for key, item in case.fields.items():
        kind = item.get("kind", "money")
        symbol = z3.Bool(key) if kind == "bool" else z3.Int(key)
        value = model.eval(symbol, model_completion=True)
        if kind == "bool":
            values[key] = z3.is_true(value)
        elif kind == "int":
            values[key] = value.as_long()
        else:
            values[key] = Fraction(value.as_long(), 100)
    return values


def relaxed(expr):
    """Superset for proving an integral bound. Each floor is in (x-1,x].

    Reuse a single fresh symbol for each common subexpression. An unsat
    result transfers to exact floors. Sat here proves nothing.
    """
    bounds = []
    memo = {}

    def visit(x):
        key = x.get_id()
        if key in memo:
            return memo[key]
        if z3.is_to_real(x):
            child = x.arg(0)
            value = z3.Real(f"relaxed_{len(memo)}")
            if z3.is_to_int(child):
                arg = visit(child.arg(0))
                value = z3.Real(f"relaxed_{len(memo)}")
                bounds.extend((value <= arg, arg < value + 1))
        elif not x.num_args():
            value = x
        else:
            value = x.decl()(*map(visit, x.children()))
        memo[key] = value
        return value

    return z3.simplify(z3.And(visit(expr), *bounds))


def products(expr):
    """Relax variable products, preserving zero and order for shared factors."""
    terms = {}
    shared = {}
    guards = []

    def visit(x):
        key = x.get_id()
        if key in terms:
            return terms[key]
        args = [visit(a) for a in x.children()]
        result = x.decl()(*args) if args else x
        if (
            z3.is_mul(x)
            and len(args) == 2
            and all(z3.is_real(a) and not z3.is_rational_value(a) for a in args)
        ):
            a, b = args
            result = z3.FreshReal("product")
            guards.extend(
                [
                    z3.Implies(z3.Or(a == 0, b == 0), result == 0),
                    z3.Implies(z3.And(a >= 0, b >= 0), result >= 0),
                ]
            )
            for factor, base in ((a, b), (b, a)):
                others = shared.setdefault(factor, [])
                for other, value in others:
                    guards.append(
                        z3.Implies(z3.And(factor >= 0, base <= other), result <= value)
                    )
                    guards.append(
                        z3.Implies(z3.And(factor >= 0, base >= other), result >= value)
                    )
                others.append((base, result))
        terms[key] = result
        return result

    body = visit(expr)
    return z3.And(body, *guards)


class Search:
    def __init__(self, case, timeout):
        self.case, self.timeout = case, timeout
        self.cache = {}
        self.additional = []
        # A fixed phaseout input can turn a witness query into linear arithmetic.
        self.factors = set()
        for root in (case.axiom, case.policyengine):
            for node in nodes(root):
                if node.nonlinear:
                    for arg in node.args:
                        parts = nodes(arg)
                        if any(n.op == "div" for n in parts):
                            self.factors.update(
                                n.value
                                for n in parts
                                if n.op == "input" and n.kind == "money"
                            )
        self.scope = z3.simplify(z3.And(*[encode(x, self.cache) for x in case.scope]))

    def _check(self, expr, timeout, seed=0):
        if self.factors and not (z3.is_true(expr) or z3.is_false(expr)):
            simple = z3.And(expr, *[z3.Int(k) == 0 for k in sorted(self.factors)])
            model, digest = check(simple, timeout, seed)
            if model is not None:
                return model, digest
            # Only a negative answer transfers from the wider product domain.
            model, digest = check(products(expr), timeout, seed)
            if model is None:
                return None, digest
        return check(expr, timeout, seed)

    def _try(self, expr):
        """Decide a planted error, with several short tries before the long ones.

        Z3 finds most of these households at once or not for minutes, and the
        seed decides which. No seed can change an answer, only the time.
        """
        quick = min(QUICK, self.timeout)
        tries = [(quick, seed) for seed in range(SEEDS)]
        for timeout, seed in [*tries, (self.timeout, 0), (4 * self.timeout, 0)]:
            try:
                return self._check(expr, timeout, seed)
            except Unknown as exc:
                last = exc
        raise last

    def query(self, condition=None, *, bound=False, prefer=False):
        expr = self.scope
        if condition is not None:
            expr = z3.simplify(z3.And(expr, encode(condition, self.cache)))
        if bound:
            model, digest = check(relaxed(expr), self.timeout)
            if model is None:
                return None, {
                    "z3": "unsat",
                    "cvc5": "unsat",
                    "sha256": digest,
                    "relaxed": True,
                }
        model = None
        if prefer:
            # Prefer a simple, whole-dollar witness. Always fall back to cents.
            simple = z3.And(
                expr,
                *[
                    z3.Int(k) % 1000 == 0
                    for k, v in self.case.fields.items()
                    if v.get("kind", "money") == "money"
                ],
            )
            model, digest = self._check(simple, self.timeout)
        if model is None:
            model, digest = self._check(expr, self.timeout)
        if model is None:
            return None, {"z3": "unsat", "cvc5": "unsat", "sha256": digest}
        env = household(self.case, model)
        if not all(evaluate(p, env) for p in self.case.scope) or (
            condition is not None and not evaluate(condition, env)
        ):
            raise ValueError("model failed exact cent recheck")
        return env, {"z3": "sat", "sha256": digest}

    def plants(self, side, probes=()):
        root = getattr(self.case, side)
        base = encode(root, self.cache)
        graph = nodes(root)
        precision = {x.args[1] for x in graph if x.op == "round"}
        points = []
        for env in probes:
            pairs = []
            for k, x in env.items():
                if isinstance(x, bool):
                    pairs.append((z3.Bool(k), z3.BoolVal(x)))
                else:
                    units = 100 if self.case.env[k].kind == "money" else 1
                    pairs.append((z3.Int(k), z3.IntVal(int(x * units))))
            points.append(pairs)
        # Re-encode only ancestors. Replacing a shared SMT numeral would
        # accidentally change every occurrence, including independent sites.
        for i, n in enumerate(graph):
            if n.op == "number":
                new = n.value + 1 if n.value != -1 else n.value - 1
                if n in precision and n.value > 0:
                    new = n.value - 1
                changed = z3.RealVal(str(new))
                description = f"{n.value} to {new}"
            elif n.op in {"min", "max"}:
                op = "max" if n.op == "min" else "min"
                changed = term(op, [self.cache[a] for a in n.args])
                description = f"{n.op} to {op}"
            else:
                continue
            patch = {n: z3.simplify(changed)}
            for parent in graph[i + 1 :]:
                if any(a in patch for a in parent.args):
                    revised = z3.simplify(
                        term(
                            parent.op,
                            [patch.get(a, self.cache[a]) for a in parent.args],
                        )
                    )
                    if not revised.eq(self.cache[parent]):
                        patch[parent] = revised
            revised = patch.get(root, base)
            test = z3.simplify(z3.And(self.scope, base != revised))
            # A concrete SAT certificate is sufficient for detection. Use Z3
            # on the same scope and the single-site mutant, first at seeded
            # points, then on the entire domain if none distinguish it.
            if not z3.is_false(test):
                for point in points:
                    probe = z3.simplify(z3.substitute(test, *point))
                    if z3.is_true(probe):
                        test = probe
                        break
                else:
                    # Every path by which the edit could affect the output
                    # passes through these nodes. This helps the solvers find
                    # narrow counterexamples before insensitive rounding steps.
                    required = {n: {n}}
                    for parent in graph[i + 1 :]:
                        if parent in patch:
                            paths = [required[x] for x in parent.args if x in required]
                            required[parent] = {parent} | set.intersection(*paths)
                    test = z3.And(
                        test,
                        *[
                            patch[x] != self.cache[x]
                            for x in graph
                            if x in required.get(root, ()) and x not in (n, root)
                        ],
                    )
            site = {
                "case": self.case.label,
                "side": side,
                "node": i,
                "variable": n.source,
                "change": description,
            }
            try:
                result, _ = self._try(test)
            except Unknown as exc:
                yield {**site, "undecided": True, "why": str(exc)}
                continue
            why = None
            if result is None:
                why = (
                    "unchanged after simplification with fixed inputs"
                    if revised.eq(base)
                    else "no in-scope input changes this output (both solvers)"
                )
            yield {**site, "why": why}


def differs(a, b, gap):
    return make(
        "or",
        make("gte", make("sub", a, b), gap),
        make("gte", make("sub", b, a), gap),
    )


def sturdy(s, test, env, spec):
    """Prefer an example that the real programs' own rounding can't erase.

    The answer to test stands either way. A solver often returns a gap barely
    over the threshold, and a replay within its limit can then fall below it.
    """
    a, b = s.case.axiom, s.case.policyengine
    room = spec["gap"] + sum(Fraction(str(x)) for x in spec.get("limits", {}).values())
    if abs(evaluate(a, env) - evaluate(b, env)) >= room:
        return env
    try:
        better, _ = s.query(make("and", test, differs(a, b, room)))
    except Unknown:
        return env
    return better or env


def search(spec, cases, timeout):
    if not cases or [case.label for case in cases] != spec["cases"]:
        raise ValueError("incomplete scope inventory")
    searches = [Search(c, timeout) for c in cases]
    queries = []
    for s in searches:
        env, result = s.query()
        queries.append({"case": s.case.label, "ask": "scope", **result})
        if env is None:
            raise ValueError(f"empty scope for {s.case.label}")
        s.scope_example = env
    witnesses = []
    found = set()
    known = spec.get("known", [])
    for s in searches:
        case = s.case
        a, b = case.axiom, case.policyengine
        gap = differs(a, b, spec["gap"])
        outside = [gap]
        for item in known:
            issue = item["issue"]
            region = case.known(item)
            outside.append(make("not", region))
            # Finding another exact rounding witness may be expensive. The
            # stronger bound question below still runs for every size.
            if issue in found and "max_gap" in item:
                queries.append({"case": case.label, "ask": issue, "z3": "not asked"})
                continue
            test = make("and", gap, region)
            env, result = s.query(test, prefer=issue not in found)
            queries.append({"case": case.label, "ask": issue, **result})
            if env is None:
                continue
            env = sturdy(s, test, env, spec)
            if issue in found:
                s.additional.append((issue, case, env))
            else:
                found.add(issue)
                witnesses.append((issue, case, env))
            if issue in case.isolated:
                residual = differs(a, case.isolated[issue], spec["gap"])
                extra, result = s.query(make("and", test, residual))
                label = f"residual:{issue}"
                queries.append({"case": case.label, "ask": label, **result})
                if extra is not None:
                    extra = sturdy(s, make("and", test, residual), extra, spec)
                    witnesses.append((label, case, extra))

        bounds = [item["max_gap"] for item in known if "max_gap" in item]
        bound = (
            bool(bounds)
            and all(type(n) is int for n in bounds)
            and a.kind == b.kind == "int"
        )
        if bound:
            # Integer outputs strictly above N differ by at least N+1.
            regions = [case.known(item) for item in known if "max_gap" not in item]
            test = make(
                "and",
                differs(a, b, max(spec["gap"], max(bounds) + 1)),
                *(make("not", region) for region in regions),
            )
        else:
            test = make("and", *outside)
        env, result = s.query(test, bound=bound)
        queries.append({"case": case.label, "ask": "outside", **result})
        if env is not None:
            witnesses.append(("outside", case, sturdy(s, test, env, spec)))
    return queries, witnesses, searches
