"""PyMuPDF を `--no-deps` で入れた前提 (フル版の依存を持ち込まない) が崩れていないかを確かめる。

PyMuPDF 2.0 のフル版は pymupdf4llm・pymupdf.layout・numpy・onnxruntime などに依存し、
依存ごと入れると `import pymupdf` の時点で ONNX のレイアウトモデルまで読み込む
(上流の `try: import pymupdf4llm` が成功するため)。pdftosvg はこれらを使わないので、
`pdftosvg/pymupdf-pin.txt` から `--no-deps` で入れる。ここで落ちたら、誰かが依存ごと
入れたか、requirements へ PyMuPDF を戻したかのどちらか。

`import pymupdf` の副作用は子プロセスで確かめる (このプロセスの `sys.modules` は他の
テストの import で汚れているため)。
"""

import importlib.metadata
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
SAMPLE = Path(__file__).resolve().parent / "fixtures" / "sample.pdf"
HINT = "PyMuPDF は pymupdf-pin.txt から --no-deps で入れる前提です。pdftosvg\\setup-dev.bat --clean で pdftosvg\\.venv を作り直してください。"
ABSENT_DISTS = [
    "onnxruntime",
    "numpy",
    "pymupdf4llm",
    "pymupdf-layout",
    "networkx",
    "psutil",
    "tabulate",
]
ABSENT_MODULES = ["onnxruntime", "numpy", "pymupdf4llm", "pymupdf.layout"]


@pytest.mark.parametrize("dist", ABSENT_DISTS)
def test_unwanted_distribution_is_not_installed(dist):
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.distribution(dist)
        pytest.fail(f"{dist} が入っています。{HINT}")


# pymupdf4llm はここに入れない。フル版の wheel は pymupdf4llm のコードを同梱しているので
# (配布物としての pymupdf4llm は入らない)、`find_spec` では見つかる。見張るべきは「読み込まれる
# こと」で、それは下の 2 本が `sys.modules` で確かめる (numpy が無ければ import に失敗して読み込まれない)。
@pytest.mark.parametrize("mod", ["onnxruntime", "numpy"])
def test_unwanted_module_is_not_findable(mod):
    assert importlib.util.find_spec(mod) is None, HINT


def _child(code: str) -> dict:
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=SRC,
        env={**os.environ, "PYTHONPATH": str(SRC)},
        check=True,
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_import_pymupdf_loads_no_layout_stack():
    r = _child(
        "import json,sys,pymupdf;"
        "print(json.dumps({'mods':sorted(sys.modules),'layout':getattr(pymupdf,'_get_layout',None) is None}))"
    )
    assert not [m for m in ABSENT_MODULES if m in r["mods"]], HINT
    assert r["layout"] is True, HINT


def test_export_path_loads_no_layout_stack_or_extra_extensions():
    # 書き出しの経路 (load_document → page_to_svg を通常・annotate・grayscale の 3 通り) を通した後の
    # sys.modules に、レイアウト解析の一式と、lite 版に無い拡張 (_features・_tgif) が無いこと。
    code = (
        "import json,sys;"
        "from engine.pdf_engine import load_document;"
        "from export.svg_exporter import page_to_svg;"
        f"doc=load_document({str(SAMPLE)!r});"
        "[page_to_svg(p, **kw) for p in doc.pages for kw in ({}, {'annotate': True}, {'grayscale': True})];"
        "print(json.dumps({'mods':sorted(sys.modules)}))"
    )
    r = _child(code)
    bad = [
        m for m in r["mods"] if m in ABSENT_MODULES or "_features" in m or "_tgif" in m
    ]
    assert not bad, f"{bad}: {HINT}"
