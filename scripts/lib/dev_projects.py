#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""開発用 venv のプロジェクト表と、変更ファイルから検査の対象を決める判定。

開発用 venv はプロジェクトごとに分かれている (直下の `.venv` = scripts と docs/_build、
`pdftosvg/.venv`、`graph-editor/.venv`)。setup・鮮度の stamp・pre-push・CI は、どの venv に
何を入れ、どのテストを回し、どの変更でそのプロジェクトを検査するかを、すべてこの表から引く
(2 か所に書き写すとずれるため)。

表の列:
  venv          venv のディレクトリ (リポジトリ直下からの POSIX 相対。以下同じ)
  requirements  依存ごと入れる requirements ファイル
  pins          依存を入れずに (`--no-deps`) 入れる pin ファイル (PyMuPDF)
  unit_steps    既定収集の pytest の段 (`python -m pytest` へ渡す引数)
  e2e_steps     `-m e2e` の段
  triggers      このパスに触れたらこのプロジェクトを検査する。`/` で終わるものはディレクトリの
                前方一致、それ以外はファイルの完全一致
  needs_edge    setup で Microsoft Edge の存在を確かめるか
  setup_bat     venv を作る bat (案内の文言に使う)

判定は「走らせすぎ」の側に倒す。共有パス (`_SHARED`) と、どの表にも載らないパスに触れたら全部を
検査し、差分が分からないとき (`None`) も全部を検査する。root は常に検査する (軽く、直下の
`.venv` はフックのために常にあるため)。例外は python-tools の外のフォルダ (`OWN_DIRS` に無い
最上位のフォルダ) で、会社の複製に同居する別のツールの置き場なので、そこだけの変更では root
しか検査しない (python-tools のテストはそこを読まない)。

例 (変更ファイル -> 対象):

    graph-editor/resources/web/lib/x.js   -> root, graph-editor
    graph-editor/app.py                   -> root, pdftosvg, graph-editor
    docs/_build/md2html.py                -> root, pdftosvg
    README.md                             -> root
    scripts/lib/build_venv.py             -> root, pdftosvg, graph-editor (共有)
    LICENSE                               -> root, pdftosvg, graph-editor (表に無い)
    Jinja2/create_report.py               -> root (python-tools の外のフォルダ)

標準ライブラリだけで書く (CI の素の `python`、setup の venv の外の Python からも import するため)。

使い方 (CI): `python scripts/lib/dev_projects.py --base <sha> --head <sha>` または `--all`。
対象プロジェクト名の JSON 配列を 1 行で出す。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class _Project:
    name: str
    venv: str
    requirements: tuple[str, ...]
    pins: tuple[str, ...]
    unit_steps: tuple[tuple[str, ...], ...]
    e2e_steps: tuple[tuple[str, ...], ...]
    triggers: tuple[str, ...]
    needs_edge: bool
    setup_bat: str


# 表の順は検査の順でもある (pre-push は unit をこの順に全部回してから e2e を回す)。
PROJECTS: tuple[_Project, ...] = (
    _Project(
        name="root",
        venv=".venv",
        requirements=("scripts/requirements.txt", "docs/_build/requirements.txt"),
        pins=(),
        unit_steps=(("scripts",), ("docs/_build",)),
        e2e_steps=(),
        triggers=(),
        needs_edge=False,
        setup_bat="setup-dev.bat",
    ),
    _Project(
        name="pdftosvg",
        venv="pdftosvg/.venv",
        requirements=("pdftosvg/requirements.txt", "pdftosvg/dev-requirements.txt"),
        pins=("pdftosvg/pymupdf-pin.txt",),
        unit_steps=(("pdftosvg",),),
        e2e_steps=(("pdftosvg", "-m", "e2e"),),
        # graph-editor の 3 ファイルは pdftosvg の drift テスト
        # (`test_parallel_impl_drift.py` の `GRAPH_EDITOR_FILES_READ`) が読むもの。
        triggers=(
            "pdftosvg/",
            "docs/pdftosvg/",
            "docs/_build/",
            "graph-editor/app.py",
            "graph-editor/resources/web/js/utils.js",
            "graph-editor/resources/web/js/ping-worker.js",
        ),
        needs_edge=True,
        setup_bat="pdftosvg/setup-dev.bat",
    ),
    _Project(
        name="graph-editor",
        venv="graph-editor/.venv",
        requirements=(
            "graph-editor/requirements.txt",
            "graph-editor/dev-requirements.txt",
        ),
        pins=(),
        unit_steps=(("graph-editor",),),
        e2e_steps=(("graph-editor", "-m", "e2e"),),
        triggers=("graph-editor/", "docs/graph-editor/"),
        needs_edge=True,
        setup_bat="graph-editor/setup-dev.bat",
    ),
)

# 触れたら全プロジェクトを検査するパス。
_SHARED: tuple[str, ...] = (
    "scripts/",
    ".github/",
    "setup-dev.bat",
    ".gitignore",
    ".gitattributes",
)

# 触れても root だけを検査する直下のファイル (どのプロジェクトのテストも読まない)。
_ROOT_ONLY: tuple[str, ...] = ("README.md",)

# python-tools が持つ最上位のフォルダ。会社の複製にはこの外のフォルダ (別のツール) が同居し、
# リポジトリ全体を見る検査はこの一覧と直下のファイルだけを対象にする。最上位のフォルダを
# 増やしたらここへ足す。`scripts/check_comments.py` の `own_dirs` は同じ値の書き写し
# (一致はテストが見る)。
OWN_DIRS: tuple[str, ...] = (".github", "docs", "graph-editor", "pdftosvg", "scripts")

_ZERO_SHA = "0" * 40


def get(name: str) -> _Project:
    for project in PROJECTS:
        if project.name == name:
            return project
    raise KeyError(name)


def all_requirements() -> tuple[str, ...]:
    return tuple(r for p in PROJECTS for r in p.requirements)


def all_pins() -> tuple[str, ...]:
    return tuple(pin for p in PROJECTS for pin in p.pins)


def _matches(path: str, pattern: str) -> bool:
    if pattern.endswith("/"):
        return path.startswith(pattern)
    return path == pattern


def _normalize(path: str) -> str:
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def is_own_path(path: str) -> bool:
    """`path` (リポジトリ直下からの相対) が python-tools のものか。直下のファイルは python-tools のもの。"""
    parts = _normalize(path).split("/")
    return len(parts) == 1 or parts[0] in OWN_DIRS


def projects_for_changes(paths: Iterable[str] | None) -> list[str]:
    """変更ファイルから検査するプロジェクト名を表の順で返す。`None` (差分不明) は全部。"""
    every = [p.name for p in PROJECTS]
    if paths is None:
        return every

    targets = {"root"}
    for raw in paths:
        path = _normalize(raw)
        if any(_matches(path, s) for s in _SHARED):
            return every
        if path in _ROOT_ONLY or not is_own_path(path):
            continue
        hit = {p.name for p in PROJECTS if any(_matches(path, t) for t in p.triggers)}
        if not hit:
            return every  # 表に無いパスは見落としより走らせすぎを選ぶ
        targets |= hit
    return [name for name in every if name in targets]


def run_git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def diff_names(base: str, head: str, *, git=run_git) -> list[str] | None:
    """`base` から `head` までに変わったファイル (リポジトリ直下からの相対)。失敗したら `None`。

    pre-push と CI の判定が同じ差分を見るよう、git の呼び方はここ 1 か所に置く。
      - `core.quotepath=off`: 既定では日本語のパスが `"docs/.../\\350..."` と引用されて表に当たらない。
      - `--no-renames`: 移動を見つけると `--name-only` は移動先しか出さず、移動元のプロジェクトを飛ばす。
      - `-z`: 区切りを NUL にし、パスの中の文字に左右されない。
    """
    result = git(
        [
            "-c",
            "core.quotepath=off",
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            base,
            head,
        ]
    )
    if result.returncode != 0:
        return None
    return [name for name in result.stdout.split("\0") if name]


def _changed_between(base: str, head: str) -> list[str] | None:
    if not base or base == _ZERO_SHA:
        return None
    return diff_names(base, head)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--all", action="store_true", help="差分を見ずに全プロジェクトを対象にする"
    )
    parser.add_argument(
        "--base", default="", help="比べる元のコミット (空・全 0 なら全部)"
    )
    parser.add_argument("--head", default="HEAD", help="比べる先のコミット")
    args = parser.parse_args(argv)

    changed = None if args.all else _changed_between(args.base, args.head)
    print(json.dumps(projects_for_changes(changed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
