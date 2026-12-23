#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""開発用 venv (プロジェクトごと) の場所と鮮度の判定。

開発とテストは、グローバルの Python ではなく各プロジェクトの venv で走らせる。venv の場所と
見張る requirements は `dev_projects.py` の表から引く (直下の `.venv` = root、
`pdftosvg/.venv`、`graph-editor/.venv`)。
PyMuPDF は exe と同じく `--no-deps` で入れる (`scripts/lib/build_venv.py` の docstring) ので、
テストが exe と違う PyMuPDF を見ないようにするためである。

鮮度は venv ごとの stamp (`<venv>/python-tools-setup.json`) で判定する。`scripts/setup_dev.py` が
導入にすべて成功したあとで、そのプロジェクトの requirements と pin のダイジェストを書く。
比べるのも自分のファイルだけで、stamp にほかのキーがあっても無視する。フック・
bat ランチャ・CI は `check` (CLI は `--check`) で突き合わせ、ずれていれば setup-dev の
やり直しを求めて止まる。stamp を `.venv` の中に置くので、`.venv` を消せば stamp も消える。

ダイジェストはファイルの生バイトではなく、コメント行と空行・行内コメント・前後の空白を
除いた行を並べ替えてから取る。コメントや改行コード、行の順序だけを直したときに `.venv` の
作り直しを求めないため (行の順序は pip の解決に効かない。版を変えれば必ず変わる)。

標準ライブラリと `build_venv` だけを使い、`.venv` の外の Python からでも import できる。

使い方: `.venv\\Scripts\\python.exe scripts\\lib\\dev_venv.py --check [--project NAME]`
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
import dev_projects  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
STAMP_NAME = "python-tools-setup.json"


def venv_dir(root: Path, project: str = "root") -> Path:
    return root / dev_projects.get(project).venv


def venv_python(root: Path, project: str = "root") -> Path:
    return build_venv.venv_python_path(venv_dir(root, project))


def setup_hint(project: str) -> str:
    """venv が無い・古いときの案内。そのプロジェクトの setup-dev.bat を名指しする。"""
    if project == "root":
        return "リポジトリ直下で setup-dev.bat を実行してください（作り直すときは setup-dev.bat --clean）。"
    bat = dev_projects.get(project).setup_bat.replace("/", "\\")
    return f"{bat} を実行してください（作り直すときは --clean）。"


def hook_ready(hook: str) -> bool:
    """フックの始めに呼ぶ。直下の `.venv` が使えるか。無い・古いなら案内を出して False を返す。

    古いまま検査やテストを走らせると、requirements と違う依存を見たまま通ってしまう。日本語の
    案内が既定のコンソール (cp932 など) で落ちないよう、出力も UTF-8 にする。
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    return venv_ready(hook, "root")


def venv_ready(hook: str, project: str) -> bool:
    reason = check(ROOT, project)
    if reason is not None:
        print(f"[{hook}] {reason}", file=sys.stderr)
        print(f"[{hook}] {setup_hint(project)}", file=sys.stderr)
    return reason is None


def _project_files(project: str) -> tuple[str, ...]:
    p = dev_projects.get(project)
    return p.requirements + p.pins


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


def _requirements_digest(
    root: Path, files: Sequence[str] | None = None
) -> dict[str, str]:
    """相対パス → 正規化して並べ替えた行の SHA256。無いファイルは `"missing"`。"""
    digest: dict[str, str] = {}
    for rel in (
        files
        if files is not None
        else dev_projects.all_requirements() + dev_projects.all_pins()
    ):
        path = root / rel
        if not path.is_file():
            digest[rel] = "missing"
            continue
        body = "\n".join(sorted(_normalized_lines(path.read_text(encoding="utf-8"))))
        digest[rel] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return digest


def _stamp_path(root: Path, project: str) -> Path:
    return venv_dir(root, project) / STAMP_NAME


def write_stamp(
    root: Path, project: str = "root", files: Sequence[str] | None = None
) -> None:
    """stamp を書く。`files` を省くとそのプロジェクトの requirements と pin。"""
    tracked = files if files is not None else _project_files(project)
    data = {"files": _requirements_digest(root, tracked)}
    _stamp_path(root, project).write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def clear_stamp(root: Path, project: str = "root") -> None:
    """stamp を消す (無ければ何もしない)。`.venv` の作り直しを始める前に呼ぶ。

    `shutil.rmtree` は底から消すので、使用中の `Scripts/python.exe` で止まると `.venv` 直下の
    stamp が残り、site-packages の無い半端な `.venv` が「新しい」と判定されてしまう。
    """
    _stamp_path(root, project).unlink(missing_ok=True)


def check(root: Path, project: str = "root") -> str | None:
    """venv が使える状態なら `None`、使えなければ理由の 1 行を返す。

    比べるのはそのプロジェクトの requirements と pin だけ。stamp にほかのキーがあっても無視する
    (全部入りだった頃の直下 `.venv` の stamp でも、root の分が一致すれば新しいと判定する)。
    """
    py = venv_python(root, project)
    if not py.is_file():
        return f"{dev_projects.get(project).venv} の Python が見つかりません ({py})。"
    stamp = _stamp_path(root, project)
    if not stamp.is_file():
        return f"setup-dev の記録 ({stamp.name}) がありません（setup-dev が最後まで終わっていません）。"
    try:
        recorded = json.loads(stamp.read_text(encoding="utf-8"))["files"]
        if not isinstance(recorded, dict):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return f"setup-dev の記録 ({stamp.name}) を読めません。"
    current = _requirements_digest(root, _project_files(project))
    changed = sorted(k for k in current if current[k] != recorded.get(k))
    if changed:
        return f"setup-dev のあとで requirements が変わりました: {', '.join(changed)}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", required=True, help="venv の鮮度を検査する"
    )
    parser.add_argument(
        "--project",
        default="root",
        choices=[p.name for p in dev_projects.PROJECTS],
        help="対象のプロジェクト",
    )
    args = parser.parse_args(argv)
    reason = check(ROOT, args.project)
    if reason is not None:
        print(f"[venv] {reason}", file=sys.stderr)
        print(f"[venv] {setup_hint(args.project)}", file=sys.stderr)
        return 1
    print("[venv] ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
