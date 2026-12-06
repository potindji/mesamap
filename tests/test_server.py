from mesamap.server import highlight_source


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
