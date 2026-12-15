#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PdfToSvg の配布 exe を隔離 venv 内でビルドする。

共通ライブラリ `scripts/lib/build_venv.py` で隔離 venv (`.venv-build`) を用意し、
依存を install し、PyMuPDF を `pymupdf-pin.txt` から `--no-deps` で入れた後、PyInstaller で
`dist/PdfToSvg/PdfToSvg.exe` を生成する。venv 準備ロジックは graph-editor の同名スクリプトと
共通化してある。ビルド引数の実体は `packaging/pdftosvg.spec` 側が持ち、本スクリプトは
spec ファイルを渡すだけ。ビルドの後で `_internal` を見て、入れない依存 (`_FORBIDDEN_BUNDLE_RE`)
が同梱されていたら失敗にする。あわせて PYZ の一覧 (`build/pdftosvg/PYZ-00.toc`) を見て、spec の
excludes で外したモジュール (`_FORBIDDEN_PYZ_MODULES`) が入っていたら失敗にする。

作業ディレクトリはプロジェクトルート (`pdftosvg/`) へ固定して PyInstaller を呼ぶ
(`--distpath dist` / `--workpath build` の相対前提を保つため)。

使い方: `pdftosvg/.venv/Scripts/python.exe pdftosvg/scripts/build.py [clean] [--no-pause]`
(`build.bat` から `pdftosvg\\scripts\\build.bat [clean]` で呼ぶのが通常の入口)。
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
_WORKSPACE = PROJECT_DIR.parent
_REQUIREMENTS = PROJECT_DIR / "requirements.txt"
_PIN = PROJECT_DIR / "pymupdf-pin.txt"

sys.path.insert(0, str(_WORKSPACE / "scripts" / "lib"))
from build_venv import build_venv  # noqa: E402

# exe に入れない依存。PyMuPDF フル版の依存 (レイアウト解析の一式) で、`--no-deps` で入れていれば
# `.venv-build` に無いはずのもの。配布物の名前で見る (`pymupdf/layout` は wheel 本体の下位
# ディレクトリで、配布物の pymupdf_layout とは別物なので、ここでは禁じない)。
_FORBIDDEN_BUNDLE_RE = re.compile(
    r"^(onnxruntime|numpy|pymupdf4llm|pymupdf_layout)([-._]|$)", re.IGNORECASE
)

# PYZ に入れないモジュール。PyMuPDF フル版の wheel が同梱するが、依存が無く exe では使えない
# ので spec の excludes で外す。excludes が消えたときに気づけるよう、ビルドの後に PYZ で確かめる。
_FORBIDDEN_PYZ_MODULES = ("pymupdf4llm", "pymupdf.layout")

# `_internal` に入れない PyMuPDF のデータ (レイアウト解析の onnx モデルと C のヘッダ)。
# pyinstaller-hooks-contrib 2026.10 のフックが pymupdf の中のデータを全部入れるようになったため、
# spec で外す。外し忘れたときに気づけるよう、ビルドの後に確かめる。
_FORBIDDEN_DATA_DIRS = ("pymupdf/layout", "pymupdf/mupdf-devel")


def find_forbidden_pyz_modules(toc_path: Path) -> list[str]:
    """PYZ の一覧 `toc_path` から `_FORBIDDEN_PYZ_MODULES` とその下位モジュールを、名前の昇順で返す。

    一覧は PyInstaller が書く `(pyz のパス, [(モジュール名, ソースのパス, 種別), ...])` の repr。
    読めない、または形が違うときは `RuntimeError` (検査できないまま通さない)。
    """
    try:
        _pyz, entries = ast.literal_eval(toc_path.read_text(encoding="utf-8"))
        names = [entry[0] for entry in entries]
    except (OSError, ValueError, SyntaxError, TypeError, IndexError) as exc:
        raise RuntimeError(f"PYZ の一覧を読めません: {toc_path} ({exc})") from exc
    return sorted(
        name
        for name in names
        if any(name == m or name.startswith(m + ".") for m in _FORBIDDEN_PYZ_MODULES)
    )


def find_forbidden_bundled(internal_dir: Path) -> list[str]:
    """`internal_dir` 直下と 1 段下で `_FORBIDDEN_BUNDLE_RE` に当たる名前を、相対パスの昇順で返す。"""
    hits: list[str] = []
    for entry in internal_dir.iterdir():
        if _FORBIDDEN_BUNDLE_RE.match(entry.name):
            hits.append(entry.relative_to(internal_dir).as_posix())
        elif entry.is_dir():
            hits += [
                child.relative_to(internal_dir).as_posix()
                for child in entry.iterdir()
                if _FORBIDDEN_BUNDLE_RE.match(child.name)
            ]
    return sorted(hits)


def find_forbidden_data(internal_dir: Path) -> list[str]:
    """`internal_dir` にある `_FORBIDDEN_DATA_DIRS` を、相対パスの昇順で返す。"""
    return sorted(rel for rel in _FORBIDDEN_DATA_DIRS if (internal_dir / rel).exists())


def _pause(message: str = "続行するには Enter キーを押してください . . . ") -> None:
    # 旧 `build.bat` の `cmd /c pause` に相当。ダブルクリック起動でウィンドウが
    # 即閉じしないよう待つ。
    try:
        input(message)
    except EOFError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", default=None, help="`clean` を渡すと venv を作り直す"
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="完了/失敗時の一時停止を抑止する (CI・自動実行用)",
    )
    args = parser.parse_args(argv)

    try:
        venv_python = build_venv(
            PROJECT_DIR, _REQUIREMENTS, pin_path=_PIN, clean=(args.action == "clean")
        )

        print()
        print("=" * 44)
        print(" [2/2] exe をビルド (PyInstaller)")
        print("=" * 44)
        result = subprocess.run(
            [
                str(venv_python),
                "-m",
                "PyInstaller",
                "packaging/pdftosvg.spec",
                "--clean",
                "--noconfirm",
                "--distpath",
                "dist",
                "--workpath",
                "build",
            ],
            cwd=PROJECT_DIR,
        )
        if result.returncode != 0:
            raise RuntimeError("ビルドに失敗しました。")

        internal = PROJECT_DIR / "dist" / "PdfToSvg" / "_internal"
        if not internal.is_dir():
            raise RuntimeError(f"ビルド成果物が見つかりません: {internal}")
        forbidden = find_forbidden_bundled(internal)
        if forbidden:
            raise RuntimeError(
                f"exe に入れない依存が同梱されています: {', '.join(forbidden)} "
                "(PyMuPDF は pymupdf-pin.txt から --no-deps で入れる前提。build.bat clean で作り直してください)"
            )
        forbidden_data = find_forbidden_data(internal)
        if forbidden_data:
            raise RuntimeError(
                f"exe に入れない PyMuPDF のデータが同梱されています: {', '.join(forbidden_data)} "
                "(packaging/pdftosvg.spec で pymupdf/ のデータを外しているか確かめてください)"
            )
        toc = PROJECT_DIR / "build" / "pdftosvg" / "PYZ-00.toc"
        if not toc.is_file():
            raise RuntimeError(f"PYZ の一覧が見つかりません: {toc}")
        forbidden_modules = find_forbidden_pyz_modules(toc)
        if forbidden_modules:
            raise RuntimeError(
                f"exe に入れないモジュールが PYZ に入っています: {', '.join(forbidden_modules)} "
                "(packaging/pdftosvg.spec の excludes を確かめてください)"
            )

        print()
        print("=" * 44)
        print(" 完成: dist/PdfToSvg/PdfToSvg.exe")
        print("=" * 44)
    except Exception as exc:  # noqa: BLE001 - ダブルクリック起動時にエラーを画面へ出す
        print()
        print(f"[エラー] {exc}")
        if not args.no_pause:
            _pause()
        return 1

    if not args.no_pause:
        _pause()
    return 0


if __name__ == "__main__":
    sys.exit(main())
