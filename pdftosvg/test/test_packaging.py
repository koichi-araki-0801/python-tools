"""配布物と依存ライブラリの約束を確かめる。

- PyMuPDF は `pymupdf-pin.txt` から `--no-deps` で入れる。依存ごと入れると、使わない
  レイアウト解析の一式 (numpy・onnxruntime など) が付いて exe が約 66 MB 太り、起動も遅くなる。
- `scripts/build.py` は、ビルドの後に使わない物が exe に混ざっていないかを見て、あれば止める。
- `pymupdf` を import してよいのは `engine/pdf_engine.py` だけ。
"""

import ast
import importlib.metadata
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_PROJECT = Path(__file__).resolve().parent.parent
_SRC = _PROJECT / "src"
sys.path.insert(0, str(_PROJECT / "scripts"))

import build  # noqa: E402

# ── 開発用 venv と import ──

_HINT = (
    "PyMuPDF は pymupdf-pin.txt から --no-deps で入れます。"
    "pdftosvg\\setup-dev.bat --clean で pdftosvg\\.venv を作り直してください。"
)


@pytest.mark.parametrize(
    "dist",
    [
        "onnxruntime",
        "numpy",
        "pymupdf4llm",
        "pymupdf-layout",
        "networkx",
        "psutil",
        "tabulate",
    ],
)
def test_unwanted_distribution_is_not_installed(dist):
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.distribution(dist)
        pytest.fail(f"{dist} が入っています。{_HINT}")


def test_export_loads_no_layout_stack(vector_pdf):
    """読み込みから書き出しまで通しても、レイアウト解析の一式が読み込まれない。

    ほかのテストの import が混ざらないよう、別のプロセスで確かめる。
    """
    code = (
        "import json, sys, pymupdf\n"
        "from engine.pdf_engine import load_document\n"
        "from export.svg_exporter import page_to_svg\n"
        "layout = getattr(pymupdf, '_get_layout', None)\n"
        "for page in load_document(sys.argv[1]).pages:\n"
        "    for kw in ({}, {'annotate': True}, {'grayscale': True}):\n"
        "        page_to_svg(page, **kw)\n"
        "print(json.dumps([layout is None, sorted(sys.modules)]))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(vector_pdf)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(_SRC)},
        check=True,
    ).stdout
    no_layout, modules = json.loads(out.splitlines()[-1])
    unwanted = {"onnxruntime", "numpy", "pymupdf4llm", "pymupdf.layout"}
    # `_features`・`_tgif` は、レイアウト解析だけが使う拡張
    bad = [m for m in modules if m in unwanted or "_features" in m or "_tgif" in m]
    assert no_layout and not bad, f"{bad}: {_HINT}"


def _imports_pymupdf(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        # `fitz` は PyMuPDF の古い名前で、今も同じものを読み込む
        if any(name.split(".")[0] in ("pymupdf", "fitz") for name in names):
            return True
    return False


def test_only_pdf_engine_imports_pymupdf():
    """PDF を読むライブラリを替えるときに、直すファイルを 1 つで済ませるため。"""
    users = [p for p in _SRC.rglob("*.py") if _imports_pymupdf(p)]
    assert users == [_SRC / "engine" / "pdf_engine.py"]


# ── exe に入れない物の検査 (`scripts/build.py`) ──


def _files(root: Path, *names: str) -> Path:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return root


def _toc(path: Path, *modules: str) -> Path:
    """PyInstaller が書くモジュールの一覧 `(pyz, [(名前, パス, 種別), ...])` を置く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [(m, f"C:\\site-packages\\{m}.py", "PYMODULE") for m in modules]
    path.write_text(repr(("PYZ-00.pyz", entries)), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "files, found",
    [
        (
            [
                "numpy/__init__.py",
                "numpy.libs/x.dll",
                "onnxruntime/capi/a.pyd",
                "pymupdf4llm/__init__.py",
                "pymupdf_layout-1.0.dist-info/METADATA",
            ],
            [
                "numpy",
                "numpy.libs",
                "onnxruntime",
                "pymupdf4llm",
                "pymupdf_layout-1.0.dist-info",
            ],
        ),
        # `pymupdf/layout` は PyMuPDF 本体の一部で、配布物の pymupdf-layout とは別の物
        (
            [
                "pymupdf/_mupdf.pyd",
                "pymupdf/mupdfcpp64.dll",
                "pymupdf/layout/__init__.py",
                "PIL/_imaging.pyd",
                "fontTools/__init__.py",
                "numpyish/readme.txt",
            ],
            [],
        ),
        (["lib/onnxruntime.dll", "lib/deeper/numpy/x.py"], ["lib/onnxruntime.dll"]),
    ],
    ids=["layout_stack", "allowed", "one_level_down"],
)
def test_find_forbidden_bundled(tmp_path, files, found):
    assert build.find_forbidden_bundled(_files(tmp_path, *files)) == found


@pytest.mark.parametrize(
    "files, found",
    [
        (
            [
                "pymupdf/_mupdf.pyd",
                "pymupdf/layout/layout_imf1.onnx",
                "pymupdf/mupdf-devel/include/mupdf/memento.h",
            ],
            ["pymupdf/layout", "pymupdf/mupdf-devel"],
        ),
        (["pymupdf/_mupdf.pyd", "pymupdf/mupdfcpp64.dll", "pymupdf/_extra.pyd"], []),
    ],
    ids=["layout_and_devel", "allowed"],
)
def test_find_forbidden_data(tmp_path, files, found):
    assert build.find_forbidden_data(_files(tmp_path, *files)) == found


def test_find_forbidden_pyz_modules(tmp_path):
    allowed = ["pymupdf", "pymupdf.table", "pymupdf4llmish", "PIL"]
    found = ["pymupdf.layout", "pymupdf.layout.x", "pymupdf4llm", "pymupdf4llm.helpers"]
    toc = _toc(tmp_path / "PYZ-00.toc", *allowed, *found)
    assert build.find_forbidden_pyz_modules(toc) == found


def test_spec_drops_what_the_build_check_forbids():
    spec = (_PROJECT / "packaging" / "pdftosvg.spec").read_text(encoding="utf-8")
    for name in ('"pymupdf/"', '"pymupdf4llm"', '"pymupdf.layout"'):
        assert name in spec


_CORE = "pymupdf/_mupdf.pyd"


@pytest.mark.parametrize(
    "files, modules, message",
    [
        ([_CORE], ["pymupdf", "pymupdf.table", "PIL"], None),
        ([], None, "ビルド成果物が見つかりません"),
        (["numpy/__init__.py"], ["pymupdf"], "numpy"),
        ([_CORE, "pymupdf/layout/a.onnx"], ["pymupdf"], "pymupdf/layout"),
        ([_CORE], ["pymupdf", "pymupdf4llm"], "pymupdf4llm"),
        ([_CORE], None, "PYZ の一覧が見つかりません"),
        ([_CORE], "not a toc", "PYZ の一覧を読めません"),
    ],
    ids=[
        "clean",
        "no_output",
        "forbidden_bundle",
        "forbidden_data",
        "forbidden_module",
        "toc_missing",
        "toc_unreadable",
    ],
)
def test_build_fails_unless_the_bundle_is_clean(
    monkeypatch, tmp_path, capsys, files, modules, message
):
    """`message` が None の行だけ成功し、ほかは理由を画面に出して失敗する。"""
    monkeypatch.setattr(build, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(build, "build_venv", lambda *a, **k: Path("py.exe"))
    done = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(build.subprocess, "run", lambda cmd, **kw: done)
    _files(tmp_path / "dist" / "PdfToSvg" / "_internal", *files)
    toc = tmp_path / "build" / "pdftosvg" / "PYZ-00.toc"
    if modules == "not a toc":
        toc.parent.mkdir(parents=True)
        toc.write_text(modules, encoding="utf-8")
    elif modules is not None:
        _toc(toc, *modules)

    assert build.main(["--no-pause"]) == (0 if message is None else 1)
    assert (message or "完成") in capsys.readouterr().out
