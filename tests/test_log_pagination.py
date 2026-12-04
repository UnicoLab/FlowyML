"""Resumable HTTP log pages preserve a consistent snapshot while draining a backlog."""

import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.ui.backend import run_logs
from flowyml.ui.backend.routers import runs
from flowyml.utils.config import get_config
from flowyml.utils.run_logs import step_log_path


@pytest.fixture
def channel(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    record = {"run_id": "unicode", "status": "completed", "steps": {"train": {}}}
    monkeypatch.setattr(runs, "_find_run", lambda *args: (record, None))
    path = step_log_path(get_config().runs_dir, "unicode", "train")
    path.parent.mkdir(parents=True)
    path.write_text("α🌍\nabc\nend")
    app = FastAPI()
    app.include_router(runs.router, prefix="/runs")
    with TestClient(app) as client:
        yield client, path


def test_tail_pages_advance_on_unicode_and_reset_on_rotation(channel):
    client, path = channel
    route = "/runs/unicode/logs/tail"
    params = {"step": "train", "page_size": 3}
    first = client.get(route, params=params).json()
    assert first["logs"] == "α🌍\n" and first["has_more"] and not first["finished"]
    assert first["offset"] == 3 and not first["reset"]
    assert first["cursor"] == hashlib.blake2s("α🌍\n".encode(), digest_size=12).hexdigest()
    updated = client.get(route, params={**params, "offset": first["offset"], "cursor": first["cursor"]}).json()
    assert updated["logs"] == "abc" and updated["has_more"]
    path.write_text("🙂xyz")
    rotated = client.get(route, params={**params, "offset": updated["offset"], "cursor": updated["cursor"]}).json()
    assert rotated["logs"] == "🙂xy" and rotated["reset"]
    rest = client.get(route, params={**params, "offset": rotated["offset"], "cursor": rotated["cursor"]}).json()
    assert rest["logs"] == "z" and not rest["reset"] and not rest["has_more"] and rest["finished"]
    for size in (0, -1, 1048577):
        assert client.get(route, params={**params, "page_size": size}).status_code == 422
    assert client.get("/runs/unicode/steps/train/logs").json()["logs"] == "🙂xyz"


def test_sse_drains_one_snapshot_and_resumes_mid_backlog(channel, monkeypatch):
    client, path = channel
    text = "worker 🌍\n" * 28000
    path.write_text(text)
    reads = []
    real_read = run_logs.read_log_snapshot

    def counted(*args):
        reads.append(1)
        return real_read(*args)

    monkeypatch.setattr(run_logs, "read_log_snapshot", counted)
    route = "/runs/unicode/logs/stream?step=train"

    def events(response):
        assert response.status_code == 200
        return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]

    result = events(client.get(route))
    assert len(result) > 1 and len(reads) == 1
    assert "".join(page["logs"] for page in result) == text
    assert all(len(page["logs"]) <= 65536 for page in result)
    assert all(page["has_more"] and not page["finished"] for page in result[:-1])
    assert not result[-1]["has_more"] and result[-1]["finished"]
    first = result[0]
    resumed = events(client.get(route, headers={"Last-Event-ID": f"{first['offset']}.{first['cursor']}"}))
    assert len(reads) == 2 and resumed == result[1:]


def test_permanent_failure_delivers_cached_pages_without_claiming_completion(channel, monkeypatch):
    client, _ = channel
    calls = []

    def unavailable(*_):
        calls.append(1)
        return run_logs.LogSnapshot("saved", "cloud_logging", "access denied", False, False)

    monkeypatch.setattr(run_logs, "read_log_snapshot", unavailable)
    response = client.get("/runs/unicode/logs/stream", params={"step": "train", "page_size": 3})
    pages = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert len(calls) == 1 and [page["logs"] for page in pages] == ["sav", "ed"]
    assert [page["has_more"] for page in pages] == [True, False]
    assert all(page["error"] == "access denied" and not page["retryable"] and not page["finished"] for page in pages)


def test_status_outage_is_visible_with_readable_worker_output(channel, monkeypatch):
    client, _ = channel
    monkeypatch.setattr(
        runs,
        "_log_run",
        lambda *_, **kw: {
            "run_id": "unicode",
            "status": "running",
            "steps": {"train": {}},
            "cloud_sync_error": "status service offline",
            "cloud_sync_retryable": True,
        },
    )
    page = client.get("/runs/unicode/logs/tail", params={"step": "train"}).json()
    assert page["logs"].startswith("α🌍")
    assert page["error"] == "status service offline" and page["retryable"] and not page["finished"]
