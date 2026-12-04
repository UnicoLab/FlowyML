"""Bounded heartbeat state in the durable worker store."""

import pytest
from sqlalchemy import func, select

from flowyml.storage.sql import SQLMetadataStore


@pytest.fixture
def store(tmp_path):
    backend = SQLMetadataStore(db_path=str(tmp_path / "heartbeats.db"))
    yield backend
    backend.engine.dispose()


def row_count(store):
    with store.engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(store.step_heartbeats))


def test_repeated_samples_replace_the_previous_values(store):
    store.save_run("r1", {"status": "running", "start_time": "first"})
    for loss in range(25):
        assert store.record_step_heartbeat("r1", "train", {"loss": loss}, "first") == "continue"
    store.record_step_heartbeat("r1", "eval", {"accuracy": 0.9}, "first")
    assert row_count(store) == 2
    latest = store.get_step_heartbeats("r1", "first")
    assert latest["train"][1] == {"loss": 24}
    assert latest["eval"][1] == {"accuracy": 0.9}


def test_unknown_runs_do_not_allocate_heartbeat_state(store):
    for index in range(25):
        assert store.record_step_heartbeat(str(index), "train", {}) is None
    assert row_count(store) == 0


def test_replacing_an_attempt_releases_only_its_samples(store):
    for run_id in ("changed", "independent"):
        store.save_run(run_id, {"status": "running", "start_time": "first"})
        store.record_step_heartbeat(run_id, "train", {"loss": 3}, "first")
    store.save_run("changed", {"status": "failed", "start_time": "first"})
    store.save_run("changed", {"status": "running", "start_time": "second"})
    assert store.record_step_heartbeat("changed", "train", {}, "first") == "stop"
    assert not store.get_step_heartbeats("changed", "second")
    assert store.get_step_heartbeats("independent", "first")["train"][1] == {"loss": 3}
    assert row_count(store) == 1
