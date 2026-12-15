"""PyMuPDF (AGPL) を import してよいのは `engine/pdf_engine.py` だけ、という不変則の機械検査。

設計正典の「PyMuPDF 依存は `engine/pdf_engine.py` に閉じる」(将来の pypdfium2 差し替えを
守るため) を AST で確かめる。あわせて、互換名 `fitz` が src・test・spec・docs ツールに
残っていないことも確かめる (2.0 以降で `fitz` は非推奨の互換パッケージのため)。
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
ALLOWED = {"engine/pdf_engine.py"}
_NAMES = ("pymupdf", "fitz")


def _imports_pymupdf(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            a.name.split(".")[0] in _NAMES for a in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".")[0] in _NAMES
        ):
            return True
    return False


def test_only_pdf_engine_imports_pymupdf():
    offenders = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if _imports_pymupdf(ast.parse(p.read_text(encoding="utf-8")))
    }
    assert offenders == ALLOWED


def test_no_fitz_left_in_code():
    this = Path(__file__).resolve()
    roots = [
        SRC,
        SRC.parent / "test",
        SRC.parent / "packaging",
        SRC.parents[1] / "docs" / "pdftosvg" / "_build",
    ]
    hits = [
        f"{p}:{i}"
        for r in roots
        for p in r.rglob("*")
        if p.suffix in (".py", ".spec") and p.resolve() != this
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if "fitz" in line
    ]
    assert hits == []
