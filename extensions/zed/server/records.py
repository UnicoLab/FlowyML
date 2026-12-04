"""Read records and follow output through the SDK's project-scoped CLI."""

import json
import queue
import subprocess
import sys
import threading


def cli(*args):
    return [sys.executable, "-I", "-u", "-m", "flowyml", *args]


def read_record(cwd, run_id=None, project="", *, full=False):
    if run_id is None:
        args = ["runs", "list", "--format", "json", "--limit", "30"]
    else:
        args = ["runs", "inspect", "--format", "json", "--project", project]
        if not full:
            args.append("--compact")
        args.extend(["--", run_id])
    read = subprocess.run(cli(*args), cwd=cwd, capture_output=True, text=True, timeout=30)
    if read.returncode:
        raise ValueError(read.stderr.strip()[-600:] or "Install the Basic SDK to inspect recorded runs.")
    return json.loads(read.stdout)


def stream_logs(cwd, run_id, project, step, write):
    args = ["logs", "--follow", "--project", project]
    if step:
        args.extend(["--step", step])
    args.extend(["--", run_id])
    with subprocess.Popen(
        cli(*args),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as child:
        lines = queue.Queue(maxsize=256)
        disconnected = threading.Event()

        def feed():
            for value in child.stdout:
                while not disconnected.is_set():
                    try:
                        lines.put(value, timeout=0.25)
                        break
                    except queue.Full:
                        continue
                if disconnected.is_set():
                    return

        reader = threading.Thread(target=feed, daemon=True)
        reader.start()
        try:
            while reader.is_alive() or not lines.empty():
                try:
                    line = lines.get(timeout=2)
                except queue.Empty:
                    write(b": heartbeat\n\n")
                else:
                    write(("data: " + json.dumps(line) + "\n\n").encode())
            write(b"event: done\ndata: {}\n\n")
        finally:
            disconnected.set()
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
