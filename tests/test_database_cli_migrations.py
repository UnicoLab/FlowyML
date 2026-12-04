"""Database commands find the shipped schema from an ordinary project."""

import sqlite3

from click.testing import CliRunner

from flowyml.cli.main import cli
from flowyml.utils import config


def test_migrate_uses_project_metadata_and_generates_standalone_sql(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "_global_config", None)
    monkeypatch.delenv("FLOWYML_DATABASE_URL", raising=False)
    database = tmp_path / "with spaces" / "100% complete.db"
    monkeypatch.setenv("FLOWYML_METADATA_DB", str(database))
    runner = CliRunner()
    history = runner.invoke(cli, ["db", "history"])
    assert history.exit_code == 0 and "001_initial" in history.stdout
    preview = runner.invoke(cli, ["db", "migrate", "--revision", "001_initial", "--sql"])
    assert preview.exit_code == 0, preview.output
    with sqlite3.connect(":memory:") as connection:
        connection.executescript(preview.stdout)
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == ("001_initial",)
    assert not database.exists()
    upgrade = runner.invoke(cli, ["db", "migrate"])
    assert upgrade.exit_code == 0, upgrade.output
    assert database.exists() and not (tmp_path / "flowyml.db").exists()
    current = runner.invoke(cli, ["db", "current"])
    assert current.exit_code == 0 and "(head)" in current.stdout
    rollback = runner.invoke(cli, ["db", "downgrade", "-1"])
    assert rollback.exit_code == 0, rollback.output
    assert "(head)" not in runner.invoke(cli, ["db", "current"]).stdout


def test_unavailable_database_has_failing_exit_status(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_DATABASE_URL", f"sqlite:///{tmp_path}/absent/metadata.db")
    current = CliRunner().invoke(cli, ["db", "current"])
    assert current.exit_code != 0 and "Failed to read the current revision" in current.output


def test_offline_heartbeat_upgrade_adopts_existing_sdk_samples(tmp_path, monkeypatch):
    from flowyml.storage.sql import SQLMetadataStore

    database = tmp_path / "earlier.db"
    monkeypatch.setenv("FLOWYML_DATABASE_URL", f"sqlite:///{database}")
    runner = CliRunner()
    prior = runner.invoke(cli, ["db", "migrate", "--revision", "003_sdk_run_tables"])
    assert prior.exit_code == 0, prior.output
    store = SQLMetadataStore(str(database))
    store.save_run("r", {"start_time": "then", "status": "running"})
    assert store.record_step_heartbeat("r", "train", {"memory_mb": 10}) == "continue"
    preview = runner.invoke(cli, ["db", "migrate", "--revision", "003_sdk_run_tables:head", "--sql"])
    assert preview.exit_code == 0, preview.output
    with sqlite3.connect(database) as connection:
        connection.executescript(preview.stdout)
    assert store.get_step_heartbeats("r", "then")["train"][1] == {"memory_mb": 10}
    store.engine.dispose()
