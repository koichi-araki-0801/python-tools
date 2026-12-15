"""ruff の lint を、会社 PC の複製で流している設定と同じ規則で掛ける検査。

会社の複製では python-tools の親フォルダに ruff.toml があり、親フォルダで ``ruff check .`` を
流している。手元にその検査が無いと、E402 や import の並び順 (I001) の違反が会社で初めて
見つかる。同じ規則をここで掛けて、push の前に止める。

設定はリポジトリにファイルとして置かず、コマンドラインで渡して ``--isolated`` で流す。ruff は
対象のファイルにいちばん近い設定ファイルを使うので、リポジトリに ruff.toml を置くと、会社の
親フォルダの設定より優先されてしまうため。

first-party の判定 (import の区分け) は実行したフォルダを基準にするので、リポジトリ直下で流す。

対象は ``dev_projects.OWN_DIRS`` のうち存在するフォルダ (会社の複製には ``.github`` が無い)。
違反があれば ruff の終了コード (1) をそのまま返す。pre-push(``scripts/hooks/pre_push.py``)と
CI が呼ぶ。``--fix`` を付けると、自動で直せる違反を直す。

実行: ``.venv/Scripts/python.exe scripts/check_ruff.py [--fix]``
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import dev_projects  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent

# 会社の親フォルダの ruff.toml と同じ値。変わったら合わせる。
_SELECT = "E4,E7,E9,F,I"
_TARGET_VERSION = "py313"
_LINE_LENGTH = "88"
_EXCLUDE = (
    ".git",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "out",
    "test-results",
    "ms-playwright",
)


def build_command(root: Path, *, fix: bool = False) -> list[str]:
    """ruff を起動するコマンドを組み立てる。``root`` に無いフォルダは渡さない。"""
    targets = [d for d in dev_projects.OWN_DIRS if (root / d).is_dir()]
    cmd = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--isolated",
        "--select",
        _SELECT,
        "--target-version",
        _TARGET_VERSION,
        "--line-length",
        _LINE_LENGTH,
        "--exclude",
        ",".join(_EXCLUDE),
    ]
    if fix:
        cmd.append("--fix")
    return [*cmd, *targets]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    cmd = build_command(_ROOT, fix="--fix" in args)
    return subprocess.run(cmd, cwd=_ROOT).returncode


if __name__ == "__main__":
    sys.exit(main())
