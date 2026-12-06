"""Tiny dependency-free HTTP server: serves the UI, the graph, and live updates."""
from __future__ import annotations

import builtins
import io
import json
import keyword
import threading
import traceback
import tokenize
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .analyzer import Analyzer

STATIC = Path(__file__).parent / "static"
STATIC_FILES = {"index.html": "text/html; charset=utf-8",
                "layout.js": "application/javascript",
                "fonts/inter-latin-wght-normal.woff2": "font/woff2"}
BUILTIN_NAMES = frozenset(dir(builtins))


def highlight_source(code: str) -> tuple[list[list[dict[str, int | str]]], bool]:
    lines = code.split("\n")
    highlights: list[list[dict[str, int | str]]] = [[] for _ in lines]
    kinds = {
        tokenize.STRING: "string",
        tokenize.NUMBER: "number",
        tokenize.COMMENT: "comment",
        tokenize.OP: "operator",
        tokenize.ERRORTOKEN: "error",
    }
    for name in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END"):
        token_type = getattr(tokenize, name, None)
        if token_type is not None:
            kinds[token_type] = "string"
    incomplete = False
    try:
        for item in tokenize.generate_tokens(io.StringIO(code).readline):
            kind = kinds.get(item.type)
            if item.type == tokenize.NAME:
                kind = "keyword" if keyword.iskeyword(item.string) else (
                    "builtin" if item.string in BUILTIN_NAMES else None)
            if not kind:
                continue
            for row in range(item.start[0], item.end[0] + 1):
                if row < 1 or row > len(lines):
                    continue
                start = item.start[1] if row == item.start[0] else 0
                end = item.end[1] if row == item.end[0] else len(lines[row - 1])
                if end > start:
                    highlights[row - 1].append({"start": start, "end": end, "kind": kind})
    except (tokenize.TokenError, IndentationError):
        incomplete = True
    return highlights, incomplete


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
                src["highlights"], src["highlight_incomplete"] = highlight_source(src["code"])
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
