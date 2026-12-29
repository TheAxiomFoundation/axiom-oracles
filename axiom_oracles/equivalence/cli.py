import json
from pathlib import Path

import click


@click.group()
def equivalence():
    """Check agreement of scoped Axiom and PolicyEngine formulas."""


@equivalence.command("run")
@click.argument("rule")
@click.option(
    "--engine", envvar="AXIOM_EQUIVALENCE_ENGINE", type=click.Path(path_type=Path)
)
@click.option(
    "--artifacts", envvar="AXIOM_EQUIVALENCE_ARTIFACTS", type=click.Path(path_type=Path)
)
@click.option("--output", "-o", type=click.Path(path_type=Path))
@click.option("--timeout-ms", type=click.IntRange(1, 120000), default=25000)
def run_rule(rule, engine, artifacts, output, timeout_ms):
    """Compare RULE and save one JSON report."""
    from .run import ARTIFACTS, BINARY, run

    target = output or Path("reports") / f"equivalence-{Path(rule).name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    # Invalidate a previous success even if the interpreter is interrupted.
    target.write_text(
        json.dumps(
            {
                "rule": rule,
                "status": "Unknown",
                "ok": False,
                "error": "Run did not complete",
            }
        )
        + "\n"
    )
    result = run(rule, engine or BINARY, artifacts or ARTIFACTS, timeout_ms)
    target.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    click.echo(f"{rule} · {result['status']} · {target}")
    for w in result["witnesses"]:
        click.echo(
            f"{w['issue']}  Axiom ${w['axiom']:.2f}  PolicyEngine ${w['policyengine']:.2f}"
        )
    if result.get("missing"):
        click.echo("Known differences absent — " + ", ".join(result["missing"]))
    if result.get("error"):
        click.echo(result["error"], err=True)
    if "plants" in result:
        p = result["plants"]
        click.echo(
            f"{result['tests']['axiom']['count']} households · {p['detected']}/{p['checked']} planted errors detected"
        )
    if not result["ok"]:
        raise click.exceptions.Exit(1)
