#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""開発用 `.venv` (リポジトリ直下) の場所と鮮度の判定。

開発とテストは、グローバルの `py -3.13` ではなくリポジトリ直下の `.venv` で走らせる。
PyMuPDF は exe と同じく `--no-deps` で入れる (`scripts/lib/build_venv.py` の docstring) ので、
テストが exe と違う PyMuPDF を見ないようにするためである。

鮮度は stamp (`.venv/python-tools-setup.json`) で判定する。`scripts/setup_dev.py` が導入に
すべて成功したあとで、`REQUIREMENTS` と `PINS` の各ファイルのダイジェストを書く。フック・
bat ランチャ・CI は `check` (CLI は `--check`) で突き合わせ、ずれていれば setup-dev の
やり直しを求めて止まる。stamp を `.venv` の中に置くので、`.venv` を消せば stamp も消える。

ダイジェストはファイルの生バイトではなく、コメント行と空行・行内コメント・前後の空白を
除いた行を並べ替えてから取る。コメントや改行コード、行の順序だけを直したときに `.venv` の
作り直しを求めないため (行の順序は pip の解決に効かない。版を変えれば必ず変わる)。

標準ライブラリと `build_venv` だけを使い、`.venv` の外の Python からでも import できる。

使い方: `.venv\\Scripts\\python.exe scripts\\lib\\dev_venv.py --check`
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_venv  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
VENV_DIRNAME = ".venv"
STAMP_NAME = "python-tools-setup.json"
SETUP_HINT = "リポジトリ直下で setup-dev.bat を実行してください（作り直すときは setup-dev.bat --clean）。"


def venv_python(root: Path) -> Path:
    return build_venv.venv_python_path(root / VENV_DIRNAME)


def _tracked_files() -> tuple[str, ...]:
    """stamp が見張るファイル (`setup_dev.REQUIREMENTS + setup_dev.PINS`)。一覧の正は setup_dev。"""
    # setup_dev が dev_venv を import するので、モジュールの先頭で import すると循環する。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import setup_dev

    return setup_dev.REQUIREMENTS + setup_dev.PINS


def _normalized_lines(text: str) -> list[str]:
    """pip が無視するもの (空行・コメント行・行内コメント・前後の空白) を除いた行の列。"""
    lines: list[str] = []
    for line in text.splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        # 行内コメントの規則は `check_requirements.is_offline_requirement_line` と同じ。
        t = re.sub(r"\s+#.*$", "", t).strip()
        if t:
            lines.append(t)
    return lines


def requirements_digest(root: Path, files: Sequence[str] | None = None) -> dict[str, str]:
    """相対パス → 正規化して並べ替えた行の SHA256。無いファイルは `"missing"`。"""
    digest: dict[str, str] = {}
    for rel in files if files is not None else _tracked_files():
        path = root / rel
        if not path.is_file():
            digest[rel] = "missing"
            continue
        body = "\n".join(sorted(_normalized_lines(path.read_text(encoding="utf-8"))))
        digest[rel] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return digest


def _stamp_path(root: Path) -> Path:
    return root / VENV_DIRNAME / STAMP_NAME


def write_stamp(root: Path) -> None:
    data = {"files": requirements_digest(root)}
    _stamp_path(root).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def clear_stamp(root: Path) -> None:
    """stamp を消す (無ければ何もしない)。`.venv` の作り直しを始める前に呼ぶ。

    `shutil.rmtree` は底から消すので、使用中の `Scripts/python.exe` で止まると `.venv` 直下の
    stamp が残り、site-packages の無い半端な `.venv` が「新しい」と判定されてしまう。
    """
    _stamp_path(root).unlink(missing_ok=True)


def check(root: Path) -> str | None:
    """`.venv` が使える状態なら `None`、使えなければ理由の 1 行を返す。"""
    py = venv_python(root)
    if not py.is_file():
        return f".venv の Python が見つかりません ({py})。"
    stamp = _stamp_path(root)
    if not stamp.is_file():
        return f"setup-dev の記録 ({stamp.name}) がありません（setup-dev が最後まで終わっていません）。"
    try:
        recorded = json.loads(stamp.read_text(encoding="utf-8"))["files"]
        if not isinstance(recorded, dict):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return f"setup-dev の記録 ({stamp.name}) を読めません。"
    current = requirements_digest(root)
    changed = sorted(k for k in set(current) | set(recorded) if current.get(k) != recorded.get(k))
    if changed:
        return f"setup-dev のあとで requirements が変わりました: {', '.join(changed)}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", required=True, help=".venv の鮮度を検査する")
    parser.parse_args(argv)
    reason = check(ROOT)
    if reason is not None:
        print(f"[venv] {reason}", file=sys.stderr)
        print(f"[venv] {SETUP_HINT}", file=sys.stderr)
        return 1
    print("[venv] ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
