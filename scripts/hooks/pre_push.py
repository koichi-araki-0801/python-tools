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

次を順に実行し、1 つでも失敗したら以降を走らせず終了コードをそのまま返す。
  1. `check_comments.py`   コメントの書き方 (コミット時はステージ済みのファイルだけを見るので、ここで全部を見る)
  2. `local-only/hooks/`   手元だけの検査 (git 管理外。無ければ何もしない)
  3. `check_blocks.py`     JS の if / for / while の本体を波括弧で囲む規範
  4. `check_ruff.py`       会社の複製と同じ規則の ruff (書き方と整形)
  5. pytest                単体を全部、そのあと E2E。プロジェクトごとに、その venv の Python で回す
     (`pdftosvg` と `graph-editor` の `test/` には同じ名前のファイルがあるので、1 回にまとめない)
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


def _check_scripts(local_dir: Path = _LOCAL_CHECKS_DIR) -> list[Path]:
    """pytest の前に、この順で走らせる検査のスクリプト。

    `local_dir` は、リポジトリに載せない検査の置き場 (`test_` で始まるものは除く)。無ければ空。
    """
    local = sorted(p for p in local_dir.glob("*.py") if not p.name.startswith("test_"))
    return [CHECK_COMMENTS_SCRIPT, *local, CHECK_BLOCKS_SCRIPT, CHECK_RUFF_SCRIPT]


def _run(cmd: list[str], *, cwd: Path = _ROOT) -> int:
    """`cmd` を実行し、所要と終了コードを出力する。"""
    print(f"[pre-push] $ {' '.join(cmd)}")
    started = time.monotonic()
    code = subprocess.run(cmd, cwd=cwd).returncode
    print(f"[pre-push]   -> {time.monotonic() - started:.1f}s (exit {code})")
    return code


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
    commands = [[sys.executable, str(script)] for script in _check_scripts()]
    for name, extra in plan_steps(projects):
        python = dev_venv.venv_python(_ROOT, name)
        commands.append([str(python), "-m", "pytest", *extra])
    code = 0
    for cmd in commands:
        code = _run(cmd)
        if code != 0:
            break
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
