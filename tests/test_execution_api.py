"""Tests for pipeline execution API."""

import pytest
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

pytest.importorskip("fastapi", reason="fastapi not installed")

from fastapi.testclient import TestClient
from flowyml.ui.backend.auth import TokenManager
from pathlib import Path

# pytestmark = pytest.mark.skip(reason="Pre-existing TestClient infrastructure issue - to be fixed separately")


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Create test client with isolated environment."""
    from flowyml.utils.config import update_config, reset_config, get_config

    monkeypatch.chdir(tmp_path)
    test_home = tmp_path / ".flowyml"
    update_config(
        flowyml_home=test_home,
        metadata_db=test_home / "metadata.db",
        enable_ui=False,
    )
    get_config().create_directories()

    from flowyml.ui.backend.main import app

    with TestClient(app) as client:
        yield client

    reset_config()


@pytest.fixture
def pipeline_module(client, monkeypatch):
    from flowyml import Pipeline, step
    from flowyml.stacks.local import LocalStack

    module = ModuleType("flowyml_dashboard_test_pipeline")
    module.executions = []

    @step(outputs=["value"])
    def produce():
        module.executions.append("produce")
        return 2

    @step(inputs=["value"], outputs=["total"])
    def consume(value):
        module.executions.append("consume")
        return value + 1

    original = LocalStack(name="existing")
    module.test_pipeline = Pipeline.from_steps(
        consume,
        produce,
        name="example",
        stack=original,
        enable_cache=False,
        enable_checkpointing=True,
        enable_experiment_tracking=True,
        auto_track=False,
    )
    module.create_pipeline = lambda: module.test_pipeline
    module.invalid = Pipeline.from_steps(consume, name="missing_input", stack=original)
    module.step_entrypoint = produce
    module.execute_during_factory = lambda: module.test_pipeline.run()
    module.step_during_factory = lambda: produce()
    module.unvalidated = SimpleNamespace(run=lambda: None, dry_run=lambda: None)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


@pytest.fixture
def temp_tokens_file(tmp_path):
    """Create temporary tokens file."""
    return str(tmp_path / "test_tokens.json")


@pytest.fixture
def admin_token(temp_tokens_file):
    """Create admin token for testing."""
    from flowyml.ui.backend.auth import token_manager

    token_manager.tokens_file = Path(temp_tokens_file)
    token_manager._load_tokens()

    return token_manager.create_token(
        name="Test Admin",
        permissions=["read", "write", "execute", "admin"],
    )


@pytest.fixture
def execute_token(temp_tokens_file):
    """Create execute token for testing."""
    from flowyml.ui.backend.auth import token_manager

    token_manager.tokens_file = Path(temp_tokens_file)
    token_manager._load_tokens()

    return token_manager.create_token(
        name="Test Execute",
        permissions=["read", "execute"],
    )


@pytest.fixture
def project_token(temp_tokens_file):
    """Create project-scoped token."""
    from flowyml.ui.backend.auth import token_manager

    token_manager.tokens_file = Path(temp_tokens_file)
    token_manager._load_tokens()

    return token_manager.create_token(
        name="Project Token",
        project="test_project",
        permissions=["read", "execute"],
    )


class TestTokenInitialization:
    """Test token initialization endpoint."""

    def test_create_initial_token(self, client, temp_tokens_file, monkeypatch):
        """Test creating the first admin token."""
        # Mock the token manager to use temp file
        from flowyml.ui.backend.auth import token_manager

        monkeypatch.setattr(token_manager, "tokens_file", Path(temp_tokens_file))
        monkeypatch.setattr(token_manager, "tokens", {})

        response = client.post("/api/execution/tokens/init")

        assert response.status_code == 200
        data = response.json()
        assert "token" in data
        assert data["token"].startswith("uf_")
        assert "message" in data

    def test_cannot_create_second_initial_token(self, client, admin_token):
        """Test that initial token can only be created once."""
        response = client.post("/api/execution/tokens/init")

        assert response.status_code == 403
        assert "already exist" in response.json()["detail"]


class TestTokenManagement:
    """Test token management endpoints."""

    def test_create_token_with_admin(self, client, admin_token):
        """Test creating a new token with admin permissions."""
        response = client.post(
            "/api/execution/tokens",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={
                "name": "New Token",
                "project": "my_project",
                "permissions": ["read", "write"],
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "token" in data
        assert data["name"] == "New Token"
        assert data["project"] == "my_project"

    def test_create_token_without_auth(self, client):
        """Test that creating token without auth fails."""
        response = client.post(
            "/api/execution/tokens",
            json={"name": "Test Token"},
        )

        assert response.status_code == 401

    def test_list_tokens_with_admin(self, client, admin_token):
        """Test listing tokens with admin permission."""
        response = client.get(
            "/api/execution/tokens",
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert "tokens" in data
        assert isinstance(data["tokens"], list)

    def test_list_tokens_without_admin(self, client, execute_token):
        """Test that listing tokens works without admin (changed for UI support)."""
        response = client.get(
            "/api/execution/tokens",
            headers={"Authorization": f"Bearer {execute_token}"},
        )

        # Changed: Now allows listing tokens without admin for UI to check if tokens exist
        assert response.status_code == 200
        data = response.json()
        assert "tokens" in data
        assert isinstance(data["tokens"], list)


class TestPipelineExecution:
    """Test pipeline execution endpoint."""

    def test_execute_pipeline_dry_run(self, client, execute_token, pipeline_module, monkeypatch):
        from flowyml.stacks.azure import AzureMLStack
        from flowyml.stacks.registry import get_registry

        cloud = AzureMLStack(name="azure-preview")
        get_registry().register_stack(cloud)
        submit = Mock(side_effect=AssertionError("dry run submitted a job"))
        monkeypatch.setattr(cloud.orchestrator, "run_pipeline", submit)
        endpoint = "/api/execution/execute"
        request = {"pipeline_module": pipeline_module.__name__, "pipeline_name": "create_pipeline"}
        auth = {"Authorization": f"Bearer {execute_token}"}
        with monkeypatch.context() as guards:
            tracker, checkpoint, ui = Mock(), Mock(), Mock()
            guards.setattr("flowyml.plugins.integration.get_integration", tracker)
            guards.setattr("flowyml.core.checkpoint.PipelineCheckpoint", checkpoint)
            guards.setattr("flowyml.core.pipeline.Pipeline._ensure_ui_server", ui)
            response = client.post(
                endpoint,
                headers=auth,
                json={
                    **request,
                    "stack": cloud.name,
                    "parameters": {"auto_start_ui": True, "dry_run": False},
                    "dry_run": True,
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "validated"
            assert response.json()["plan"] == {"stack": "azure-preview", "steps": ["produce", "consume"]}
            assert pipeline_module.executions == []
            for operation in (tracker, checkpoint, ui, submit):
                operation.assert_not_called()

        response = client.post(endpoint, headers=auth, json=request)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "completed"
        assert pipeline_module.executions == ["produce", "consume"]
        assert pipeline_module.test_pipeline.stack.name == "existing"
        submit.assert_not_called()

    @pytest.mark.parametrize(
        ("name", "extra", "status", "detail"),
        [
            ("missing", {}, 404, "not found"),
            ("test_pipeline", {"stack": "unregistered-azure"}, 422, "Unknown execution stack"),
            ("test_pipeline", {"parameters": {"stack": {"region": "west"}}}, 422, "Execution stack must"),
            ("test_pipeline", {"parameters": {"env": "missing-env"}}, 422, "No execution stack"),
            ("invalid", {}, 422, "undefined asset"),
            ("step_entrypoint", {}, 422, "Entrypoint"),
            ("execute_during_factory", {}, 422, "started a run during validation"),
            ("step_during_factory", {}, 422, "attempted to execute step"),
            ("unvalidated", {}, 422, "validated execution plan"),
            ("test_pipeline", {"parameters": {"resources": {"invalid_property": 1}}}, 422, "invalid_property"),
        ],
    )
    def test_dry_run_rejects_invalid_plan(self, client, execute_token, pipeline_module, name, extra, status, detail):
        response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {execute_token}"},
            json={"pipeline_module": pipeline_module.__name__, "pipeline_name": name, "dry_run": True, **extra},
        )
        assert response.status_code == status, response.text
        assert detail in response.json()["detail"]
        assert pipeline_module.executions == []

    def test_dry_run_rejects_unguarded_module_execution(self, client, execute_token, tmp_path, monkeypatch):
        from flowyml.core.step import get_registered_steps

        helper = tmp_path / "separate_pipeline_steps.py"
        helper.write_text("from flowyml import step\n@step\ndef helper_step():\n    return 3\n")
        source = tmp_path / "unguarded_pipeline.py"
        source.write_text(
            "from flowyml import Pipeline, step\n"
            "from pathlib import Path\n"
            "from separate_pipeline_steps import helper_step\n"
            "@step\n"
            "def execute():\n"
            "    Path('launched').touch()\n"
            "pipeline = Pipeline.from_steps(execute, name='unguarded')\n"
            "pipeline.run()\n",
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        endpoint = "/api/execution/execute"
        auth = {"Authorization": f"Bearer {execute_token}"}
        request = {"pipeline_module": source.stem, "pipeline_name": "pipeline"}
        try:
            for _ in range(2):
                response = client.post(endpoint, headers=auth, json={**request, "dry_run": True})
                assert response.status_code == 422, response.text
                assert "started a run during validation" in response.json()["detail"]
                assert {s.name for s in get_registered_steps()} == {"helper_step"}
                assert not (tmp_path / "launched").exists()
            source.write_text(source.read_text().replace("pipeline.run()\n", ""))
            response = client.post(endpoint, headers=auth, json={**request, "dry_run": True})
            assert response.status_code == 200, response.text
            assert not (tmp_path / "launched").exists()
            response = client.post(endpoint, headers=auth, json=request)
            assert response.status_code == 200, response.text
            assert (tmp_path / "launched").exists()
        finally:
            sys.modules.pop(helper.stem, None)
            sys.modules.pop(source.stem, None)

    def test_preview_keeps_concurrent_registrations(self):
        from concurrent.futures import ThreadPoolExecutor

        from flowyml import step
        from flowyml.core.step import get_registered_steps, planning_only

        def register_other():
            return step(lambda: None, name="concurrent")

        with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(ValueError, match="bad import"):
            with planning_only(importing=True):
                step(lambda: None, name="aborted")
                other = pool.submit(register_other).result()
                raise ValueError("bad import")
        assert get_registered_steps() == [other]

    def test_preview_then_submit_factory_with_inner_steps(self, client, execute_token, pipeline_module):
        from flowyml import Pipeline, step

        calls = []

        def factory():
            @step(outputs=["created"])
            def inner_step():
                calls.append("run")
                return True

            return Pipeline.from_steps(inner_step, name="factory", enable_cache=False)

        pipeline_module.factory = factory
        endpoint = "/api/execution/execute"
        auth = {"Authorization": f"Bearer {execute_token}"}
        request = {"pipeline_module": pipeline_module.__name__, "pipeline_name": "factory"}
        for _ in range(2):
            response = client.post(endpoint, headers=auth, json={**request, "dry_run": True})
            assert response.status_code == 200 and calls == []
        response = client.post(endpoint, headers=auth, json=request)
        assert response.status_code == 200 and calls == ["run"]

    def test_remote_preview_checks_enterprise_policy(self, client, execute_token, pipeline_module, tmp_path):
        (tmp_path / "restricted.yaml").write_text(
            "apiVersion: flowyml.io/v1\nkind: Stack\nmetadata: {name: restricted, version: 1.0.0}\n"
            "spec:\n  backend: local\n  runtime: {pythonVersion: '3.11'}\n  compute: {type: cpu}\n"
            "  permissions: {allowedGroups: [operations]}\n",
        )
        response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {execute_token}"},
            json={
                "pipeline_module": pipeline_module.__name__,
                "pipeline_name": "test_pipeline",
                "stack": tmp_path.as_uri() + "#restricted",
                "dry_run": True,
            },
        )
        assert response.status_code == 422, response.text
        assert "Policy validation failed for stack 'restricted'" in response.json()["detail"]
        assert pipeline_module.executions == []

    def test_import_and_build_run_off_the_event_loop(self, pipeline_module, monkeypatch):
        import asyncio
        import importlib
        from threading import get_ident

        from flowyml.ui.backend.routers.execution import PipelineExecutionRequest, execute_pipeline

        observed = []
        original_import = importlib.import_module
        original_build = pipeline_module.test_pipeline.build

        def import_module(name, package=None):
            if name == pipeline_module.__name__:
                observed.append(get_ident())
            return original_import(name, package)

        def build():
            observed.append(get_ident())
            return original_build()

        monkeypatch.setattr(importlib, "import_module", import_module)
        monkeypatch.setattr(pipeline_module.test_pipeline, "build", build)
        request = PipelineExecutionRequest(
            pipeline_module=pipeline_module.__name__,
            pipeline_name="test_pipeline",
            dry_run=True,
        )
        assert asyncio.run(execute_pipeline(request, token_data={}))["status"] == "validated"
        assert len(observed) == 2 and get_ident() not in observed

    @pytest.mark.parametrize("source", ["dashboard", "cli"])
    def test_versioned_submission_forwards_the_importable_entrypoint(
        self,
        client,
        execute_token,
        pipeline_module,
        tmp_path,
        source,
        monkeypatch,
    ):
        from flowyml import Pipeline
        from flowyml.core.submission_result import SubmissionResult

        calls = []

        def submit(pipeline, **kwargs):
            calls.append(pipeline._source_module)
            return SubmissionResult("job-1")

        stack = pipeline_module.test_pipeline.stack
        monkeypatch.setattr(stack.orchestrator, "run_pipeline", submit)
        pipeline_module.versioned = Pipeline(
            "versioned",
            version="v1.0",
            stack=stack,
            enable_experiment_tracking=False,
            enable_checkpointing=False,
        )
        pipeline_module.versioned.add_step(pipeline_module.step_entrypoint)
        if source == "dashboard":
            response = client.post(
                "/api/execution/execute",
                headers={"Authorization": f"Bearer {execute_token}"},
                json={"pipeline_module": pipeline_module.__name__, "pipeline_name": "versioned"},
            )
            assert response.status_code == 200 and response.json()["remote_job_id"] == "job-1"
            assert calls == [f"{pipeline_module.__name__}:versioned"]
        else:
            from flowyml.cli.run import run_pipeline

            module = tmp_path / "versioned_job.py"
            module.write_text(f"from {pipeline_module.__name__} import versioned as pipeline\n")
            try:
                assert run_pipeline(module.stem, auto_start_ui=False)["remote_job_id"] == "job-1"
            finally:
                sys.modules.pop(module.stem, None)
            assert calls == [f"{module.stem}:pipeline"]

    def test_execute_pipeline_without_auth(self, client):
        """Test that execution without auth fails."""
        response = client.post(
            "/api/execution/execute",
            json={
                "pipeline_module": "test.pipeline",
                "pipeline_name": "test_pipeline",
            },
        )

        assert response.status_code == 401

    def test_execute_pipeline_without_execute_permission(self, client):
        """Test that execution without execute permission fails."""
        from flowyml.ui.backend.auth import token_manager

        read_only_token = token_manager.create_token(
            name="Read Only",
            permissions=["read"],
        )

        response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {read_only_token}"},
            json={
                "pipeline_module": "test.pipeline",
                "pipeline_name": "test_pipeline",
            },
        )

        assert response.status_code == 403

    def test_execute_with_wrong_project_scope(self, client, project_token):
        """Test that project-scoped token cannot execute in different project."""
        response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {project_token}"},
            json={
                "pipeline_module": "test.pipeline",
                "pipeline_name": "test_pipeline",
                "project": "different_project",  # Token is scoped to test_project
            },
        )

        assert response.status_code == 403
        assert "scoped to project" in response.json()["detail"]

    def test_execute_with_correct_project_scope(self, client, project_token, pipeline_module):
        """Test execution with matching project scope."""
        response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {project_token}"},
            json={
                "pipeline_module": pipeline_module.__name__,
                "pipeline_name": "test_pipeline",
                "project": "test_project",
                "dry_run": True,
            },
        )

        assert response.status_code == 200

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_execute_invalid_module(self, client, execute_token, dry_run):
        """Test execution with invalid module."""
        response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {execute_token}"},
            json={
                "pipeline_module": "nonexistent.module",
                "pipeline_name": "test_pipeline",
                "dry_run": dry_run,
            },
        )

        assert response.status_code == 404
        assert "not found" in response.json()["detail"]


class TestSecurityFeatures:
    """Test security features of the API."""

    def test_token_not_exposed_in_list(self, client, admin_token):
        """Test that actual tokens are never exposed in listings."""
        # Create a token
        client.post(
            "/api/execution/tokens",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"name": "Secret Token"},
        )

        # List tokens
        response = client.get(
            "/api/execution/tokens",
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        data = response.json()
        for token_info in data["tokens"]:
            # Ensure no actual token value is present
            assert "token" not in token_info
            assert not any(val.startswith("uf_") for val in token_info.values() if isinstance(val, str))

    def test_token_hash_storage(self, temp_tokens_file):
        """Test that tokens are stored as hashes, not plaintext."""
        from flowyml.ui.backend.auth import TokenManager
        import json

        manager = TokenManager(tokens_file=temp_tokens_file)
        token = manager.create_token(name="Test")

        # Read the file directly
        with open(temp_tokens_file, "r") as f:
            stored_data = json.load(f)

        # Check that the actual token is not in the file
        file_content = json.dumps(stored_data)
        assert token not in file_content

        # But we should have a hash
        assert len(stored_data) > 0


class TestAPIIntegration:
    """Integration tests for the complete API flow."""

    def test_complete_workflow(self, client, temp_tokens_file, monkeypatch, pipeline_module):
        """Test complete workflow: init -> create token -> execute."""
        from flowyml.ui.backend.auth import token_manager

        monkeypatch.setattr(token_manager, "tokens_file", Path(temp_tokens_file))
        monkeypatch.setattr(token_manager, "tokens", {})

        # 1. Initialize first token
        init_response = client.post("/api/execution/tokens/init")
        assert init_response.status_code == 200
        admin_token = init_response.json()["token"]

        # 2. Create execute token
        create_response = client.post(
            "/api/execution/tokens",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={
                "name": "Execute Token",
                "permissions": ["read", "execute"],
            },
        )
        assert create_response.status_code == 200
        exec_token = create_response.json()["token"]

        # 3. Execute pipeline (dry run)
        exec_response = client.post(
            "/api/execution/execute",
            headers={"Authorization": f"Bearer {exec_token}"},
            json={
                "pipeline_module": pipeline_module.__name__,
                "pipeline_name": "test_pipeline",
                "dry_run": True,
            },
        )
        assert exec_response.status_code == 200
        assert exec_response.json()["status"] == "validated"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
