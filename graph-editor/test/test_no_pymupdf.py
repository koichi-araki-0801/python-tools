"""graph-editor の開発用 venv に PyMuPDF が入っていないことを固定する。

開発用 venv はプロジェクトごとに分かれていて、各プロジェクトは自分の requirements だけで動く
ことを保証する。graph-editor は実行時依存ゼロ (標準ライブラリのみ) で、PyMuPDF は pdf-to-svg の
依存である。graph-editor のテストが pdf-to-svg の依存に頼り始めると (たとえば pdf-to-svg の
`src` を読み込む)、それに気づく場所がここになる。
"""
from __future__ import annotations

import importlib

import pytest


def test_graph_editor_venv_cannot_import_pymupdf():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("pymupdf")
