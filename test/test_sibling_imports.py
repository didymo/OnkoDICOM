"""Test files import each other by plain name (``from test_model_roi import ...``), never through ``test.``.

``test`` is also a package in Python's standard library. Where that is installed (GitHub's Ubuntu runners), it wins
over this directory, which has no __init__.py, and ``from test.test_model_roi import ...`` raises ModuleNotFoundError.
Where it is not installed (uv's Pythons, on the Gitea runners) the import works, so only this test shows the mistake.
"""

import ast
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent


def _imports_through_test(source: str) -> list[int]:
    """The lines that import from the package ``test``."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module]
        if any(name == "test" or name.startswith("test.") for name in names):
            lines.append(node.lineno)
    return lines


def test_no_test_file_imports_through_the_name_test() -> None:
    files = [p for p in TEST_DIR.rglob("*.py")]
    assert Path(__file__).resolve() in files
    found = {str(p.relative_to(TEST_DIR)): lines for p in files if (lines := _imports_through_test(p.read_text("utf-8")))}
    assert not found, f"import these by plain name, without 'test.': {found}"


def test_the_check_sees_each_form_of_the_import() -> None:
    source = "import test.a\nfrom test.b import c\ndef f():\n    from test import d\nimport test_e\nfrom test_f import g\n"
    assert _imports_through_test(source) == [1, 2, 4]
