#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""開発用 venv の依存がそのプロジェクトの requirements どおりかを確かめる (分離の検査)。

`scripts/setup_dev.py` が venv を作り直したあと、その venv の Python で子プロセスとして起動する。
venv をプロジェクトごとに分けたのは、各プロジェクトが自分の requirements だけで動くことを
保証するためで、ここがその保証を機械で守る入口になる。2 つを確かめる。

  1. 余計なものが無い: 入っている配布物が、requirements と pin に書いた名前を起点に
     `Requires-Dist` をたどった閉包 (と pip・setuptools) に収まること。
  2. 足りないものが無い: `pip check` の出力が、pin で入れた配布物の行を除いて空であること。
     PyMuPDF は pin から `--no-deps` で入れるので、`pip check` は必ず PyMuPDF の依存不足を
     出す。その行だけを除く (除く名前は pin ファイルから作り、決め打ちしない)。

閉包をたどるとき、マーカーに `extra` を含む要求は捨て、それ以外のマーカーは評価せずに
「入る」側に倒す (許す集合が広がるだけで、余計なものの検出には害が無い。`packaging` に
頼らないため)。

標準ライブラリだけで書き、scripts の他モジュールを import しない (venv の Python から単独で
起動するため)。

使い方: `<venv の python> scripts/lib/venv_isolation.py --requirements <file>... [--pins <file>...]`
"""

from __future__ import annotations

import argparse
import importlib.metadata
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

# venv が自前で持つ配布物。requirements に書かなくても入っている。
_BASELINE = frozenset({"pip", "setuptools"})


def _normalize(name: str) -> str:
    # PEP 503 の正規化 (`check_requirements.normalize_name` と同じ規則)。
    return re.sub(r"[-_.]+", "-", name).lower()


def declared_names(files: Sequence[Path]) -> set[str]:
    """requirements / pin ファイルに書かれた配布物の名前 (正規化済み)。"""
    names: set[str] = set()
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("#"):
                continue
            m = _NAME_RE.match(line)
            if m:
                names.add(_normalize(m.group(1)))
    return names


def _requirements_of(name: str) -> list[str]:
    try:
        requires = importlib.metadata.requires(name) or []
    except importlib.metadata.PackageNotFoundError:
        return []
    found = []
    for req in requires:
        _, _, marker = req.partition(";")
        if "extra" in marker:
            continue
        m = _NAME_RE.match(req)
        if m:
            found.append(_normalize(m.group(1)))
    return found


def dependency_closure(names: set[str]) -> set[str]:
    """`names` から `Requires-Dist` をたどった閉包。入っていない配布物は含めるが、たどらない。"""
    seen: set[str] = set()
    stack = [_normalize(n) for n in names]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        stack.extend(_requirements_of(name))
    return seen


def extra_distributions(allowed: set[str], installed: set[str]) -> list[str]:
    return sorted(installed - allowed - _BASELINE)


def unexpected_pip_check_lines(output: str, pinned: set[str]) -> list[str]:
    """`pip check` の出力のうち依存の問題を述べた行から、pin で入れた配布物の行を除いた残り。

    問題の行は「X requires Y, which is not installed.」か「X has requirement Y, but you have Z.」の
    形。それ以外 (問題が無いときの「No broken requirements found.」など) は数えない。
    """
    lines = []
    for line in output.splitlines():
        if " requires " not in line and " has requirement " not in line:
            continue
        m = _NAME_RE.match(line)
        if m and _normalize(m.group(1)) in pinned:
            continue
        lines.append(line.strip())
    return lines


def _installed_names() -> set[str]:
    return {_normalize(d.metadata["Name"]) for d in importlib.metadata.distributions() if d.metadata["Name"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requirements", nargs="+", required=True, type=Path)
    parser.add_argument("--pins", nargs="*", default=[], type=Path)
    args = parser.parse_args(argv)
    # 既定のコンソール (cp932 等) では日本語の案内が化けるので UTF-8 に固定する。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    pinned = declared_names(args.pins)
    allowed = dependency_closure(declared_names(args.requirements) | pinned)
    extras = extra_distributions(allowed, _installed_names())

    check = subprocess.run(
        [sys.executable, "-m", "pip", "check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    missing = unexpected_pip_check_lines(check.stdout, pinned)

    for name in extras:
        print(f"[isolation] requirements に無い配布物が入っています: {name}", file=sys.stderr)
    for line in missing:
        print(f"[isolation] 依存が足りません: {line}", file=sys.stderr)
    if extras or missing:
        return 1
    print("[isolation] ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
