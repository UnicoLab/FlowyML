"""Loopback transport for the Studio graph rendered by the browser."""

import json
import secrets
import subprocess
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from records import read_record, stream_logs

MEDIA = {
    "studio.css": "text/css",
    "graph.css": "text/css",
    "browser.css": "text/css",
    "graph.js": "text/javascript",
    "display.js": "text/javascript",
    "browser.js": "text/javascript",
    "run.css": "text/css",
    "run.js": "text/javascript",
    "run-model.js": "text/javascript",
    "history.js": "text/javascript",
}


class GraphView:
    def __init__(self, studio, archive):
        self.studio = studio
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        with ZipFile(archive) as bundle:
            self.files = {
                name: bundle.read("media/" + name) for name in (*MEDIA, "icons.html", "graph.html", "run.html")
            }

        def page(body, styles, scripts, mode):
            head = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>FlowyML Studio</title>'
            css = "".join(f'<link rel="stylesheet" href="{name}.css">' for name in ("studio", *styles, "browser"))
            nav = '<nav class="studio-nav" aria-label="Studio"><a href="./">Source graph</a><a href="recent">Recent runs</a></nav>'
            js = "".join(f'<script src="{name}.js"></script>' for name in scripts)
            return (
                (head + css + f'</head><body data-page="{mode}">' + nav).encode()
                + self.files["icons.html"]
                + body
                + (js + "</body></html>").encode()
            )

        self.pages = {
            "": page(self.files["graph.html"], ["graph"], ["browser", "display", "graph"], "source"),
            "run": page(self.files["run.html"], ["run"], ["run-model", "history", "display", "run"], "run"),
            "recorded": page(
                self.files["graph.html"],
                ["graph"],
                ["run-model", "history", "display", "graph"],
                "recorded",
            ),
            "recent": page(
                b'<main class="history"><h1>Recent runs</h1><p role="status"></p><ul></ul></main>',
                [],
                ["history"],
                "recent",
            ),
            "logs": page(
                b'<main class="history"><h1>Worker logs</h1><p role="status"></p><pre aria-live="polite"></pre></main>',
                [],
                ["history"],
                "logs",
            ),
        }
        view = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def reply(self, body, kind, status=HTTPStatus.OK):
                self.send_response(status)
                self.send_header("Content-Type", kind + "; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                )
                self.end_headers()
                self.wfile.write(body)

            def resource(self):
                path = urlsplit(self.path).path
                if self.headers.get("Host") == view.host and path.startswith(view.prefix):
                    return path[len(view.prefix) :]
                return None

            def do_GET(self):  # noqa: N802 - standard library handler
                name = self.resource()
                if name in view.pages:
                    self.reply(view.pages[name], "text/html")
                elif name in MEDIA:
                    self.reply(view.files[name], MEDIA[name])
                elif name in {"runs.json", "record.json", "worker-stream"}:
                    params = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=6)
                    run_id = params.get("run", [""])[0]
                    project = params.get("project", [""])[0]
                    step = params.get("step", [""])[0]
                    if name != "runs.json" and not run_id:
                        self.send_error(400)
                        return
                    active = studio.workspace.active
                    cwd = studio.workspace.root_for(active) if active else next(iter(studio.workspace.roots), None)
                    try:
                        if name == "worker-stream":
                            self.send_response(200)
                            self.send_header("Content-Type", "text/event-stream")
                            self.send_header("Cache-Control", "no-store")
                            self.end_headers()
                            stream_logs(cwd, run_id, project, step, self.wfile.write)
                            return
                        record = read_record(
                            cwd,
                            None if name == "runs.json" else run_id,
                            project,
                            full="full" in params,
                        )
                        self.reply(json.dumps(record).encode(), "application/json")
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
                        self.reply(json.dumps({"error": str(exc)}).encode(), "application/json", 422)
                elif name == "state":
                    self.reply(json.dumps(studio.snapshot()).encode(), "application/json")
                else:
                    self.send_error(404)

            def do_POST(self):  # noqa: N802 - standard library handler
                if self.resource() != "action" or self.headers.get("Origin") != "http://" + view.host:
                    self.send_error(403)
                    return
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 4096:
                        raise ValueError
                    message = json.loads(self.rfile.read(size))
                    if not isinstance(message, dict):
                        raise ValueError
                    studio.graph_action(message)
                except (ValueError, KeyError, TypeError):
                    self.send_error(400)
                    return
                self.reply(b"{}", "application/json")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1:" + str(self.server.server_port)
        self.url = "http://" + self.host + self.prefix
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
