"""Drive the released Zed server over LSP and its interactive graph in Chromium."""

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ARCHIVE = Path(__file__).parent / "dist/flowyml-studio.pyz"


class Editor:
    def __init__(self, cwd):
        self.proc = subprocess.Popen(
            [sys.executable, "-I", str(ARCHIVE)],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.messages = queue.Queue()
        self.pending = []
        self.id = 0

        def read():
            while line := self.proc.stdout.readline():
                length = int(line.partition(b":")[2])
                self.proc.stdout.readline()
                self.messages.put(json.loads(self.proc.stdout.read(length)))

        threading.Thread(target=read, daemon=True).start()

    def send(self, method, params, **extra):
        data = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, **extra}).encode()
        self.proc.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        self.proc.stdin.flush()

    def wait(self, predicate):
        while True:
            for index, value in enumerate(self.pending):
                if predicate(value):
                    return self.pending.pop(index)
            self.pending.append(self.messages.get(timeout=15))

    def call(self, method, params):
        self.id += 1
        self.send(method, params, id=self.id)
        return self.wait(lambda m: m.get("id") == self.id)["result"]

    def open(self, file, text):
        self.send(
            "textDocument/didOpen",
            {"textDocument": {"uri": file.as_uri(), "version": 1, "languageId": "python", "text": text}},
        )

    def close(self):
        try:
            self.call("shutdown", {})
            self.send("exit", {})
            assert self.proc.wait(timeout=10) == 0
        finally:
            self.proc.kill()
            self.proc.wait()


def test_source_and_notebook(tmp_path):
    source_dir = tmp_path / "source with spaces"
    source_dir.mkdir()
    main = source_dir / "pipeline.py"
    steps = source_dir / "steps.py"
    main.write_text(
        "from flowyml import Pipeline\nfrom steps import collect, train\ndef job():\n    return Pipeline.from_steps(collect, train, name='Forecast')\n",
    )
    declarations = "from flowyml import step\nfrom pathlib import Path\n@step(outputs=['samples'])\ndef collect(): return 42\n@step(inputs=['samples'], outputs=['model'])\ndef train(samples): return samples\nPath('was-imported').touch()\n"
    steps.write_text(declarations)
    server = Editor(source_dir)
    try:
        cap = server.call(
            "initialize",
            {"rootUri": source_dir.as_uri(), "capabilities": {"window": {"showDocument": {"support": True}}}},
        )
        assert cap["capabilities"]["definitionProvider"]
        server.send("initialized", {})
        server.open(main, main.read_text())
        opened = server.wait(lambda m: m.get("method") == "window/showDocument")
        url = opened["params"]["uri"]
        assert url.startswith("http://127.0.0.1:")
        server.open(steps, declarations)
        assert not (source_dir / "was-imported").exists()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
            try:
                page = browser.new_page()
                page.on("pageerror", lambda exc: print("Studio page error:", exc))
                page.goto(url)
                expect(page.locator("#title")).to_have_text("Forecast")
                expect(page.locator(".edge")).to_have_count(1)
                page.locator(".node").filter(has_text="train").click()
                expect(page.locator("#detail")).to_contain_text("samples")
                page.locator("#detail").get_by_role("button", name="Go to source").click()
                jump = server.wait(
                    lambda m: m.get("method") == "window/showDocument" and m["params"]["uri"] == steps.as_uri(),
                )
                assert jump["params"]["selection"]["start"]["line"] == 5
                location = server.call(
                    "textDocument/definition",
                    {"textDocument": {"uri": steps.as_uri()}, "position": {"line": 4, "character": 17}},
                )
                assert location[0]["uri"] == steps.as_uri() and location[0]["range"]["start"]["line"] == 3
                broken = declarations.replace("inputs=['samples']", "inputs=['samplse']")
                server.send(
                    "textDocument/didChange",
                    {"textDocument": {"uri": steps.as_uri(), "version": 2}, "contentChanges": [{"text": broken}]},
                )
                diag = server.wait(
                    lambda m: m.get("method") == "textDocument/publishDiagnostics"
                    and m["params"]["uri"] == steps.as_uri()
                    and any("samplse" in d["message"] for d in m["params"]["diagnostics"]),
                )
                assert any(d["severity"] == 1 for d in diag["params"]["diagnostics"])
                expect(page.locator(".edge")).to_have_count(0)
                server.send(
                    "textDocument/didChange",
                    {"textDocument": {"uri": steps.as_uri(), "version": 3}, "contentChanges": [{"text": declarations}]},
                )
                expect(page.locator(".edge")).to_have_count(1)
                assert not (source_dir / "was-imported").exists()
                page.get_by_role("button", name="Build SDK graph").click()
                expect(page.locator("body")).to_have_attribute("data-view", "definition")
                assert (source_dir / "was-imported").exists()
                notebook = source_dir / "model.py"
                notebook.write_text(
                    '# /// flowyml-notebook\n# name: Training cells\n# ///\n\n# %% [code] id=a "Load"\ndata = 12\n\n# %% [code] id=b "Fit"\nprint(data)\n',
                )
                server.open(notebook, notebook.read_text())
                expect(page.locator("#title")).to_have_text("Training cells")
                expect(page.locator(".node")).to_have_count(2)
                expect(page.locator(".edge")).to_have_count(1)
                assert json.load(urlopen(url + "state"))["graph"]["unit"] == "cell"
                fixture = Path(__file__).resolve().parents[1] / "vscode/test/run_fixture.py"
                subprocess.run([sys.executable, "-I", fixture, "running"], cwd=source_dir, check=True)
                page.get_by_role("link", name="Recent runs").click()
                page.get_by_role("link", name="Weekly demand forecast").click()
                expect(page.locator("#run-status")).to_have_text("Running")
                page.get_by_role("tab", name="Metrics").click()
                expect(page.locator("#content")).to_contain_text("validation_loss")
                page.get_by_role("button", name="View DAG").click()
                train = page.locator(".node").filter(has_text="train_forecast")
                train.click()
                expect(page.locator(".node-facts")).to_contain_text("321.5 MiB")
                subprocess.run([sys.executable, "-I", fixture, "failed"], cwd=source_dir, check=True)
                expect(train).to_have_attribute("data-state", "bad", timeout=15000)
                page.get_by_role("button", name="Follow step logs").click()
                expect(page.get_by_role("heading", name="Worker logs")).to_be_visible()
                expect(page.get_by_role("status")).to_contain_text("finished", timeout=15000)
                page.get_by_role("link", name="Recent runs").click()
                page.get_by_role("link", name="Forecast baseline").click()
                page.get_by_role("button", name="View DAG").click()
                page.get_by_role("button", name="Inspect recorded artifact trained_model").click()
                expect(page.locator(".curves")).to_contain_text("val_loss")
                expect(page.locator(".curve .series")).to_have_count(2)
                page.get_by_role("link", name="Recent runs").click()
                page.get_by_role("link", name="Weekly demand forecast").click()
                page.get_by_role("button", name="View DAG").click()
                page.get_by_role("button", name="Inspect recorded artifact features").click()
                expect(page.locator(".dataset-profile table")).to_contain_text("18.5")
            finally:
                browser.close()
    finally:
        server.close()
