#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""python-tools の開発用 venv のセットアップ (各 `setup-dev.bat` から起動)。

開発とテストはプロジェクトごとの venv で走らせる。venv は 3 つで、どれに何を入れるかは
`scripts/lib/dev_projects.py` の表が正 (直下の `.venv` = scripts・docs/_build・フック、
`pdftosvg/.venv`、`graph-editor/.venv`)。フック・bat ランチャ・CI は、対象の venv が無い、
または古いと止まる。このスクリプトが venv を作る唯一の入口なので、自身は venv の外の Python
(`py -3.13`。py ランチャが無ければ PATH の `python`) から起動する。作ろうとしている venv の
Python から起動されたら止める (作り直しで自分自身を消すため)。

`--project <name>` で作る venv を選ぶ。省略時は root (直下の `.venv`)。各サブ dir の
`setup-dev.bat` は `--project <name>` を付けて呼ぶ。

行うこと:
  1. 基になる Python (`py -3.13`、無ければ `python`。CI では `python`) が 3.13 系であることを
     確かめる。Edge を使うプロジェクト (表の `needs_edge`) では Microsoft Edge の存在も確かめる
     (`--ci` で省く。CI では依存の導入後に Playwright で入れる)。
  2. そのプロジェクトの requirements と pin ファイルの形式検査 (`check_requirements`)。
  3. venv の stamp (`scripts/lib/dev_venv.py`) が今の requirements と一致していれば導入を
     省く。一致しない (または `--clean`) なら venv を消して作り直し、requirements を PyPI から
     入れ、続けて pin ファイル (PyMuPDF) を `--no-deps` で入れる。その venv の Python で分離の
     検査 (`scripts/lib/venv_isolation.py`) を流し、通ったら stamp を書く。上書きで入れ直さない
     のは、requirements から消した依存が残って「入っていないこと」のテストの前提が崩れるため。
     途中で失敗したら stamp を書かない (次回も必ずやり直しになる)。
  4. root のときだけ、docs の mermaid ランタイムを GitHub Releases から取得する
     (`fetch_docs_vendor`。`--ci` で省く)。取得できなくても警告に留めて続行する — docs の
     HTML ビルドだけが要る依存で、未配置時は整形コード表示へフォールバックするため。
  5. root のときだけ `git config core.hooksPath scripts/hooks` (`--ci` で省く)。
  6. 実行内容のサマリを表示する。

`--list-requirements` / `--list-pins` を付けた場合は上記を一切行わず、導入対象の
requirements / pin ファイルを 1 行 1 件で出力して終了する (CI が同じ一覧を参照するための入口)。
`--project` を付けなければ全プロジェクトの和を出す (CI の形式検査が全ファイルを見るため)。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import dev_projects  # noqa: E402

_PYTHON_VERSION = "3.13"
_HOOKS_PATH = "scripts/hooks"

# 導入対象の requirements (リポジトリルートからの相対パス)。git の管理対象から動的に
# 列挙せず、ここへ明示する。requirements を新設・移動したらこの一覧も更新する
# (更新漏れは `scripts/test_python_tools_scripts.py` の
# `test_requirements_constant_matches_files_in_repository` が落とす)。
REQUIREMENTS: tuple[str, ...] = dev_projects.all_requirements()

# `pip install --no-deps -r` で入れる pin ファイル (リポジトリルートからの相対パス)。PyMuPDF
# だけをここで入れる (理由は `scripts/lib/build_venv.py` の docstring)。更新漏れは
# `test_pins_constant_matches_pin_files_in_repository` が落とす。
PINS: tuple[str, ...] = dev_projects.all_pins()

# `setup-dev.bat` はスクリプト直接起動 (`%BASE_PY% "%~dp0scripts\setup_dev.py"`) のため
# `sys.path[0]` は既に `scripts/` になっているが、`pytest` 等の別経路からの import でも
# 同様に解決できるよう明示しておく。
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import build_venv  # noqa: E402
import dev_venv  # noqa: E402
import fetch_docs_vendor  # noqa: E402
from check_requirements import assert_pin_file, assert_requirements_file  # noqa: E402


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    print(f"[setup] $ {' '.join(str(c) for c in cmd)}")
    return subprocess.run(cmd, check=True, cwd=ROOT, **kwargs)


# ── 1. 前提ツールの確認 ──
def resolve_base_python() -> list[str]:
    """venv の基になる Python (`py -3.13`、無ければ `python`) を解決し、3.13 系であることを確かめる。"""
    launcher = build_venv.resolve_python_launcher()
    if launcher is None:
        raise RuntimeError(
            "Python が見つかりません。Python 3.13 を導入し PATH を通してください。"
        )
    probe = subprocess.run(
        [*launcher, "--version"],
        capture_output=True,
        text=True,
        # `--version` の出力は ASCII のみだが、`text=True` かつ `encoding` 未指定は Windows 既定
        # ロケール依存で decode されるため、他の subprocess 呼び出しと同じ規約 (UTF-8 固定) へ揃える。
        encoding="utf-8",
        errors="replace",
    )
    version = ((probe.stdout or "") + (probe.stderr or "")).strip()
    if probe.returncode != 0 or not version.startswith(f"Python {_PYTHON_VERSION}."):
        raise RuntimeError(
            f"Python {_PYTHON_VERSION} が必要です ({' '.join(launcher)} → {version or '起動できません'})。"
        )
    print(f"[setup] Python: {version}")
    return launcher


def _running_inside_dev_venv(project: str) -> bool:
    return Path(sys.prefix).resolve() == dev_venv.venv_dir(ROOT, project).resolve()


def check_edge() -> None:
    """pdftosvg / graph-editor は Edge シェル UI 前提のため、起動可否を先に確認する。"""
    program_files = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
    ]
    candidates = [
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        for pf in program_files
    ]
    found = any(c.is_file() for c in candidates) or shutil.which("msedge") is not None
    if not found:
        print(
            "[error] Microsoft Edge (msedge.exe) が見つかりません。pdftosvg / graph-editor は "
            "Edge シェル UI 前提のため、先に Edge を導入してください。",
            file=sys.stderr,
        )
        sys.exit(1)
    print("[setup] Edge: 検出しました")


# ── 2. requirements ──
def list_requirements(rels: tuple[str, ...] = REQUIREMENTS) -> list[Path]:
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
    missing = [rel for rel in rels if not (ROOT / rel).is_file()]
    if missing:
        raise RuntimeError(
            "REQUIREMENTS に列挙したファイルが見つかりません "
            f"(移動・改名したら scripts/lib/dev_projects.py の表も更新してください): {', '.join(missing)}"
        )
    return [ROOT / rel for rel in rels]


def _list_pins(rels: tuple[str, ...] = PINS) -> list[Path]:
    """導入対象の pin ファイルを `PINS` (明示リスト) から解決する。無いものがあれば止める。"""
    missing = [rel for rel in rels if not (ROOT / rel).is_file()]
    if missing:
        raise RuntimeError(
            "PINS に列挙したファイルが見つかりません "
            f"(移動・改名したら scripts/lib/dev_projects.py の表も更新してください): {', '.join(missing)}"
        )
    return [ROOT / rel for rel in rels]


def run_isolation_check(venv_python: Path, project: str) -> None:
    """作った venv の Python で分離の検査を流し、落ちたら `RuntimeError`。"""
    p = dev_projects.get(project)
    cmd = [
        str(venv_python),
        str(Path(__file__).resolve().parent / "lib" / "venv_isolation.py"),
    ]
    cmd += ["--requirements", *(str(ROOT / r) for r in p.requirements)]
    if p.pins:
        cmd += ["--pins", *(str(ROOT / pin) for pin in p.pins)]
    print(f"[setup] $ {' '.join(cmd)}")
    if subprocess.run(cmd, cwd=ROOT).returncode != 0:
        raise RuntimeError(
            f"{p.venv} の依存が requirements と一致しません (上の [isolation] の行を参照)。"
        )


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
    parser.add_argument(
        "--ci",
        action="store_true",
        help="CI 用。Edge の確認・docs vendor の取得・git hooksPath の設定を省く",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="requirements が変わっていなくても venv を作り直す",
    )
    parser.add_argument(
        "--project",
        choices=[p.name for p in dev_projects.PROJECTS],
        help="このプロジェクトの venv だけを作る (省略時は root = 直下の .venv)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # 列挙だけを求められた場合は、前提ツールの確認も導入も行わずに一覧を出して終える。
    # CI (`.github/workflows/ci.yml`) はこの出力で対象を受け取り、`REQUIREMENTS` を
    # 唯一の正として共有する (CI 側へパスを書き写すとリストが二重管理になる)。
    name = args.project or "root"
    project = dev_projects.get(name)
    req_rels = project.requirements
    pin_rels = project.pins

    if args.list_requirements:
        for req in list_requirements(
            REQUIREMENTS if args.project is None else req_rels
        ):
            print(req.relative_to(ROOT).as_posix())
        return 0
    if args.list_pins:
        for pin in _list_pins(PINS if args.project is None else pin_rels):
            print(pin.relative_to(ROOT).as_posix())
        return 0

    if _running_inside_dev_venv(name):
        print(
            f"[error] setup-dev を {project.venv} の Python から起動しています。作り直すと自分自身を"
            f"消すため、venv の外の Python から起動してください。{dev_venv.setup_hint(name)}",
            file=sys.stderr,
        )
        return 1

    base = resolve_base_python()
    if not args.ci and project.needs_edge:
        check_edge()

    requirements = list_requirements(req_rels)
    if not requirements:
        print(
            "[error] requirements.txt が 1 件も列挙されていません (REQUIREMENTS が空)。",
            file=sys.stderr,
        )
        return 1

    pins = _list_pins(pin_rels)
    check_requirements(requirements)
    for pin in pins:
        assert_pin_file(pin)

    venv_dir = dev_venv.venv_dir(ROOT, name)
    reason = None if args.clean else dev_venv.check(ROOT, name)
    if args.clean or reason is not None:
        if reason is not None:
            print(f"[setup] {project.venv} を作り直します: {reason}")
        dev_venv.clear_stamp(ROOT, name)
        venv_python = build_venv.ensure_venv(venv_dir, base, clean=True)
        build_venv.install_requirements(venv_python, requirements)
        build_venv.install_pins(venv_python, pins)
        run_isolation_check(venv_python, name)
        dev_venv.write_stamp(ROOT, name, files=req_rels + pin_rels)
        install_note = "作り直して PyPI から導入しました"
    else:
        install_note = "requirements が前回と同じため導入を省きました"

    # docs の mermaid ランタイム。取得できなくてもセットアップは成功で終える。
    root_duties = not args.ci and name == "root"
    vendor_ok = fetch_docs_vendor.fetch() if root_duties else None

    if root_duties:
        _run(["git", "config", "core.hooksPath", _HOOKS_PATH])

    print()
    print("=" * 60)
    print(" python-tools 開発環境セットアップ完了")
    print("=" * 60)
    print(f"  基の Python  : {' '.join(base)}")
    print(f"  venv         : {dev_venv.venv_python(ROOT, name)}")
    print(f"  導入         : {install_note}")
    print(f"  requirements : {len(requirements)} 件")
    for req in requirements:
        print(f"    - {req.relative_to(ROOT).as_posix()}")
    print(
        f"  pin          : {len(pins)} 件 (PyMuPDF は pymupdf-pin.txt から --no-deps で導入)"
    )
    for pin in pins:
        print(f"    - {pin.relative_to(ROOT).as_posix()}")
    if root_duties:
        print(
            f"  docs vendor  : {'配置済み' if vendor_ok else '未取得 (mermaid 図は整形コード表示)'}"
        )
        print(f"  git hooksPath: {_HOOKS_PATH} (pre-commit でコメント規約を検査)")
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        sys.exit(1)
