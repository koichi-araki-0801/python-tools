#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pre-push フック本体。check_comments と pytest 一式を順に実行する。

`scripts/hooks/pre-push`(sh シム。`git config core.hooksPath scripts/hooks` で有効化する)
から、リポジトリ直下の `.venv` の Python で起動される。`.venv` が無い・古いときは
setup-dev を案内して、どの段も走らせずに止まる。

次を順に実行し、1 つでも失敗したら以降を走らせず終了コードをそのまま返す。`pdf-to-svg` と
`graph-editor` の `test/` は
同名モジュール(`test_edge_launch.py` 等)を含むため、1 回の `pytest` 呼び出しへ
まとめない(import file mismatch。README の検証コマンドと同じ個別実行)。
  0. `python scripts/check_comments.py`(フルツリー。I-5: pre-commit フックは `--staged`
     でステージ済みファイルだけを見るため、`--no-verify`・`core.hooksPath` 未設定 clone・
     非 ASCII パスの quotepath 問題(I-1)のいずれでも素通りしうる。push 前に全ツリーを
     検査し直し、失敗したら pytest 一式は走らせない)
  0.5. `python scripts/check_canon_summary.py`(設計正典の要約の同期検査。`.claude/` は
     git 管理外で CI が見られないため、ここが唯一のゲート)
  0.7. `python scripts/check_blocks.py`(JS の if / for / while の本体を波括弧で囲む規範。
     Node の lint 基盤が無いので、構文木でなく字句で判定する)
  1. `pytest scripts`
  2. `pytest docs/_build`
  3. `pytest pdf-to-svg`
  4. `pytest graph-editor`
  5. `pytest pdf-to-svg -m e2e`
  6. `pytest graph-editor -m e2e`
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
CHECK_CANON_SUMMARY_SCRIPT = _ROOT / "scripts" / "check_canon_summary.py"
CHECK_BLOCKS_SCRIPT = _ROOT / "scripts" / "check_blocks.py"

# 実行順(README の個別検証コマンドと同じ並び)。要素は `python -m pytest` へ渡す追加引数。
PYTEST_STEPS: tuple[tuple[str, ...], ...] = (
    ("scripts",),
    ("docs/_build",),
    ("pdf-to-svg",),
    ("graph-editor",),
    ("pdf-to-svg", "-m", "e2e"),
    ("graph-editor", "-m", "e2e"),
)


_ZERO_SHA = "0" * 40
_GitRunner = Callable[[list[str]], subprocess.CompletedProcess]


def _git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def _diff_names(base: str, head: str, git: _GitRunner) -> list[str] | None:
    result = git(["diff", "--name-only", base, head])
    if result.returncode != 0:
        return None
    return [line for line in result.stdout.splitlines() if line.strip()]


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
        names = _diff_names(base, local_sha, git)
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


def run_pytest_steps(steps: list[tuple[str, tuple[str, ...]]], *, root: Path = _ROOT) -> int:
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


def run_check_canon_summary(*, cwd: Path = _ROOT) -> int:
    """`scripts/check_canon_summary.py` を実行する。

    `.claude/rules/design-canon-summary.md` は `paths` を持たない常駐ルールで、設計正典の抜粋。
    常駐するぶん、古くなったまま放置すると誤った前提で設計判断をすることになる。`.claude/` は
    git 管理外なので CI では検査できず、ここが唯一のゲートになる(要約が無い環境では検査自体が
    スキップされる)。
    """
    cmd = [sys.executable, str(CHECK_CANON_SUMMARY_SCRIPT)]
    print(f"[pre-push] $ {' '.join(cmd)}")
    started = time.monotonic()
    result = subprocess.run(cmd, cwd=cwd)
    elapsed = time.monotonic() - started
    print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
    return result.returncode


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


def run_pytest_suite(*, cwd: Path = _ROOT) -> int:
    """`PYTEST_STEPS` を順に実行する。各ステップの所要を出力し、失敗したら即座に返す。"""
    for extra in PYTEST_STEPS:
        cmd = [sys.executable, "-m", "pytest", *extra]
        print(f"[pre-push] $ {' '.join(cmd)}")
        started = time.monotonic()
        result = subprocess.run(cmd, cwd=cwd)
        elapsed = time.monotonic() - started
        print(f"[pre-push]   -> {elapsed:.1f}s (exit {result.returncode})")
        if result.returncode != 0:
            return result.returncode
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    # .venv が無い・古いまま検査やテストを走らせると、exe と違う PyMuPDF を見たまま通ってしまう。
    reason = dev_venv.check(_ROOT)
    if reason is not None:
        print(f"[pre-push] {reason}", file=sys.stderr)
        print(f"[pre-push] {dev_venv.setup_hint("root")}", file=sys.stderr)
        return 1

    started = time.monotonic()
    code = run_check_comments()
    if code == 0:
        code = run_check_canon_summary()
    if code == 0:
        code = run_check_blocks()
    if code == 0:
        code = run_pytest_suite()
    elapsed = time.monotonic() - started
    print(f"[pre-push] 検証一式 合計 {elapsed:.1f}s (exit {code})")
    if code != 0:
        print("[pre-push] 検証が失敗しました。上記を修正してから push してください。", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
