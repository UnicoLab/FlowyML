"""CLI previews use the dashboard's guarded entrypoint discovery and plan validation."""

import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from flowyml.cli.main import cli
from flowyml.cli.run import run_pipeline
from flowyml.core.step import get_registered_steps


@pytest.fixture
def project(tmp_path, monkeypatch):
    from flowyml.utils.config import reset_config

    monkeypatch.chdir(tmp_path)
    reset_config()
    existing = set(sys.modules)
    yield tmp_path
    for name in set(sys.modules) - existing:
        module = sys.modules[name]
        source = getattr(module, "__file__", None)
        if isinstance(source, str) and Path(source).is_relative_to(tmp_path):
            sys.modules.pop(name, None)
    reset_config()


def test_cli_dry_run_blocks_module_execution_then_allows_a_corrected_submission(project):
    source = project / "guarded_run.py"
    definition = (
        "from pathlib import Path\nfrom flowyml import Pipeline, step\n"
        "@step(cache=False)\n"
        "def train():\n    Path('worked').touch()\n"
        "pipeline = Pipeline.from_steps(train, name='training', enable_experiment_tracking=False)\n"
    )
    source.write_text(definition + "pipeline.run(auto_start_ui=False)\n")
    for _ in range(2):
        preview = CliRunner().invoke(cli, ["run", source.stem, "--dry-run"])
        assert preview.exit_code != 0 and "started a run during validation" in preview.output
        assert not (project / "worked").exists()
        assert source.stem not in sys.modules and get_registered_steps() == []

    source.write_text(definition)
    preview = CliRunner().invoke(cli, ["run", source.stem, "--dry-run"])
    assert preview.exit_code == 0, preview.output
    assert not (project / "worked").exists()
    assert run_pipeline(source.stem, auto_start_ui=False)["status"] == "completed"
    assert (project / "worked").exists()


@pytest.mark.parametrize(
    ("statement", "reason"),
    [
        ("work()", "attempted to execute step"),
        ("Pipeline.from_steps(work, name='accident').run()", "started a run during validation"),
    ],
)
def test_cli_dry_run_guards_local_factory_execution(project, statement, reason):
    source = project / "factory_guard.py"
    source.write_text(
        "from pathlib import Path\nfrom flowyml import Pipeline, step\n"
        "def create_pipeline():\n"
        "    @step(cache=False)\n"
        "    def work():\n        Path('worked').touch()\n"
        f"    {statement}\n    return Pipeline.from_steps(work, name='test')\n",
    )
    for _ in range(2):
        with pytest.raises(ValueError, match=reason):
            run_pipeline(source.stem, dry_run=True, auto_start_ui=True)
        assert not (project / "worked").exists()
        assert get_registered_steps() == []


def test_failed_project_import_preserves_its_successful_dependency_and_can_retry(project, monkeypatch):
    # Console scripts start with the virtualenv's bin directory on sys.path.
    before = [entry for entry in sys.path if entry and Path(entry).resolve() != project]
    monkeypatch.setattr(sys, "path", list(before))
    package = project / "pipelines"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helper.py").write_text("from flowyml import step\n@step\ndef helper():\n    return 3\n")
    source = package / "recover.py"
    source.write_text(
        "from pathlib import Path\nfrom flowyml import Pipeline, step\nfrom .helper import helper\n"
        "@step(cache=False)\ndef train():\n    Path('worked').touch()\n"
        "if not Path('ready').exists():\n    raise ImportError('setup unavailable')\n"
        "pipeline = Pipeline.from_steps(helper, train, name='example', enable_experiment_tracking=False)\n",
    )
    with pytest.raises(ImportError, match="setup unavailable"):
        run_pipeline(source.stem, dry_run=True)
    assert {s.name for s in get_registered_steps()} == {"helper"}
    assert "pipelines.recover" not in sys.modules
    assert sys.path == before
    (project / "ready").touch()
    assert run_pipeline(source.stem, dry_run=True)["status"] == "dry_run"
    assert not (project / "worked").exists()
    assert run_pipeline(source.stem, auto_start_ui=False)["status"] == "completed"
    assert sys.path == before


def test_repeated_factory_previews_can_be_followed_by_a_normal_run(project):
    source = project / "factory.py"
    source.write_text(
        "from flowyml import Pipeline, step\nfrom pathlib import Path\n"
        "def create_pipeline():\n"
        "    @step(cache=False)\n"
        "    def work():\n        Path('worked').touch()\n"
        "    return Pipeline.from_steps(work, name='factory', enable_experiment_tracking=False)\n",
    )
    for _ in range(2):
        result = run_pipeline(source.stem, dry_run=True, auto_start_ui=True)
        assert result["status"] == "dry_run" and result["remote_job_id"] is None
        assert not (project / "worked").exists() and get_registered_steps() == []
    assert run_pipeline(source.stem, auto_start_ui=False)["status"] == "completed"
    assert (project / "worked").exists()


def test_dynamic_export_validates_its_auto_discovered_steps(project):
    source = project / "dynamic_export.py"
    source.write_text(
        "from flowyml import Pipeline, step\n"
        "def __getattr__(name):\n"
        "    if name != 'pipeline': raise AttributeError(name)\n"
        "    @step(inputs=['missing'])\n"
        "    def dangling(value): return value\n"
        "    return Pipeline('dynamic', auto_discover=True)\n",
    )
    for _ in range(2):
        with pytest.raises(ValueError, match="undefined asset 'missing'"):
            run_pipeline(source.stem, dry_run=True)
    assert get_registered_steps() == []
