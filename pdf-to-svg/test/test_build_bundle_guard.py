"""exe に入れない依存 (フル版 PyMuPDF の依存) が同梱されていたらビルドを失敗にする検査。

PyMuPDF は `--no-deps` で入れる前提 (`scripts/lib/build_venv.py` の docstring)。誰かが
`.venv-build` へ依存ごと入れると、exe が約 66 MB 太り、起動のたびに ONNX まで読み込む。
`pdf-to-svg/scripts/build.py` が PyInstaller の後に `_internal` を見て止める。
"""

import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR / "scripts"))

import build  # noqa: E402


def _tree(root, *rels):
    for r in rels:
        p = root / r
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
    return root


def test_find_forbidden_bundled_reports_layout_stack(tmp_path):
    root = _tree(
        tmp_path,
        "numpy/__init__.py",
        "numpy.libs/x.dll",
        "onnxruntime/capi/a.pyd",
        "pymupdf4llm/__init__.py",
        "pymupdf_layout-1.0.dist-info/METADATA",
    )
    assert build.find_forbidden_bundled(root) == sorted(
        ["numpy", "numpy.libs", "onnxruntime", "pymupdf4llm", "pymupdf_layout-1.0.dist-info"]
    )


def test_find_forbidden_bundled_allows_pymupdf_core(tmp_path):
    # pymupdf/layout は wheel 本体に含まれる (配布物の pymupdf-layout とは別) ので禁じない。
    root = _tree(
        tmp_path,
        "pymupdf/_mupdf.pyd",
        "pymupdf/mupdfcpp64.dll",
        "pymupdf/layout/__init__.py",
        "PIL/_imaging.pyd",
        "fontTools/__init__.py",
        "numpyish/readme.txt",
    )
    assert build.find_forbidden_bundled(root) == []


def test_find_forbidden_bundled_checks_one_level_down(tmp_path):
    root = _tree(tmp_path, "lib/onnxruntime.dll", "lib/deeper/numpy/x.py")
    assert build.find_forbidden_bundled(root) == ["lib/onnxruntime.dll"]


def test_main_fails_build_when_forbidden_bundled(monkeypatch, tmp_path, capsys):
    import subprocess

    monkeypatch.setattr(build, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(build, "build_venv", lambda *a, **k: Path("py.exe"))
    monkeypatch.setattr(build.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0))
    _tree(tmp_path, "dist/PdfToSvg/_internal/numpy/__init__.py")
    assert build.main(["--no-pause"]) == 1
    assert "numpy" in capsys.readouterr().out


def test_main_passes_when_bundle_is_clean(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setattr(build, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(build, "build_venv", lambda *a, **k: Path("py.exe"))
    monkeypatch.setattr(build.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0))
    _tree(tmp_path, "dist/PdfToSvg/_internal/pymupdf/_mupdf.pyd")
    assert build.main(["--no-pause"]) == 0


def test_main_reports_missing_bundle_dir(monkeypatch, tmp_path, capsys):
    import subprocess

    monkeypatch.setattr(build, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(build, "build_venv", lambda *a, **k: Path("py.exe"))
    monkeypatch.setattr(build.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0))
    assert build.main(["--no-pause"]) == 1
    assert "ビルド成果物が見つかりません" in capsys.readouterr().out
