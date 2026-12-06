from __future__ import annotations

import argparse
import json
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .analyzer import Analyzer
from .server import serve


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="mesamap",
        description="Live UML-style map of a Mesa (or any Python) agent-based model.")
    ap.add_argument("path", nargs="?", default=".", help="project folder (default: current folder)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--exclude", action="append", default=[], metavar="DIR",
                    help="folder name to skip (repeatable), e.g. --exclude tests")
    ap.add_argument("--editor", default="vscode",
                    help="URL scheme used by 'open in editor' links: vscode, cursor, vscodium...")
    ap.add_argument("--export", metavar="FILE", help="write the graph as JSON and exit")
    ap.add_argument("--version", action="version", version=f"mesamap {__version__}")
    args = ap.parse_args(argv)

    root = Path(args.path)
    if not root.is_dir():
        raise SystemExit(f"mesamap: {root} is not a folder")
    analyzer = Analyzer(root, exclude=tuple(args.exclude))

    if args.export:
        analyzer.refresh(force=True)
        Path(args.export).write_text(json.dumps(analyzer.graph, indent=2), encoding="utf-8")
        s = analyzer.graph["stats"]
        print(f"wrote {args.export}: {s['classes']} classes, {s['methods']} methods, "
              f"{s['relations']} relations")
        return

    def ready(url: str) -> None:
        print(f"mesamap {__version__} - mapping {analyzer.root}")
        print(f"  open {url}   (Ctrl+C to stop; the map updates when you save a file)")
        if not args.no_browser:
            threading.Timer(0.4, webbrowser.open, args=(url,)).start()

    serve(analyzer, host=args.host, port=args.port, editor=args.editor, on_ready=ready)


if __name__ == "__main__":
    main()
