"""Run summaries and worker-recorded metric observations share the public metric API."""

import os
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url

from flowyml.storage.sql import SQLMetadataStore


@pytest.fixture
def db_url(tmp_path):
    # A private schema also allows running the same regressions on PostgreSQL locally.
    pg_url = os.getenv("FLOWYML_TEST_METRICS_POSTGRES_URL")
    if not pg_url:
        yield f"sqlite:///{tmp_path / 'metrics.db'}"
        return
    schema = f"metrics_test_{uuid4().hex}"
    engine = create_engine(pg_url)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    try:
        yield (
            make_url(pg_url)
            .update_query_dict({"options": f"-csearch_path={schema}"})
            .render_as_string(
                hide_password=False,
            )
        )
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        engine.dispose()


def values(store, **kwargs):
    return [(row["name"], row["step"], row["value"]) for row in store.get_metrics("run", **kwargs)]


def test_summary_retries_preserve_epoch_zero_and_training_history(db_url):
    store = SQLMetadataStore(db_url=db_url)
    store.save_run("run", {"status": "running"})
    store.save_metric("run", "loss", 4, step=0)
    store.save_metric("run", "loss", 3, step=1)
    store.save_run("run", {"status": "completed", "metrics": {"loss": 1, "accuracy": 0.9}})
    store.save_metric("run", "loss", 1, step=0)
    snapshot = store.load_run("run")
    before = store.get_metrics("run")
    with store.engine.connect() as conn:
        ids = conn.execute(select(store.metrics.c.id).order_by(store.metrics.c.id)).scalars().all()
    store.save_run("run", snapshot)
    assert store.get_metrics("run") == before
    with store.engine.connect() as conn:
        assert conn.execute(select(store.metrics.c.id).order_by(store.metrics.c.id)).scalars().all() == ids
    assert [row["value"] for row in store.get_metrics("run", "loss")] == [1, 4, 1, 3]
    events = [("loss", 0, 4), ("loss", 0, 1), ("loss", 1, 3)]
    assert values(store, include_summary=False) == events
    store.save_run("run", {"status": "completed"})
    assert store.get_metrics("run") == before
    store.save_run("run", {"status": "completed", "metrics": {"loss": 0.5}})
    assert values(store) == [("loss", 0, 0.5), *events]
    store.save_run("run", {"status": "completed", "metrics": {}})
    assert values(store) == events
    store.engine.dispose()


def test_upgrade_marks_only_recognizable_legacy_summary_batches(db_url):
    store = SQLMetadataStore(db_url=db_url)
    store.save_run("run", {"metrics": {"loss": 2, "score": 8}})
    store.save_run("ambiguous", {"metrics": {"loss": 1, "score": 7}})
    with store.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE metrics")
        conn.exec_driver_sql(
            "CREATE TABLE metrics (id INTEGER PRIMARY KEY, run_id VARCHAR, name VARCHAR, "
            "value FLOAT, step INTEGER, timestamp VARCHAR)",
        )
        conn.execute(
            text("INSERT INTO metrics (id, run_id, name, value, step) VALUES (:id, :run, :name, :value, :step)"),
            [
                {"id": i, "run": run, "name": name, "value": val, "step": step}
                for i, (run, name, val, step) in enumerate(
                    [
                        ("run", "loss", 2, 0),
                        ("run", "score", 8, 0),
                        ("run", "loss", 2, 0),
                        ("run", "loss", 1, 1),
                        ("ambiguous", "loss", 0.9, 1),
                        ("ambiguous", "loss", 1, 0),
                    ],
                    start=1,
                )
            ],
        )
    store.engine.dispose()
    ready = Barrier(2)

    def open_store():
        ready.wait(timeout=5)
        return SQLMetadataStore(db_url=db_url)

    with ThreadPoolExecutor(2) as pool:
        stores = [pool.submit(open_store) for _ in range(2)]
        migrated, second = [future.result(timeout=30) for future in stores]
    second.engine.dispose()
    assert "is_summary" in {col["name"] for col in inspect(migrated.engine).get_columns("metrics")}
    assert values(migrated, include_summary=False) == [("loss", 0, 2), ("loss", 1, 1)]
    assert len(migrated.get_metrics("ambiguous", include_summary=False)) == 2
    migrated.save_run("run", {"metrics": {"loss": 0.5}})
    assert values(migrated) == [("loss", 0, 0.5), ("loss", 0, 2), ("loss", 1, 1)]
    migrated.save_run("ambiguous", {"metrics": {}})
    assert len(migrated.get_metrics("ambiguous")) == 2
    migrated.engine.dispose()


@pytest.mark.parametrize("memory", [False, True])
def test_concurrent_summary_and_worker_transactions(db_url, memory):
    store = SQLMetadataStore(db_url="sqlite://" if memory else db_url)
    store.save_run("run", {"metrics": {"loss": 100}})
    ready = Barrier(2)

    def observe():
        ready.wait(timeout=5)
        for epoch in range(60):
            store.save_metric("run", "loss", 100 - epoch, step=epoch)

    def synchronize():
        ready.wait(timeout=5)
        for value in range(60):
            store.save_run("run", {"metrics": {"loss": value}})

    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(perform) for perform in (observe, synchronize)]
        for task in tasks:
            task.result(timeout=30)
    assert values(store, include_summary=False) == [("loss", step, 100 - step) for step in range(60)]
    assert values(store)[0] == ("loss", 0, 59)
    store.engine.dispose()


def test_alembic_sql_only_upgrade_and_downgrade(db_url, monkeypatch):
    from alembic import command
    from alembic.config import Config

    monkeypatch.setenv("FLOWYML_DATABASE_URL", db_url)
    target = StringIO()
    migration = Config(output_buffer=target)
    migration.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "flowyml" / "migrations"))
    command.upgrade(migration, "001_initial")
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO runs (run_id, pipeline_name, status, metadata) VALUES ('run','train','completed',:data)"),
            {"data": '{"metrics":{"score":1}}'},
        )
        conn.exec_driver_sql(
            "INSERT INTO metrics (run_id,name,value,step) VALUES ('run','score',1,0),('run','score',1,0)",
        )
    command.upgrade(migration, "001_initial:head", sql=True)
    assert "is_summary" not in {col["name"] for col in inspect(engine).get_columns("metrics")}
    with engine.begin() as conn:
        for statement in target.getvalue().split(";"):
            if statement.strip():
                conn.exec_driver_sql(statement)
    store = SQLMetadataStore(db_url=db_url)
    assert values(store, include_summary=False) == [("score", 0, 1)]
    for event_id in ("a", "b"):
        store.save_trace_event({"event_id": event_id, "trace_id": "shared", "name": "fit"})
    store.engine.dispose()
    command.downgrade(migration, "001_initial")
    assert "is_summary" not in {col["name"] for col in inspect(engine).get_columns("metrics")}
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO traces (trace_id, name) VALUES ('old-writer', 'legacy')")
    command.upgrade(migration, "head")
    assert "is_summary" in {col["name"] for col in inspect(engine).get_columns("metrics")}
    reopened = SQLMetadataStore(db_url=db_url)
    assert {event["event_id"] for event in reopened.get_trace("shared")} == {"a", "b"}
    assert reopened.get_trace("old-writer")[0]["name"] == "legacy"
    reopened.engine.dispose()
    engine.dispose()


@pytest.mark.parametrize("source", ["fresh", "001", "unstamped SDK"])
def test_cli_migrate_then_sdk_run_artifact_metrics_and_trace(db_url, monkeypatch, tmp_path, source):
    from click.testing import CliRunner
    from flowyml.cli.main import cli

    monkeypatch.setenv("FLOWYML_DATABASE_URL", db_url)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    engine = create_engine(db_url)
    if source == "001":
        initial = runner.invoke(cli, ["db", "migrate", "--revision", "001_initial"])
        assert initial.exit_code == 0, initial.output
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO runs (run_id,pipeline_name,status,started_at,ended_at,parameters,metadata) "
                    "VALUES ('old','train','completed',:start,:end,:params,:metadata)",
                ),
                {
                    "start": "2021-01-02T03:04:05Z",
                    "end": "2021-01-02T03:04:12Z",
                    "params": '{"rate": 2}',
                    "metadata": '{"author":"old writer"}',
                },
            )
            conn.execute(
                text(
                    "INSERT INTO artifacts (artifact_id,run_id,name,artifact_type,uri,metadata) "
                    "VALUES ('file','old','model','Model','gs://bucket/model',:meta)",
                ),
                {"meta": '{"framework":"sklearn"}'},
            )
            conn.exec_driver_sql(
                "CREATE TABLE app_reference (run_id VARCHAR REFERENCES runs(run_id) ON DELETE CASCADE)",
            )
            conn.exec_driver_sql("INSERT INTO app_reference VALUES ('old')")
            conn.execute(
                text(
                    "INSERT INTO traces (trace_id,run_id,name,trace_type,parent_trace_id,started_at,ended_at,inputs,error) "
                    "VALUES ('trace','old','fit','step','root','2021-01-02T03:04:05Z','2021-01-02T03:04:12Z','input','old error')",
                ),
            )
    elif source == "unstamped SDK":
        initial = SQLMetadataStore(db_url=db_url)
        initial.save_run("old", {"pipeline_name": "train", "status": "completed", "metrics": {"score": 8}})
        initial.save_metric("old", "score", 4, 3)
        initial.save_artifact("file", {"artifact_id": "file", "name": "model", "run_id": "old", "type": "Model"})
        initial.save_trace_event({"event_id": "trace", "trace_id": "trace", "name": "fit"})
        initial.engine.dispose()
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    if engine.dialect.name == "sqlite":
        event.listen(Engine, "connect", enable_foreign_keys)
    try:
        result = runner.invoke(cli, ["db", "migrate"])
    finally:
        if engine.dialect.name == "sqlite":
            event.remove(Engine, "connect", enable_foreign_keys)
    assert result.exit_code == 0, result.output
    assert "step_results" in inspect(engine).get_table_names()
    store = SQLMetadataStore(db_url=db_url)
    if source != "fresh":
        assert store.load_run("old")["pipeline_name"] == "train"
        assert store.load_artifact("file")["name"] == "model"
        assert store.get_trace("trace")[0]["event_id"] == "trace"
    if source == "001":
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT run_id FROM app_reference").scalar_one() == "old"
        record = store.load_run("old")
        assert record["start_time"] == "2021-01-02T03:04:05Z" and record["duration"] == 7
        assert record["parameters"] == {"rate": 2} and record["author"] == "old writer"
        assert store.load_artifact("file")["path"] == "gs://bucket/model"
        assert store.list_assets(type="Model")[0]["framework"] == "sklearn"
        event = store.get_trace("trace")[0]
        assert event["duration"] == 7 and event["parent_id"] == "root" and event["metadata"]["run_id"] == "old"
        assert event["inputs"] == "input" and event["error"] == "old error"
    if source == "unstamped SDK":
        assert [row["value"] for row in store.get_metrics("old")] == [8, 4]
    store.save_run("new", {"metrics": {"score": 1}})
    store.save_metric("new", "score", 2, 1)
    store.save_artifact("new-model", {"run_id": "new", "name": "published", "type": "Model"})
    assert store.list_assets(run_id="new")[0]["name"] == "published"
    assert store.load_run("new")["metrics"] == {"score": 1}
    assert [row["value"] for row in store.get_metrics("new")] == [1, 2]
    assert all(row["timestamp"] != "None" for row in store.get_metrics("new"))
    for i in range(2):
        store.save_trace_event({"event_id": f"new-{i}", "trace_id": "group", "start_time": float(i)})
    assert [row["event_id"] for row in store.get_trace("group")] == ["new-0", "new-1"]
    store.engine.dispose()
    engine.dispose()
