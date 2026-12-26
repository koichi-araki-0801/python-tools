#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""開発用 venv の依存がそのプロジェクトの requirements どおりかを確かめる (分離の検査)。

`scripts/setup_dev.py` が venv を作り直したあと、その venv の Python で子プロセスとして起動する。
venv をプロジェクトごとに分けたのは、各プロジェクトが自分の requirements だけで動くことを
保証するためで、ここがその保証を機械で守る入口になる。2 つを確かめる。

  1. 余計なものが無い: 入っている配布物が、requirements と pin に書いた名前を起点に
     `Requires-Dist` をたどった閉包 (と pip・setuptools) に収まること。
  2. 足りないものが無い: `pip check` の出力が、pin で入れた配布物の行と問題が無いときの
     行を除いて空であること。PyMuPDF は pin から `--no-deps` で入れるので、`pip check` は必ず
     PyMuPDF の依存不足を出す。その行だけを除く (除く名前は pin ファイルから作り、決め打ち
     しない)。知らない形の行も問題として数える (見落としより止める側へ倒す)。

閉包をたどるとき、要求のマーカーはこの venv の環境で評価し、偽になる要求は捨てる。`extra` は
空として評価する (extra 付きの依存は入れていないため)。評価には venv に必ずある pip が同梱する
`packaging` を使う。pip 内部の API なので、import できないときは `extra` を含む要求だけを捨て、
それ以外は「入る」側に倒す (許す集合が広がるだけで、誤って止めることは無い)。

標準ライブラリ (と venv の pip) だけで書き、scripts の他モジュールを import しない (venv の
Python から単独で起動するため)。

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

try:
    from pip._vendor.packaging.markers import InvalidMarker as _InvalidMarker
    from pip._vendor.packaging.markers import Marker as _Marker
except ImportError:  # pip の内部構成が変わったとき。評価せずに入る側へ倒す (docstring)
    _Marker = None
    _InvalidMarker = ValueError

_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

# venv が自前で持つ配布物。requirements に書かなくても入っている。
_BASELINE = frozenset({"pip", "setuptools"})

# `pip check` が問題の無いときに出す行。
_PIP_CHECK_OK = "No broken requirements found."
# 依存が入っていないときの行の形。
_NOT_INSTALLED_RE = re.compile(r" requires .+, which is not installed")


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


def _marker_holds(marker: str) -> bool:
    """要求のマーカーがこの venv の環境で真か。評価できないときは真 (入る側) に倒す。"""
    marker = marker.strip()
    if not marker:
        return True
    if _Marker is None:
        return "extra" not in marker
    try:
        return _Marker(marker).evaluate({"extra": ""})
    except (_InvalidMarker, ValueError, KeyError):
        return "extra" not in marker


def _kept_requirements(requires: Sequence[str]) -> list[str]:
    """`Requires-Dist` の並びのうち、マーカーが真になる要求の名前 (正規化済み)。"""
    found = []
    for req in requires:
        spec, _, marker = req.partition(";")
        if not _marker_holds(marker):
            continue
        m = _NAME_RE.match(spec)
        if m:
            found.append(_normalize(m.group(1)))
    return found


def _requirements_of(name: str) -> list[str]:
    try:
        requires = importlib.metadata.requires(name) or []
    except importlib.metadata.PackageNotFoundError:
        return []
    return _kept_requirements(requires)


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
    """`pip check` の出力から、空行・問題が無いときの行・pin で入れた配布物の「依存が入って
    いない」行を除いた残り。

    問題の行の形 (「X requires Y, which is not installed.」「X has requirement Y, but you have Z.」
    「X is not supported on this platform」など) を列挙して拾うと、知らない形を見落とす。
    そこで除くものだけを決め、残りはすべて問題として数える。
    """
    lines = []
    for line in output.splitlines():
        if not line.strip() or line.strip() == _PIP_CHECK_OK:
            continue
        m = _NAME_RE.match(line)
        is_pinned = m is not None and _normalize(m.group(1)) in pinned
        if is_pinned and _NOT_INSTALLED_RE.search(line):
            continue
        lines.append(line.strip())
    return lines


def pip_check_problems(
    check: subprocess.CompletedProcess, pinned: set[str]
) -> list[str]:
    """`pip check` の結果から問題を取り出す。

    問題があると終了コードは 1 になる。それを説明する行が 1 つも無ければ `pip check` そのものが
    落ちているので、標準エラーを問題として返す。
    """
    problems = unexpected_pip_check_lines(check.stdout, pinned)
    if check.returncode == 0 or problems or check.stdout.strip():
        return problems
    reason = (check.stderr or "").strip()
    return [reason or f"pip check が終了コード {check.returncode} で終わりました"]


def _installed_names() -> set[str]:
    return {
        _normalize(d.metadata["Name"])
        for d in importlib.metadata.distributions()
        if d.metadata["Name"]
    }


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
    missing = pip_check_problems(check, pinned)

    for name in extras:
        print(
            f"[isolation] requirements に無い配布物が入っています: {name}",
            file=sys.stderr,
        )
    for line in missing:
        print(f"[isolation] 依存が足りません: {line}", file=sys.stderr)
    if extras or missing:
        return 1
    print("[isolation] ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
