#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pre-push フック本体。check_comments と、push する変更に関係するプロジェクトの pytest を順に実行する。

`scripts/hooks/pre-push`(sh シム。`git config core.hooksPath scripts/hooks` で有効化する)
から、リポジトリ直下の `.venv` の Python で起動される。直下の `.venv` が無い・古いときは
setup-dev を案内して、どの段も走らせずに止まる。

開発用 venv はプロジェクトごとに分かれている (`scripts/lib/dev_projects.py` の表)。標準入力の
ref 行から push するコミットが変えたファイルを集め、表で検査するプロジェクトを決める (root は
常に対象。差分が分からないときと、手で直接起動して標準入力が空のときは全部)。対象のプロジェクトの
venv が無い・古いときは、そのプロジェクトの setup-dev.bat を案内して止まる。対象外の
プロジェクトは飛ばし、飛ばしたことを出力する。

次を順に実行し、1 つでも失敗したら以降を走らせず終了コードをそのまま返す。`pdftosvg` と
`graph-editor` の `test/` は
同名モジュール(`test_edge_launch.py` 等)を含むため、1 回の `pytest` 呼び出しへ
まとめない(import file mismatch。README の検証コマンドと同じ個別実行)。各 pytest の段は、
そのプロジェクトの venv の Python で回す。
  0. `python scripts/check_comments.py`(フルツリー。I-5: pre-commit フックは `--staged`
     でステージ済みファイルだけを見るため、`--no-verify`・`core.hooksPath` 未設定 clone・
     非 ASCII パスの quotepath 問題(I-1)のいずれでも素通りしうる。push 前に全ツリーを
     検査し直し、失敗したら pytest 一式は走らせない)
  0.5. `local-only/hooks/` の手元だけの検査 (git 管理外。置き場が無い端末では何もしない)
  0.7. `python scripts/check_blocks.py`(JS の if / for / while の本体を波括弧で囲む規範。
     Node の lint 基盤が無いので、構文木でなく字句で判定する)
  0.8. `python scripts/check_ruff.py`(会社の複製と同じ規則の ruff lint と format の検査。
     会社で初めて E402 や import の並び順の違反・未整形が見つかるのを防ぐ)
  1. `pytest scripts` / `pytest docs/_build` (直下の `.venv`。常に走る)
  2. `pytest pdftosvg` / `pytest graph-editor` (対象のときだけ)
  3. `pytest pdftosvg -m e2e` / `pytest graph-editor -m e2e` (対象のときだけ)
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import dev_projects  # noqa: E402
import dev_venv  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent.parent
CHECK_COMMENTS_SCRIPT = _ROOT / "scripts" / "check_comments.py"
# 手元だけで流す検査の置き場 (git 管理外)。`run_local_checks` の docstring を参照。
_LOCAL_CHECKS_DIR = _ROOT / "local-only" / "hooks"
CHECK_BLOCKS_SCRIPT = _ROOT / "scripts" / "check_blocks.py"
CHECK_RUFF_SCRIPT = _ROOT / "scripts" / "check_ruff.py"


_ZERO_SHA = "0" * 40
_GitRunner = Callable[[list[str]], subprocess.CompletedProcess]


def _git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def changed_files(stdin_text: str, *, git: _GitRunner = _git) -> list[str] | None:
    """push するコミットが変えたファイル。分からなければ `None` (全プロジェクトを検査する)。

    標準入力の 1 行は `<local ref> <local sha> <remote ref> <remote sha>`。
      - local sha が全 0: ブランチの削除。変えたファイルは無い。
      - remote sha が全 0: 新しいブランチ。`origin/main` との merge-base から比べ、取れなければ不明。
      - それ以外で `git diff` が失敗 (remote sha がローカルに無い、force push の後など): 不明。
    標準入力が空 (手で直接起動したとき) も不明として扱う。
    """
    lines = [line.split() for line in stdin_text.splitlines() if line.strip()]
    if not lines:
        return None

    files: list[str] = []
    for fields in lines:
        if len(fields) != 4:
            return None
        _, local_sha, _, remote_sha = fields
        if local_sha == _ZERO_SHA:
            continue
        base = remote_sha
        if remote_sha == _ZERO_SHA:
            mb = git(["merge-base", "origin/main", local_sha])
            if mb.returncode != 0 or not mb.stdout.strip():
                return None
            base = mb.stdout.strip()
        names = dev_projects.diff_names(base, local_sha, git=git)
        if names is None:
            return None
        files += [n for n in names if n not in files]
    return files


def plan_steps(projects: list[str]) -> list[tuple[str, tuple[str, ...]]]:
    """(プロジェクト名, pytest の引数) の列。対象の unit を表の順に全部、そのあと e2e を表の順に全部。"""
    chosen = [p for p in dev_projects.PROJECTS if p.name in projects]
    units = [(p.name, step) for p in chosen for step in p.unit_steps]
    e2es = [(p.name, step) for p in chosen for step in p.e2e_steps]
    return units + e2es


def run_pytest_steps(
    steps: list[tuple[str, tuple[str, ...]]], *, root: Path = _ROOT
) -> int:
    """各段をそのプロジェクトの venv の Python で回す。所要を出力し、失敗したら即座に返す。"""
    for name, extra in steps:
        cmd = [str(dev_venv.venv_python(root, name)), "-m", "pytest", *extra]
        print(f"[pre-push] $ {' '.join(cmd)}")
        started = time.monotonic()
        result = subprocess.run(cmd, cwd=root)
        elapsed = time.monotonic() - started
        print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
        if result.returncode != 0:
            return result.returncode
    return 0


def run_check_comments(*, cwd: Path = _ROOT) -> int:
    """`scripts/check_comments.py` をフルツリー(`--staged` 無し)で実行する(I-5)。

    pre-commit フック(`pre_commit.py`)は `--staged` でステージ済みファイルだけを見るため、
    `--no-verify`・`core.hooksPath` 未設定 clone・非 ASCII パスの quotepath 問題(I-1)の
    いずれでも素通りしうる。push 前に全ツリーを検査し直すことで、pre-commit 1 箇所だけが
    強制点という「常に緑のガード」化を避ける。
    """
    cmd = [sys.executable, str(CHECK_COMMENTS_SCRIPT)]
    print(f"[pre-push] $ {' '.join(cmd)}")
    started = time.monotonic()
    result = subprocess.run(cmd, cwd=cwd)
    elapsed = time.monotonic() - started
    print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
    return result.returncode


def run_local_checks(*, checks_dir: Path = _LOCAL_CHECKS_DIR, cwd: Path = _ROOT) -> int:
    """`checks_dir` 直下の `*.py` (`test_` で始まるものを除く) を名前順に 1 本ずつ実行する。

    リポジトリに載せない、その端末の作業環境に紐づく検査の口。リポジトリ側は置き場の場所と
    流し方だけを知り、中身は知らない。置き場が無ければ何もせず 0 を返す (clone した端末・CI)。
    1 本でも失敗したら残りは走らせず、その終了コードを返す。
    """
    if not checks_dir.is_dir():
        return 0
    scripts = sorted(
        p for p in checks_dir.glob("*.py") if not p.name.startswith("test_")
    )
    for script in scripts:
        cmd = [sys.executable, str(script)]
        print(f"[pre-push] $ {' '.join(cmd)}")
        started = time.monotonic()
        result = subprocess.run(cmd, cwd=cwd)
        elapsed = time.monotonic() - started
        print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
        if result.returncode != 0:
            return result.returncode
    return 0


def run_check_blocks(*, cwd: Path = _ROOT) -> int:
    """`scripts/check_blocks.py` を実行する。

    JS の制御構文の本体を波括弧で囲む規範を守らせる。本リポは Node の lint 基盤を持たないので、
    字句で判定する Python 製の検査をここで走らせる。
    """
    cmd = [sys.executable, str(CHECK_BLOCKS_SCRIPT)]
    print(f"[pre-push] $ {' '.join(cmd)}")
    started = time.monotonic()
    result = subprocess.run(cmd, cwd=cwd)
    elapsed = time.monotonic() - started
    print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
    return result.returncode


def run_check_ruff(*, cwd: Path = _ROOT) -> int:
    """`scripts/check_ruff.py` を実行する (会社の複製と同じ規則の ruff lint と format の検査)。"""
    cmd = [sys.executable, str(CHECK_RUFF_SCRIPT)]
    print(f"[pre-push] $ {' '.join(cmd)}")
    started = time.monotonic()
    result = subprocess.run(cmd, cwd=cwd)
    elapsed = time.monotonic() - started
    print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
    return result.returncode


def _target_venvs_ready(projects: list[str]) -> bool:
    for name in projects:
        reason = dev_venv.check(_ROOT, name)
        if reason is not None:
            print(f"[pre-push] {reason}", file=sys.stderr)
            print(f"[pre-push] {dev_venv.setup_hint(name)}", file=sys.stderr)
            return False
    return True


def main(stdin_text: str | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if stdin_text is None:
        stdin_text = sys.stdin.read()

    # 直下の .venv が無い・古いまま検査を走らせると、requirements と違う依存を見たまま通ってしまう。
    reason = dev_venv.check(_ROOT)
    if reason is not None:
        print(f"[pre-push] {reason}", file=sys.stderr)
        print(f"[pre-push] {dev_venv.setup_hint('root')}", file=sys.stderr)
        return 1

    projects = dev_projects.projects_for_changes(changed_files(stdin_text))
    for p in dev_projects.PROJECTS:
        if p.name not in projects:
            print(f"[pre-push] {p.name} は変更が無いので飛ばしました")
    # 検査を始める前に、対象の venv がそろっているかを確かめる (途中まで走ってから止まらない)。
    if not _target_venvs_ready(projects):
        return 1

    started = time.monotonic()
    code = run_check_comments()
    if code == 0:
        code = run_local_checks()
    if code == 0:
        code = run_check_blocks()
    if code == 0:
        code = run_check_ruff()
    if code == 0:
        code = run_pytest_steps(plan_steps(projects))
    elapsed = time.monotonic() - started
    print(f"[pre-push] 検証一式 合計 {elapsed:.1f}s (exit {code})")
    if code != 0:
        print(
            "[pre-push] 検証が失敗しました。上記を修正してから push してください。",
            file=sys.stderr,
        )
    return code


if __name__ == "__main__":
    sys.exit(main())
