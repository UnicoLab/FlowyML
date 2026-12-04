# ruff: noqa: S101
# These assertions are release acceptance tests.
"""Install the release wheels the way users install them, including a Light-to-Basic upgrade."""

import json
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
JOB = f"{REPO / 'examples/light_training.py'}:job"


def check(dist):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        constraints = work / "packages.txt"
        packages = {"basic": "flowyml", "light": "flowyml-light", "runtime": "flowyml-runtime"}
        wheels = {name: next((dist / folder).glob("*.whl")).resolve() for folder, name in packages.items()}
        constraints.write_text(
            "".join(f"{name} @ {wheel.as_uri()}\n" for name, wheel in wheels.items()),
        )
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"

        def run(*args, capture=False):
            return subprocess.run(
                args,
                cwd=work,
                env=env,
                check=True,
                text=True,
                stdout=subprocess.PIPE if capture else None,
            ).stdout

        def create(name):
            directory = work / name
            venv.EnvBuilder(with_pip=True).create(directory)
            scripts = directory / ("Scripts" if os.name == "nt" else "bin")
            return scripts / ("python.exe" if os.name == "nt" else "python"), scripts / (
                "flowyml.exe" if os.name == "nt" else "flowyml"
            )

        def install(py, name, *options):
            sources = ["-c", constraints]
            if "--no-index" in options:
                sources = [arg for wheel in wheels.values() for arg in ("--find-links", wheel.parent)]
            run(py, "-m", "pip", "install", *sources, *options, name)
            run(py, "-m", "pip", "check")

        basic, basic_cli = create("basic")
        install(basic, "flowyml")
        run(
            basic,
            "-I",
            "-c",
            "from importlib.metadata import distributions; from flowyml import Pipeline; "
            "names = {d.metadata['Name'].lower() for d in distributions()}; "
            "assert {'flowyml', 'flowyml-runtime', 'fastapi', 'sqlalchemy'} <= names and 'flowyml-light' not in names",
        )
        run(basic_cli, "stack", "--help", capture=True)
        sdk_job = work / "sdk_job.py"
        sdk_job.write_text(
            "from flowyml import LocalStack, Pipeline, step\n\n"
            "@step(outputs=['count'])\ndef count():\n    return 3\n\n"
            "job = Pipeline.from_steps(count, name='release-check', stack=LocalStack(), "
            "enable_experiment_tracking=False)\n"
            "assert job.run(run_id='sdk-smoke', auto_start_ui=False).success\n",
        )
        run(basic, sdk_job)
        record = json.loads(run(basic_cli, "runs", "inspect", "sdk-smoke", "--format", "json", capture=True))
        assert record["steps"]["count"]["status"] == "completed"
        graph = run(basic_cli, "inspect", JOB, capture=True)

        light, light_cli = create("light")
        install(light, "flowyml-light", "--no-index")
        run(
            light,
            "-I",
            "-c",
            "from importlib.metadata import distributions; from flowyml.light import Pipeline; "
            "names = {d.metadata['Name'].lower() for d in distributions()} - {'pip', 'setuptools', 'wheel'}; "
            "assert names == {'flowyml-light', 'flowyml-runtime'}, names",
        )
        run(light, "-B", "-m", "unittest", "discover", "-s", REPO / "light/tests")
        assert run(light_cli, "inspect", JOB, capture=True) == graph
        run(light_cli, "run", JOB, "--cache-dir", work / "cache")
        install(light, "flowyml")
        assert run(light, "-m", "flowyml", "inspect", JOB, capture=True) == graph
        summary = run(light_cli, "run", JOB, "--cache-dir", work / "cache", capture=True)
        assert "fit_baseline: cached" in summary and "evaluate: cached" in summary
        run(light, "-B", "-m", "unittest", "discover", "-s", REPO / "light/tests")
        run(light, "-m", "pip", "uninstall", "-y", "flowyml-light")
        run(light_cli, "stack", "--help", capture=True)
        install(basic, "flowyml[light]", "--no-index")
        run(basic, "-m", "pip", "uninstall", "-y", "flowyml")
        run(basic, "-m", "pip", "check")
        assert run(basic_cli, "inspect", JOB, capture=True) == graph
        print(
            "Verified default Basic, standalone Light, upgrade cache hits and shared CLI ownership.",
        )


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
