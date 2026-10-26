#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""python-tools の開発環境セットアップ (`setup-dev.bat` から起動)。

行うこと:
  1. `py -3.13` と Microsoft Edge の存在確認 (どちらもこのリポの前提)。
  2. requirements の形式検査 (`check_requirements`)。
  3. requirements を PyPI から `pip` で導入する。対象は `REQUIREMENTS` の明示リスト
     (git の管理対象からは探さない。追加・移動時はこの一覧を更新する)。続けて `PINS` の
     pin ファイル (PyMuPDF) を `--no-deps` で入れる。
  4. docs の mermaid ランタイムを GitHub Releases から取得する (`fetch_docs_vendor`)。
     取得できなくても警告に留めて続行する — docs の HTML ビルドだけが要る依存で、
     未配置時は整形コード表示へフォールバックするため。
  5. `git config core.hooksPath scripts/hooks` (コメント規約検査の pre-commit フックを有効化)。
  6. 実行内容のサマリを表示する。

`--list-requirements` / `--list-pins` を付けた場合は上記を一切行わず、導入対象の
requirements / pin ファイルを 1 行 1 件で出力して終了する (CI が同じ一覧を参照するための入口)。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON_VERSION = "3.13"
HOOKS_PATH = "scripts/hooks"

# 導入対象の requirements (リポジトリルートからの相対パス)。git の管理対象から動的に
# 列挙せず、ここへ明示する。requirements を新設・移動したらこの一覧も更新する
# (更新漏れは `scripts/test_python_tools_scripts.py` の
# `test_requirements_constant_matches_files_in_repository` が落とす)。
REQUIREMENTS: tuple[str, ...] = (
    "docs/_build/requirements.txt",
    "graph-editor/dev-requirements.txt",
    "graph-editor/requirements.txt",
    "pdf-to-svg/dev-requirements.txt",
    "pdf-to-svg/requirements.txt",
)

# `pip install --no-deps -r` で入れる pin ファイル (リポジトリルートからの相対パス)。PyMuPDF
# だけをここで入れる (理由は `scripts/lib/build_venv.py` の docstring)。更新漏れは
# `test_pins_constant_matches_pin_files_in_repository` が落とす。
PINS: tuple[str, ...] = ("pdf-to-svg/pymupdf-pin.txt",)

# `setup-dev.bat` はスクリプト直接起動 (`py -3.13 "%~dp0scripts\setup_dev.py"`) のため
# `sys.path[0]` は既に `scripts/` になっているが、`pytest` 等の別経路からの import でも
# 同様に解決できるよう明示しておく。
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import build_venv  # noqa: E402
import fetch_docs_vendor  # noqa: E402
from check_requirements import assert_pin_file, assert_requirements_file  # noqa: E402


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    print(f"[setup] $ {' '.join(str(c) for c in cmd)}")
    return subprocess.run(cmd, check=True, cwd=ROOT, **kwargs)


# ── 1. 前提ツールの確認 ──
def resolve_python() -> list[str]:
    """`py -3.13` を解決する。無ければ中止する (このリポは Python 3.13 固定が前提)。"""
    launcher = shutil.which("py")
    if launcher is None:
        print(
            "[error] Python ランチャ `py` が見つかりません。Python 3.13 を導入し PATH を通してください。",
            file=sys.stderr,
        )
        sys.exit(1)
    probe = subprocess.run(
        [launcher, f"-{PYTHON_VERSION}", "--version"],
        capture_output=True,
        text=True,
        # `py --version` の出力は ASCII のみだが、`text=True` かつ `encoding` 未指定は
        # Windows既定ロケール依存で decode されるため、他の subprocess 呼び出しと同じ
        # 規約(UTF-8 固定)へ揃えておく(同一クラスの不具合の再発防止)。
        encoding="utf-8",
        errors="replace",
    )
    if probe.returncode != 0:
        print(
            f"[error] `py -{PYTHON_VERSION}` が起動しません。Python {PYTHON_VERSION} を導入してください。",
            file=sys.stderr,
        )
        sys.exit(1)
    version = (probe.stdout or probe.stderr).strip()
    print(f"[setup] Python: {version}")
    return [launcher, f"-{PYTHON_VERSION}"]


def check_edge() -> None:
    """pdf-to-svg / graph-editor は Edge シェル UI 前提のため、起動可否を先に確認する。"""
    program_files = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
    ]
    candidates = [Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe" for pf in program_files]
    found = any(c.is_file() for c in candidates) or shutil.which("msedge") is not None
    if not found:
        print(
            "[error] Microsoft Edge (msedge.exe) が見つかりません。pdf-to-svg / graph-editor は "
            "Edge シェル UI 前提のため、先に Edge を導入してください。",
            file=sys.stderr,
        )
        sys.exit(1)
    print("[setup] Edge: 検出しました")


# ── 2. requirements ──
def list_requirements() -> list[Path]:
    """導入対象の requirements を `REQUIREMENTS` (明示リスト) から解決する。

    列挙を git (`ls-files`) へ委ねない。導入対象が「作業コピーが git repo か」
    「そのファイルが追跡済みか」に左右されると、未追跡・未 clone の状態で対象が
    黙って減り、依存が欠けたまま「成功」で終わる。何を入れるかはリポジトリの
    決めごとなので、ソース上に書き出して固定する。

    リストと実体のずれ (移動・改名・新設) は 2 段で捕まえる。実行時はここで存在確認して
    止め、`scripts/test_python_tools_scripts.py` の
    `test_requirements_constant_matches_files_in_repository` がリポジトリ内の実在集合との
    一致を固定する (新設した requirements の登録漏れはテストが落とす)。
    """
    missing = [rel for rel in REQUIREMENTS if not (ROOT / rel).is_file()]
    if missing:
        raise RuntimeError(
            "REQUIREMENTS に列挙したファイルが見つかりません "
            f"(移動・改名したら scripts/setup_dev.py の一覧も更新してください): {', '.join(missing)}"
        )
    return [ROOT / rel for rel in REQUIREMENTS]


def list_pins() -> list[Path]:
    """導入対象の pin ファイルを `PINS` (明示リスト) から解決する。無いものがあれば止める。"""
    missing = [rel for rel in PINS if not (ROOT / rel).is_file()]
    if missing:
        raise RuntimeError(
            "PINS に列挙したファイルが見つかりません "
            f"(移動・改名したら scripts/setup_dev.py の一覧も更新してください): {', '.join(missing)}"
        )
    return [ROOT / rel for rel in PINS]


def check_requirements(requirements: list[Path]) -> None:
    """requirements ファイルが「名前 + バージョン指定子」だけで書かれているかを検査する。

    `--find-links` / 直 URL 参照 / ローカルパス等のオプション行が 1 行でも混入すると、
    pip の解決先そのものを差し替えられる。検査本体は `check_requirements.py` の
    `assert_requirements_file` に集約する(venv ビルド (`scripts/lib/build_venv.py`) 等の
    他の pip 入口と**同じ契約**(検査に落ちたら `RuntimeError` を送出する。`SystemExit` に
    しない理由は `assert_requirements_file` の docstring 参照)。呼び出し側 (`main`) が
    `RuntimeError` を捕捉して終了コード化する。
    """
    for req in requirements:
        assert_requirements_file(req)


# ── 3. セットアップ本体 ──
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list-requirements",
        action="store_true",
        help="導入対象の requirements を 1 行 1 件で出力して終了する (CI から使う)",
    )
    parser.add_argument(
        "--list-pins",
        action="store_true",
        help="--no-deps で入れる pin ファイルを 1 行 1 件で出力して終了する (CI から使う)",
    )
    return parser.parse_args(argv)


def _interpreter_path(py: list[str]) -> Path:
    """ランチャ (`py -3.13`) が起動する Python 本体のパス。`build_venv` の導入部品へ渡す。"""
    probe = subprocess.run(
        [*py, "-c", "import sys; print(sys.executable)"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return Path(probe.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # 列挙だけを求められた場合は、前提ツールの確認も導入も行わずに一覧を出して終える。
    # CI (`.github/workflows/ci.yml`) はこの出力で対象を受け取り、`REQUIREMENTS` を
    # 唯一の正として共有する (CI 側へパスを書き写すとリストが二重管理になる)。
    if args.list_requirements:
        for req in list_requirements():
            print(req.relative_to(ROOT).as_posix())
        return 0
    if args.list_pins:
        for pin in list_pins():
            print(pin.relative_to(ROOT).as_posix())
        return 0

    py = resolve_python()
    check_edge()

    requirements = list_requirements()
    if not requirements:
        print("[error] requirements.txt が 1 件も列挙されていません (REQUIREMENTS が空)。", file=sys.stderr)
        return 1

    pins = list_pins()
    check_requirements(requirements)
    for pin in pins:
        assert_pin_file(pin)
    interpreter = _interpreter_path(py)
    build_venv.install_requirements(interpreter, requirements)
    build_venv.install_pins(interpreter, pins)

    # docs の mermaid ランタイム。取得できなくてもセットアップは成功で終える。
    vendor_ok = fetch_docs_vendor.fetch()

    _run(["git", "config", "core.hooksPath", HOOKS_PATH])

    print()
    print("=" * 60)
    print(" python-tools 開発環境セットアップ完了")
    print("=" * 60)
    print(f"  Python       : {' '.join(py)}")
    print("  導入元       : PyPI (オンライン)")
    print(f"  requirements : {len(requirements)} 件")
    for req in requirements:
        print(f"    - {req.relative_to(ROOT).as_posix()}")
    print(f"  pin (--no-deps): {len(pins)} 件")
    for pin in pins:
        print(f"    - {pin.relative_to(ROOT).as_posix()}")
    print(f"  docs vendor  : {'配置済み' if vendor_ok else '未取得 (mermaid 図は整形コード表示)'}")
    print(f"  git hooksPath: {HOOKS_PATH} (pre-commit でコメント規約を検査)")
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        sys.exit(1)
