"""Azure output archives and live stdout can be published at different times."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flowyml.ui.backend.cloud_providers import AzureProvider
from flowyml.utils.config import get_config

STDOUT = "user_logs/std_log.txt"


@pytest.fixture
def azure_run(tmp_path, monkeypatch):
    pytest.importorskip("azure.core")
    monkeypatch.chdir(tmp_path)
    provider = AzureProvider()
    provider.client = Mock()
    job = SimpleNamespace(status="Completed", log_files={STDOUT: "https://azure.invalid/job"})
    provider.client.jobs.get.return_value = job
    run = {"run_id": "local", "remote_job_id": "worker", "status": "completed", "cloud_logs_settling": True}
    return provider, run


def serve_logs(monkeypatch, blobs):
    import requests

    reads = []

    def get(url, timeout, headers=None):
        response = requests.Response()
        offset = int(headers["Range"].removeprefix("bytes=").removesuffix("-")) if headers else 0
        reads.append((url, offset))
        response.status_code = 206 if offset else 200
        response._content = blobs[url][offset:]
        return response

    monkeypatch.setattr(requests, "get", get)
    return reads


def test_terminal_output_download_before_final_stdout(azure_run, monkeypatch):
    provider, run = azure_run
    url = provider.client.jobs.get.return_value.log_files[STDOUT]
    original = b"training\n" * 2500
    blobs = {url: original}
    reads = serve_logs(monkeypatch, blobs)

    def download(*, name, download_path, all):
        stdout = download_path / "artifacts" / STDOUT
        stdout.parent.mkdir(parents=True)
        stdout.write_bytes(original)

    provider.client.jobs.download.side_effect = download
    provider.discover_artifacts(run, run["run_id"])
    assert provider.get_step_logs(run, None, "worker") == original.decode()
    blobs[url] += "model saved ✓\n".encode()
    expected = blobs[url].decode()
    assert provider.get_step_logs(run, None, "worker") == expected
    assert all(offset > 0 for _, offset in reads)
    provider.client.jobs.download.assert_called_once()

    provider.client.jobs.get.side_effect = OSError("offline")
    assert provider.get_step_logs(run, None, "worker") == expected
    provider.client.jobs.get.reset_mock()
    run["cloud_logs_settling"] = False
    assert provider.get_step_logs(run, None, "worker") == expected
    provider.client.jobs.get.assert_not_called()


def test_empty_job_link_does_not_mask_run_history_stdout(azure_run, monkeypatch):
    provider, run = azure_run
    job_url = provider.client.jobs.get.return_value.log_files[STDOUT]
    history_url = "https://azure.invalid/history"
    history = provider.client.jobs._runs_operations.get_run_details
    history.return_value.log_files = {STDOUT: history_url}
    blobs = {job_url: b"", history_url: b"finished\n"}
    serve_logs(monkeypatch, blobs)
    assert provider.get_step_logs(run, None, "worker") == "finished\n"
    history.assert_called_once_with("worker")
    # A stale empty job URL followed by a Run History outage must leave the saved bytes readable.
    history.side_effect = OSError("offline")
    assert provider.get_step_logs(run, None, "worker") == "finished\n"


def test_settling_reconciles_nonempty_job_and_history_snapshots(azure_run, monkeypatch):
    provider, run = azure_run
    job_url = provider.client.jobs.get.return_value.log_files[STDOUT]
    history_url = "https://azure.invalid/history"
    history = provider.client.jobs._runs_operations.get_run_details
    history.return_value.log_files = {STDOUT: history_url}
    blobs = {job_url: b"started\n", history_url: b"started\ncompleted\n"}
    serve_logs(monkeypatch, blobs)
    assert provider.get_step_logs(run, None, "worker") == "started\ncompleted\n"
    blobs[history_url], blobs[job_url] = blobs[job_url], b"started\ncompleted\nexited\n"
    assert provider.get_step_logs(run, None, "worker") == "started\ncompleted\nexited\n"


def test_active_stdout_with_a_newer_downloaded_worker_file(azure_run, monkeypatch):
    provider, run = azure_run
    run.update(status="running", cloud_logs_settling=False)
    job = provider.client.jobs.get.return_value
    job.status = "Running"
    url = job.log_files[STDOUT]
    blobs = {url: b"epoch 1\n"}
    reads = serve_logs(monkeypatch, blobs)
    assert provider.get_step_logs(run, None, "worker") == "epoch 1\n"
    archived = get_config().runs_dir / run["run_id"] / "azureml/worker/artifacts" / STDOUT
    archived.parent.mkdir(parents=True)
    archived.write_bytes(b"epoch 1\nepoch 2\n")
    assert provider.get_step_logs(run, None, "worker") == "epoch 1\nepoch 2\n"
    blobs[url] += b"epoch 2\ntraining ended\n"
    assert provider.get_step_logs(run, None, "worker") == "epoch 1\nepoch 2\ntraining ended\n"
    assert len(reads) == 3
