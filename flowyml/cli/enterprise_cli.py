"""Enterprise CLI commands for stack governance.

Extends the main ``flowyml`` CLI with commands for enterprise stack management,
policy validation, and audit.

Commands::

    flowyml stack list          # List all stacks (local + remote)
    flowyml stack inspect NAME  # Detailed stack definition view
    flowyml stack import URI    # Import stacks from remote source
    flowyml stack lock          # Lock resolved stacks
    flowyml stack verify        # Verify locked stacks match their digests
    flowyml stack diff A B      # Compare two stack definitions

    flowyml policy check        # Validate policies for a stack/env

    flowyml runs list           # List audit records
    flowyml runs inspect ID     # Show audit detail
"""

from __future__ import annotations

import rich_click as click
from flowyml.cli.rich_utils import recho


# ── Stack Enterprise Commands ─────────────────────────────────────────


@click.group("stack-enterprise")
def stack_enterprise_cli() -> None:
    """Enterprise stack management commands."""
    pass


@stack_enterprise_cli.command("list")
@click.option("--source", "-s", help="Filter by source URI")
@click.option("--format", "fmt", type=click.Choice(["table", "json", "yaml"]), default="table")
def stack_list(source: str | None, fmt: str) -> None:
    """List all available stacks across all sources.

    Shows stacks from local YAML files, project config sources, and
    the global registry.
    """
    from flowyml.cli.rich_utils import get_console, RICH_AVAILABLE

    try:
        from flowyml.stacks.enterprise.resolver import StackResolver

        resolver = StackResolver()
        stacks = resolver.list_stacks()

        if not stacks:
            recho("[yellow]ℹ️  No stacks found.")
            recho("   Create stack YAML files in stacks/ or configure registry.sources in flowyml.yaml.")
            return

        if fmt == "json":
            import json

            data = [{"name": s.name, "version": s.version, "source": s.source} for s in stacks]
            recho(json.dumps(data, indent=2))
            return

        if fmt == "yaml":
            import yaml

            data = [{"name": s.name, "version": s.version, "source": s.source} for s in stacks]
            recho(yaml.safe_dump(data, default_flow_style=False))
            return

        console = get_console()
        if RICH_AVAILABLE and console:
            from rich.table import Table as RichTable
            from rich import box as rich_box

            table = RichTable(
                title="[bold cyan]📦 Available Stacks[/bold cyan]",
                box=rich_box.ROUNDED,
                border_style="cyan",
            )
            table.add_column("Name", style="cyan bold", width=25)
            table.add_column("Version", style="green", width=12)
            table.add_column("Source", style="dim", width=40)

            for s in stacks:
                table.add_row(
                    s.name,
                    s.version or "—",
                    s.source or "local",
                )
            console.print(table)
        else:
            recho(f"Found {len(stacks)} stacks:\n")
            for s in stacks:
                recho(f"  {s.name} (v{s.version or '?'}) — {s.source or 'local'}")

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error listing stacks: {e}", err=True)


@stack_enterprise_cli.command("inspect")
@click.argument("stack_name")
@click.option("--version", "-v", help="Stack version")
def stack_inspect(stack_name: str, version: str | None) -> None:
    """Show detailed information about a stack definition."""
    from flowyml.cli.rich_utils import get_console, RICH_AVAILABLE

    try:
        from flowyml.stacks.enterprise.resolver import StackResolver

        resolver = StackResolver()
        try:
            definition = resolver.resolve(stack=stack_name)
        except Exception as e:
            recho(f"[red]✗ Stack '{stack_name}' not found: {e}", err=True)
            return

        console = get_console()
        if RICH_AVAILABLE and console:
            from rich.panel import Panel
            from rich.syntax import Syntax
            import yaml

            data = definition.model_dump(mode="json", by_alias=True, exclude_none=True)
            yaml_str = yaml.safe_dump(data, sort_keys=False, default_flow_style=False)

            panel = Panel(
                Syntax(yaml_str, "yaml", theme="monokai"),
                title=f"[bold cyan]📦 {definition.name} v{definition.version}[/bold cyan]",
                subtitle=f"[dim]backend: {definition.backend} | digest: {definition.compute_digest()[:20]}...[/dim]",
                border_style="cyan",
            )
            console.print(panel)
        else:
            import yaml

            data = definition.model_dump(mode="json", by_alias=True, exclude_none=True)
            recho(yaml.safe_dump(data, sort_keys=False, default_flow_style=False))

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error inspecting stack: {e}", err=True)


@stack_enterprise_cli.command("import")
@click.argument("source_uri")
def stack_import(source_uri: str) -> None:
    """Import stacks from a remote source.

    Downloads stack definitions from a Git repository, HTTP URL, or
    registry index and caches them locally.

    Examples:
        flowyml stack import github://my-org/flowyml-stacks@v1.2.0

        flowyml stack import https://registry.example.com/stacks/prod.yaml
    """
    try:
        from flowyml.stacks.enterprise.resolver import StackResolver

        resolver = StackResolver()
        definition = resolver.resolve_from_uri(source_uri)

        recho(f"[green]✓ Imported stack from {source_uri}:")
        recho(f"  • {definition.name} v{definition.version} (backend: {definition.backend})")

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error importing stacks: {e}", err=True)


@stack_enterprise_cli.command("lock")
@click.option("--stack", "stack_name", help="Stack name to lock (default: all from project config)")
def stack_lock(stack_name: str | None) -> None:
    """Lock stack definitions for reproducible execution.

    Creates or updates the flowyml.lock file with digest hashes of
    resolved stack definitions.
    """
    try:
        from flowyml.stacks.enterprise.lock import StackLockManager
        from flowyml.stacks.enterprise.resolver import StackResolver

        resolver = StackResolver()
        lock_manager = StackLockManager()

        if stack_name:
            # Lock a single stack
            try:
                definition = resolver.resolve(stack=stack_name)
            except Exception as e:
                recho(f"[red]✗ Stack '{stack_name}' not found: {e}", err=True)
                return

            lock_manager.lock(stack_name, definition, source_uri="local")
            recho(f"[green]✓ Locked stack '{stack_name}' (digest: {definition.compute_digest()[:20]}...)")
        else:
            # Lock all stacks from project config
            from flowyml.stacks.enterprise.project_config import load_project_config

            config = load_project_config()
            if config is None:
                recho("[yellow]ℹ️  No flowyml.yaml found. Specify --stack <name> explicitly.")
                return

            locked = 0
            for env_name, env_config in config.environments.items():
                try:
                    definition = resolver.resolve(stack=env_config.stack)
                    if definition:
                        lock_manager.lock(env_config.stack, definition, source_uri="project-config")
                        locked += 1
                        recho(f"  ✓ {env_config.stack} (env: {env_name})")
                except Exception as e:
                    recho(f"  ✗ {env_config.stack} (env: {env_name}): {e}")

            recho(f"\n[green]✓ Locked {locked} stack(s) → flowyml.lock")

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error locking stacks: {e}", err=True)


@stack_enterprise_cli.command("verify")
def stack_verify() -> None:
    """Verify all locked stacks match their recorded digests.

    Reads flowyml.lock and checks that each stack definition still
    matches the locked digest.
    """
    try:
        from flowyml.stacks.enterprise.lock import StackLockManager

        lock_manager = StackLockManager()
        results = lock_manager.verify()

        if not results:
            recho("[yellow]ℹ️  No stacks locked. Run 'flowyml stack lock' first.")
            return

        all_ok = True
        for r in results:
            if r.status == "verified":
                recho(f"  [green]✓[/green] {r.stack_name}: {r.message}")
            elif r.status == "modified":
                recho(f"  [red]✗[/red] {r.stack_name}: {r.message}")
                all_ok = False
            elif r.status == "missing":
                recho(f"  [yellow]?[/yellow] {r.stack_name}: {r.message}")
                all_ok = False

        if all_ok:
            recho("\n[green]✓ All locked stacks verified.")
        else:
            recho("\n[red]✗ Lock verification failed. Run 'flowyml stack lock' to update.")

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error verifying stacks: {e}", err=True)


@stack_enterprise_cli.command("diff")
@click.argument("stack_a")
@click.argument("stack_b")
def stack_diff(stack_a: str, stack_b: str) -> None:
    """Compare two stack definitions side by side."""
    try:
        from flowyml.stacks.enterprise.resolver import StackResolver
        import yaml

        resolver = StackResolver()
        try:
            def_a = resolver.resolve(stack=stack_a)
        except Exception as e:
            recho(f"[red]✗ Stack '{stack_a}' not found: {e}", err=True)
            return
        try:
            def_b = resolver.resolve(stack=stack_b)
        except Exception as e:
            recho(f"[red]✗ Stack '{stack_b}' not found: {e}", err=True)
            return

        data_a = yaml.safe_dump(
            def_a.model_dump(mode="json", by_alias=True, exclude_none=True),
            sort_keys=True,
            default_flow_style=False,
        )
        data_b = yaml.safe_dump(
            def_b.model_dump(mode="json", by_alias=True, exclude_none=True),
            sort_keys=True,
            default_flow_style=False,
        )

        import difflib

        diff = difflib.unified_diff(
            data_a.splitlines(keepends=True),
            data_b.splitlines(keepends=True),
            fromfile=f"{stack_a} v{def_a.version}",
            tofile=f"{stack_b} v{def_b.version}",
        )
        diff_text = "".join(diff)

        if not diff_text:
            recho(f"[green]✓ Stacks '{stack_a}' and '{stack_b}' are identical.")
        else:
            from flowyml.cli.rich_utils import get_console, RICH_AVAILABLE

            console = get_console()
            if RICH_AVAILABLE and console:
                from rich.syntax import Syntax

                console.print(Syntax(diff_text, "diff", theme="monokai"))
            else:
                recho(diff_text)

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error comparing stacks: {e}", err=True)


# ── Policy Commands ────────────────────────────────────────────────────


@click.group("policy")
def policy_cli() -> None:
    """Policy validation commands."""
    pass


@policy_cli.command("check")
@click.option("--stack", "stack_name", help="Stack name to validate")
@click.option("--env", "env_name", help="Environment to validate")
@click.option("--project", help="Project name (for permission checks)")
def policy_check(stack_name: str | None, env_name: str | None, project: str | None) -> None:
    """Validate policies for a stack or environment.

    Checks all policy rules and reports any violations.

    Examples:
        flowyml policy check --stack aml_cpu_small

        flowyml policy check --env prod --project churn-modeling
    """
    if not stack_name and not env_name:
        recho("[red]✗ Specify either --stack or --env.", err=True)
        return

    try:
        from flowyml.stacks.enterprise.resolver import StackResolver
        from flowyml.stacks.enterprise.policy import PolicyEngine, PolicyContext

        resolver = StackResolver()
        try:
            definition = resolver.resolve(stack=stack_name, env=env_name)
        except Exception as e:
            recho(f"[red]✗ Could not resolve stack: {e}", err=True)
            return

        engine = PolicyEngine()
        context = PolicyContext(
            stack=definition,
            project_name=project,
            environment=env_name,
        )
        results = engine.validate(context)

        passed = [r for r in results if r.status == "passed"]
        warnings = [r for r in results if r.status == "warning"]
        failed = [r for r in results if r.status == "failed"]

        recho(f"\n[bold]Policy Check: {definition.name} v{definition.version}[/bold]\n")

        for r in passed:
            recho(f"  [green]✓[/green] {r.rule_name}: {r.message}")
        for r in warnings:
            recho(f"  [yellow]⚠[/yellow] {r.rule_name}: {r.message}")
            if r.suggestion:
                recho(f"    [dim]→ {r.suggestion}[/dim]")
        for r in failed:
            recho(f"  [red]✗[/red] {r.rule_name}: {r.message}")
            if r.suggestion:
                recho(f"    [dim]→ {r.suggestion}[/dim]")

        recho(f"\n  Passed: {len(passed)} | Warnings: {len(warnings)} | Failed: {len(failed)}")

        if failed:
            recho("\n[red]✗ Policy check FAILED.[/red]")
        else:
            recho("\n[green]✓ Policy check PASSED.[/green]")

    except ImportError:
        recho("[red]✗ Enterprise stack module not available.", err=True)
    except Exception as e:
        recho(f"[red]✗ Error checking policy: {e}", err=True)


# ── Runs / Audit Commands ──────────────────────────────────────────────


@click.group("runs")
def runs_cli() -> None:
    """Find, inspect, stop, and export recorded pipeline executions."""


def _locate_recorded_run(run_id, project):
    from flowyml.storage.run_stores import AmbiguousRunError, find_stored_run
    from flowyml.ui.backend.dependencies import iter_metadata_stores

    try:
        return find_stored_run(run_id, iter_metadata_stores(), project=project)
    except AmbiguousRunError as exc:
        raise click.ClickException(f"{exc} Use --project NAME.") from exc


@runs_cli.command("stop")
@click.argument("run_id")
@click.option("--project", help="Project owning the run")
def runs_stop(run_id: str, project: str | None) -> None:
    """Request cancellation of a local or remote pipeline by its FlowyML run ID."""
    from flowyml.ui.backend.cloud_sync import stop_recorded_run

    run, store = _locate_recorded_run(run_id, project)
    if not run:
        raise click.ClickException(f"Run '{run_id}' was not found")
    try:
        outcome = stop_recorded_run(run, store)
    except KeyError as exc:
        raise click.ClickException(f"Run '{run_id}' was not found") from exc
    except (ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{run_id}  {outcome['run_status']}")


@runs_cli.command("list")
@click.option("--limit", type=click.IntRange(min=1), default=20, show_default=True, help="Maximum runs to show")
@click.option("--project", help="Filter by project")
@click.option("--pipeline", help="Filter by pipeline name")
@click.option("--status", help="Filter by recorded execution status")
@click.option("--format", "fmt", type=click.Choice(["table", "json"]), default="table")
def runs_list(limit: int, project: str | None, pipeline: str | None, status: str | None, fmt: str) -> None:
    """List local and remote runs by start time using the recorded status."""
    import json
    from heapq import nlargest
    from flowyml.stacks.enterprise.audit import AuditStore
    from flowyml.storage.run_stores import prefer_run_store, run_project, run_start_timestamp
    from flowyml.ui.backend.dependencies import iter_metadata_stores

    history = {
        (record.project or None, record.run_id): {
            "run_id": record.run_id,
            "pipeline_name": record.pipeline,
            "project": record.project,
            "status": record.status,
            "start_time": record.started_at,
            "stack_name": record.stack_name,
            "environment": record.environment,
        }
        for record in AuditStore().list_records(limit=None)
    }
    owners = {}
    for owner, store in iter_metadata_stores():
        for row in store.iter_run_summaries():
            row["project"] = run_project(row, owner)
            key = row["project"], row["run_id"]
            rank = prefer_run_store(row["project"], owner)
            if key in owners and rank <= owners[key][0]:
                continue
            owners[key] = rank, store
            summary = history.setdefault(key, {"stack_name": None, "environment": None})
            summary.update({key: value for key, value in row.items() if value is not None or key not in summary})

    def matches(row):
        same_status = row["status"] == status or {row["status"], status} == {"completed", "succeeded"}
        return (
            (project is None or (row["project"] or "") == project)
            and (not pipeline or row["pipeline_name"] == pipeline)
            and (not status or same_status)
        )

    rows = nlargest(
        limit,
        (row for row in history.values() if matches(row)),
        key=lambda row: (run_start_timestamp(row["start_time"]), row["run_id"], row.get("project") or ""),
    )
    for row in rows:
        _, owner = owners.get((row["project"], row["run_id"]), (None, None))
        if owner and (not row["stack_name"] or not row["environment"]):
            run = owner.load_run(row["run_id"]) or {}
            row["stack_name"] = run.get("stack_name") or row["stack_name"]
            row["environment"] = run.get("environment") or row["environment"]
    if fmt == "json":
        click.echo(json.dumps(rows, indent=2, ensure_ascii=False))
    elif rows:
        columns = ["run_id", "pipeline_name", "status", "project", "stack_name", "environment", "start_time"]
        lines = [["Run ID", "Pipeline", "Status", "Project", "Stack", "Env", "Started"]]
        lines.extend([str(row.get(col) or "—") for col in columns] for row in rows)
        widths = [max(map(len, col)) for col in zip(*lines, strict=True)]
        for line in lines:
            click.echo("  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip())
    else:
        click.echo("No matching runs.")


def _compact_inspection(run, store):
    """Keep artifact profiles and attach only the latest worker sample from this run attempt."""
    artifacts = []
    for record in run.get("artifacts", []):
        if isinstance(record, dict):
            record = {key: value for key, value in record.items() if key != "data"}
            if isinstance(record.get("properties"), dict):
                record["properties"] = {
                    key: value for key, value in record["properties"].items() if key != "_full_data"
                }
        artifacts.append(record)
    result = {**run, "artifacts": artifacts}
    if not isinstance(run.get("steps"), dict):
        return result

    samples = getattr(store, "get_step_heartbeats", None)
    latest = samples(run["run_id"], run.get("start_time")) if callable(samples) else {}
    steps = {}
    for name, step in run["steps"].items():
        if isinstance(step, dict):
            step = {key: value for key, value in step.items() if key != "source_code"}
            if name in latest:
                timestamp, metrics = latest[name]
                if metrics:
                    step["telemetry"] = {**metrics, "sampled_at": timestamp, **(step.get("telemetry") or {})}
        steps[name] = step
    result["steps"] = steps
    return result


def _run_document(run_id, fmt, project, *, compact=False):
    import yaml
    from flowyml.stacks.enterprise.audit import AuditStore
    from flowyml.storage.run_stores import AmbiguousRunError
    from flowyml.utils.run_logs import public_run_record
    from flowyml.utils.serialization import dumps_metadata

    try:
        audit = AuditStore().get(run_id)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    run, store = _locate_recorded_run(run_id, project)
    if audit and project is not None and (audit.project or "") != project:
        audit = None
    if audit and run and (audit.project or None) != run.get("project"):
        raise click.ClickException(
            f"{AmbiguousRunError(run_id, (audit.project, run.get('project')))} Use --project NAME.",
        )
    if run:
        run = public_run_record(run)
    if not run and not audit:
        raise click.ClickException(f"Run '{run_id}' was not found")
    if run:
        run["artifacts"] = store.list_assets(run_id=run_id)
        run["metric_history"] = store.get_metrics(run_id, include_summary=False)
        if compact:
            run = _compact_inspection(run, store)
    if audit:
        # Keep the existing audit export fields for enterprise consumers.
        data = audit.model_dump(mode="json", exclude_none=True)
        if run:
            data["execution"] = run
    else:
        data = run
    if fmt == "json":
        return dumps_metadata(data, indent=2)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True).rstrip("\n")


@runs_cli.command("inspect")
@click.argument("run_id")
@click.option("--format", "fmt", type=click.Choice(["yaml", "json"]), default="yaml")
@click.option("--project", help="Project owning the run")
@click.option(
    "--compact",
    is_flag=True,
    help="Omit inline datasets and step source. Include available worker resource samples.",
)
def runs_inspect(run_id: str, fmt: str, project: str | None, compact: bool) -> None:
    """Show recorded steps, metrics, artifacts, and available audit details."""
    click.echo(_run_document(run_id, fmt, project, compact=compact))


@runs_cli.command("export")
@click.argument("run_id")
@click.option("--format", "fmt", type=click.Choice(["json", "yaml"]), default="json")
@click.option("--output", "-o", type=click.Path(dir_okay=False), help="Output file path")
@click.option("--project", help="Project owning the run")
def runs_export(run_id: str, fmt: str, output: str | None, project: str | None) -> None:
    """Write a recorded run and its audit information to a file or stdout."""
    document = _run_document(run_id, fmt, project)
    if output is None or output == "-":
        click.echo(document)
        return
    with click.open_file(output, mode="w", encoding="utf-8", atomic=True) as handle:
        click.echo(document, file=handle)
    click.echo(f"Exported run to {output}")


# ── Registration Helper ──────────────────────────────────────────────


def register_enterprise_commands(cli_group: click.Group) -> None:
    """Register all enterprise CLI commands into the main CLI group.

    Merges stack enterprise subcommands into the existing ``stack`` group
    so users can run ``flowyml stack list``, ``flowyml stack lock``, etc.
    Also registers ``policy`` and ``runs`` as top-level groups.

    Args:
        cli_group: The main ``flowyml`` CLI group to register into.
    """
    # Try to merge enterprise stack commands into the existing 'stack' group
    existing_stack_group = cli_group.commands.get("stack")
    if isinstance(existing_stack_group, click.Group):
        # Merge enterprise commands into the existing stack group
        for cmd_name, cmd in stack_enterprise_cli.commands.items():
            if cmd_name not in existing_stack_group.commands:
                existing_stack_group.add_command(cmd, cmd_name)
    else:
        # No existing stack group — register as a new one
        cli_group.add_command(stack_enterprise_cli, "stack")

    # Also register as 'stack-gov' alias for backward compatibility
    cli_group.add_command(stack_enterprise_cli, "stack-gov")

    # Register policy and runs as top-level groups
    cli_group.add_command(policy_cli, "policy")
    cli_group.add_command(runs_cli, "runs")
