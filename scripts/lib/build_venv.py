#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共通ライブラリ: Python の隔離 venv の準備と依存の導入。

`graph-editor/scripts/build.py` / `pdftosvg/scripts/build.py` (exe ビルド用の `.venv-build`)
と `scripts/setup_dev.py` (開発用の `.venv`) から import して使う。venv の作成と pip の呼び出しを
ここへ集め、pip の入口と形式検査の位置を 1 か所に保つ。

依存は PyPI から導入する。requirements の形式検査は導入の前に必ず通す
(`assert_requirements_file`)。索引がネットワーク上にあるぶん、オプション行や直 URL 参照で
解決先を差し替えられないことの確認は省けない。

PyMuPDF だけは requirements に書かず、pin ファイル (`pdftosvg/pymupdf-pin.txt`) から
`--no-deps` で入れる (`install_pins`)。フル版 2.0 の依存 (pymupdf4llm・onnxruntime・numpy など)
を pdftosvg は使わず、入れると `import pymupdf` の時点で ONNX まで読み込むため。
`--no-deps` は requirements の行には書けない (行内のオプションは形式検査が拒否する) ので、
pip のコマンドラインに付ける。

使い方: `build_venv(project_dir, requirements_path, pin_path=..., clean=...)` が `.venv-build` を
用意して venv の Python を返す。setup_dev は `ensure_venv` → `install_requirements` →
`install_pins` を直接呼ぶ。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from check_requirements import assert_pin_file, assert_requirements_file  # noqa: E402

_PYTHON_VERSION = "3.13"


def resolve_python_launcher() -> list[str]:
    """venv の基になる Python 3.13 の起動のしかた。`py -3.13` (Windows ランチャ) を優先し、
    無ければ `python`。

    CI (ubuntu) には `py` ランチャが無いので `python` へ落ちる。どちらも 3.13 でなければ
    `RuntimeError`。別の版で作ると、開発機と exe の動きが変わる。
    """
    found = []
    for exe, base_args in (("py", [f"-{_PYTHON_VERSION}"]), ("python", [])):
        launcher = shutil.which(exe)
        if launcher is None:
            continue
        probe = subprocess.run(
            [launcher, *base_args, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        version = ((probe.stdout or "") + (probe.stderr or "")).strip()
        if probe.returncode == 0 and version.startswith(f"Python {_PYTHON_VERSION}."):
            return [launcher, *base_args]
        found.append(f"{exe} -> {version or '起動できません'}")
    detail = "、".join(found) or "Python が見つかりません"
    raise RuntimeError(
        f"Python {_PYTHON_VERSION} が必要です ({detail})。導入し PATH を通してください。"
    )


def venv_python_path(venv_dir: Path, *, windows: bool | None = None) -> Path:
    """venv の Python の場所。Windows は `Scripts/python.exe`、それ以外 (CI の Linux) は `bin/python`。"""
    if windows is None:
        windows = os.name == "nt"
    return (
        venv_dir / "Scripts" / "python.exe" if windows else venv_dir / "bin" / "python"
    )


def ensure_venv(venv_dir: Path, launcher: list[str], *, clean: bool) -> Path:
    """`venv_dir` に起動できる venv を用意して、その Python を返す。

    `clean` なら既存を消して作り直す。python が無い・起動しない venv は壊れているとみなして
    作り直す (存在チェックだけだと不完全な venv の上に `-m venv` を実行して失敗するため)。
    """
    venv_python = venv_python_path(venv_dir)
    if clean and venv_dir.is_dir():
        print(f"[setup] venv を作り直します ({venv_dir.name})...")
        shutil.rmtree(venv_dir)

    venv_ok = False
    if venv_python.is_file():
        probe = subprocess.run([str(venv_python), "--version"], capture_output=True)
        venv_ok = probe.returncode == 0
    if not venv_ok:
        if venv_dir.is_dir():
            print(
                f"[setup] 既存の venv ({venv_dir.name}) が不完全なため作り直します..."
            )
            shutil.rmtree(venv_dir)
        print(f"[setup] 隔離 venv ({venv_dir.name}) を作成中...")
        result = subprocess.run([*launcher, "-m", "venv", str(venv_dir)])
        if result.returncode != 0:
            raise RuntimeError(f"venv ({venv_dir.name}) の作成に失敗しました。")
    return venv_python


def install_requirements(venv_python: Path, requirements: Sequence[Path]) -> None:
    """各 requirements の形式検査を通してから、`-r` を並べた 1 回の pip で導入する。"""
    # 形式検査は **pip へ渡すすべての入口で行う** (検査が一部の入口にしか無いと、そこを
    # 迂回する経路が素通りする)。
    for req in requirements:
        assert_requirements_file(req)
    cmd = [str(venv_python), "-m", "pip", "install"]
    for req in requirements:
        cmd += ["-r", str(req)]
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise RuntimeError("依存のインストールに失敗しました。")


def install_pins(venv_python: Path, pins: Sequence[Path]) -> None:
    """各 pin ファイルを `assert_pin_file` に通し、ファイルごとに `pip install --no-deps -r` で入れる。"""
    for pin in pins:
        assert_pin_file(pin)
        result = subprocess.run(
            [str(venv_python), "-m", "pip", "install", "--no-deps", "-r", str(pin)]
        )
        if result.returncode != 0:
            raise RuntimeError(f"pin の導入に失敗しました: {pin}")


def is_isolated(
    venv_python: Path, requirements: Sequence[Path], pins: Sequence[Path]
) -> bool:
    """作った venv の中身が requirements と pin のとおりか (`venv_isolation.py`)。"""
    script = Path(__file__).resolve().parent / "venv_isolation.py"
    cmd = [str(venv_python), str(script)]
    cmd += ["--requirements", *map(str, requirements)]
    if pins:
        cmd += ["--pins", *map(str, pins)]
    return subprocess.run(cmd).returncode == 0


def build_venv(
    project_dir: Path,
    requirements_path: Path,
    *,
    pin_path: Path | None = None,
    clean: bool = False,
) -> Path:
    """ビルド専用の隔離 venv (`.venv-build`) を用意し、依存を install して venv の Python を返す。

    端末のグローバル Python には無関係なライブラリが多数入っており、そのままビルドすると
    PyInstaller が拾って exe に余計な依存が混入する。専用 venv は既定でシステムの
    site-packages を参照しないため、必要な依存だけのクリーンな環境でビルドでき肥大化を防ぐ。
    `pin_path` を渡すと、requirements の後に PyMuPDF を `--no-deps` で入れる。
    """
    launcher = resolve_python_launcher()
    venv_python = ensure_venv(project_dir / ".venv-build", launcher, clean=clean)

    print("=" * 44)
    print(" [1/2] 依存ライブラリをインストール (隔離 venv 内)")
    print("=" * 44)
    install_requirements(venv_python, [requirements_path])
    pins = [pin_path] if pin_path is not None else []
    install_pins(venv_python, pins)
    if not is_isolated(venv_python, [requirements_path], pins):
        raise RuntimeError(
            "ビルド用の環境に requirements と合わない物があります (上の [isolation] の行)。"
            "`build.bat clean` で作り直してください。"
        )
    return venv_python
