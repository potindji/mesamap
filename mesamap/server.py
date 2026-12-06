"""Tiny dependency-free HTTP server: serves the UI, the graph, and live updates."""
from __future__ import annotations

import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .analyzer import Analyzer

STATIC = Path(__file__).parent / "static"
STATIC_FILES = {"index.html": "text/html; charset=utf-8",
                "layout.js": "application/javascript"}


class GraphState:
    """Latest graph + a condition variable that wakes up SSE clients."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.version = 0
        self.payload: dict = {}

    def publish(self, graph: dict, changed: list[str], editor: str) -> None:
        with self.cond:
            self.version += 1
            graph = dict(graph, editor=editor)
            self.payload = {"version": self.version, "graph": graph, "changed": changed}
            self.cond.notify_all()


def make_handler(analyzer: Analyzer, state: GraphState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "mesamap"

        def log_message(self, *args) -> None:  # keep the terminal quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                return self._file("index.html")
            if url.path.startswith("/static/"):
                return self._file(url.path[len("/static/"):])
            if url.path == "/graph.json":
                with state.cond:
                    body = json.dumps(state.payload.get("graph", {})).encode()
                return self._send(200, body, "application/json")
            if url.path == "/api/source":
                node_id = parse_qs(url.query).get("id", [""])[0]
                src = analyzer.source_of(node_id)
                if src is None:
                    return self._send(404, b'{"error":"unknown node"}', "application/json")
                return self._send(200, json.dumps(src).encode(), "application/json")
            if url.path == "/events":
                return self._events()
            self._send(404, b"not found", "text/plain")

        def _file(self, name: str) -> None:
            ctype = STATIC_FILES.get(name)
            path = STATIC / name
            if ctype is None or not path.exists():
                return self._send(404, b"not found", "text/plain")
            self._send(200, path.read_bytes(), ctype)

        def _events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last = -1
            while True:
                with state.cond:
                    if state.version == last:
                        state.cond.wait(timeout=15)
                    version, payload = state.version, state.payload
                try:
                    if version != last and payload:
                        data = json.dumps(payload)
                        self.wfile.write(f"event: graph\ndata: {data}\n\n".encode())
                        last = version
                    else:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def watch(analyzer: Analyzer, state: GraphState, editor: str,
          stop: threading.Event, interval: float = 0.6) -> None:
    while not stop.wait(interval):
        try:
            changed_graph, changed = analyzer.refresh()
            if changed_graph:
                state.publish(analyzer.graph, changed, editor)
        except Exception:  # never let the watcher die
            traceback.print_exc()


def serve(analyzer: Analyzer, host: str = "127.0.0.1", port: int = 8765,
          editor: str = "vscode", on_ready=None) -> None:
    state = GraphState()
    analyzer.refresh(force=True)
    state.publish(analyzer.graph, [], editor)
    httpd = None
    for p in range(port, port + 20):
        try:
            httpd = _Server((host, p), make_handler(analyzer, state))
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit(f"mesamap: no free port in {port}-{port + 19}")
    stop = threading.Event()
    threading.Thread(target=watch, args=(analyzer, state, editor, stop), daemon=True).start()
    if on_ready:
        on_ready(f"http://{host}:{port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
