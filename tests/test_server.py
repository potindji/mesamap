from threading import Thread
from urllib.request import urlopen

from mesamap.server import GraphState, _Server, highlight_source, make_handler


def test_highlight_source_marks_python_tokens_across_lines():
    code = 'def f(value=42):\n    text = """one\n two"""\n    return len(value) # note\n'
    highlights, incomplete = highlight_source(code)
    lines = code.split("\n")

    def has_token(line, text, kind):
        return any(
            span["kind"] == kind and lines[line][span["start"]:span["end"]] == text
            for span in highlights[line]
        )

    assert not incomplete
    assert has_token(0, "def", "keyword")
    assert has_token(0, "42", "number")
    assert has_token(1, '"""one', "string")
    assert has_token(2, ' two"""', "string")
    assert has_token(3, "len", "builtin")
    assert has_token(3, "# note", "comment")


def test_highlight_source_reports_incomplete_python():
    _, incomplete = highlight_source('value = """unfinished\n')

    assert incomplete


def test_server_serves_bundled_inter_font():
    server = _Server(("127.0.0.1", 0), make_handler(None, GraphState()))
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        font_url = (
            f"http://127.0.0.1:{server.server_port}"
            "/static/fonts/inter-latin-wght-normal.woff2"
        )
        with urlopen(font_url) as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "font/woff2"
            assert response.read(4) == b"wOF2"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
