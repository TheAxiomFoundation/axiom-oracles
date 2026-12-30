import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import click


@click.group()
def equivalence():
    """Check agreement of scoped Axiom and PolicyEngine formulas."""


@equivalence.command("run")
@click.argument("rule")
@click.option(
    "--engine",
    envvar="AXIOM_EQUIVALENCE_ENGINE",
    required=True,
    show_envvar=True,
    type=click.Path(path_type=Path, dir_okay=False),
)
@click.option(
    "--artifacts",
    envvar="AXIOM_EQUIVALENCE_ARTIFACTS",
    required=True,
    show_envvar=True,
    type=click.Path(path_type=Path, file_okay=False),
)
@click.option(
    "--rulespec",
    envvar="AXIOM_EQUIVALENCE_RULESPEC",
    required=True,
    show_envvar=True,
    help="Full rulespec commit the artifacts were compiled from.",
)
@click.option("--output", "-o", type=click.Path(path_type=Path))
@click.option("--timeout-ms", type=click.IntRange(1, 120000), default=25000)
@click.option(
    "--scoped",
    is_flag=True,
    help="Stop before the whole PolicyEngine program. Such a run never passes.",
)
@click.option(
    "--counts-only",
    is_flag=True,
    help="Print no household or amount, not even in errors. The report keeps them.",
)
def run_rule(
    rule, engine, artifacts, rulespec, output, timeout_ms, scoped, counts_only
):
    """Compare RULE and save one JSON report."""
    from .run import run

    if not re.fullmatch("[0-9a-f]{40}", rulespec):
        raise click.BadParameter("expected a full commit", param_hint="--rulespec")

    target = output or Path("reports") / f"equivalence-{Path(rule).name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)

    def save(report):
        # Keep the last complete JSON if a later write is interrupted.
        with NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent, delete_on_close=False
        ) as tmp:
            json.dump(report, tmp, indent=2, allow_nan=False)
            tmp.write("\n")
            tmp.close()
            Path(tmp.name).replace(target)

    # Invalidate a previous success even if the interpreter is interrupted.
    save(
        {
            "rule": rule,
            "rulespec": rulespec,
            "status": "Unknown",
            "ok": False,
            "error": "Run did not complete",
        }
    )
    result = run(
        rule, engine, artifacts, rulespec, timeout_ms, checkpoint=save, scoped=scoped
    )
    save(result)
    click.echo(f"{rule} · {result['status']} · {target}")
    for w in result["witnesses"]:
        if counts_only:
            click.echo(w["issue"])
            continue
        click.echo(
            f"{w['issue']}  Axiom ${w['axiom']:.2f}  PolicyEngine ${w['policyengine']:.2f}"
        )
    if result.get("missing"):
        click.echo("Known differences absent — " + ", ".join(result["missing"]))
    if result.get("error"):
        # An error can quote a household and both answers.
        kind = result.get("error_type", "Stopped early")
        where = result.get("failed_stage", "outside the stages")
        click.echo(f"{kind} ({where})" if counts_only else result["error"], err=True)
    if "plants" in result:
        p = result["plants"]
        audit = result["audit"]
        click.echo(
            f"{result['tests']['axiom']['count']} households · "
            f"{p['detected']}/{p['checked']} planted errors detected · "
            f"audit {audit['status']} ({audit['undecided']} undecided)"
        )
    if not result["ok"]:
        raise click.exceptions.Exit(1)
