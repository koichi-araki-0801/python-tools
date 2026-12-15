"""ruff の lint と format の検査を、会社 PC の複製で流している設定と同じ規則で掛ける。

会社の複製では python-tools の親フォルダに ruff.toml があり、手で ``ruff check`` と
``ruff format`` を掛けている。手元にその検査が無いと、E402 や import の並び順 (I001) の違反が
会社で初めて見つかり、未整形のコードは複製のたびに大きな差分になる。同じ規則をここで掛けて、
push の前に止める。

format の検査には line-ending を渡さない (既定の auto)。会社の設定は lf だが、Windows の
作業ツリーは core.autocrlf で CRLF に取り出されるので、lf を渡すと常に「未整形」と判定される。
リポジトリには LF で入るので、会社の整形結果と中身は同じになる。

設定はリポジトリにファイルとして置かず、コマンドラインで渡して ``--isolated`` で流す。ruff は
対象のファイルにいちばん近い設定ファイルを使うので、リポジトリに ruff.toml を置くと、会社の
親フォルダの設定より優先されてしまうため。

first-party の判定 (import の区分け) は実行したフォルダを基準にするので、リポジトリ直下で流す。

対象は ``dev_projects.OWN_DIRS`` のうち存在するフォルダ (会社の複製には ``.github`` が無い)。
lint と format の検査を両方流し、どちらかが落ちれば 1 を返す。pre-push
(``scripts/hooks/pre_push.py``)と CI が呼ぶ。``--fix`` を付けると、lint の自動修正の後に整形する。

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


def _common_options() -> list[str]:
    return [
        "--isolated",
        "--target-version",
        _TARGET_VERSION,
        "--line-length",
        _LINE_LENGTH,
        "--exclude",
        ",".join(_EXCLUDE),
    ]


def build_commands(root: Path, *, fix: bool = False) -> list[list[str]]:
    """lint と format の 2 本のコマンドを、流す順に返す。``root`` に無いフォルダは渡さない。"""
    targets = [d for d in dev_projects.OWN_DIRS if (root / d).is_dir()]
    ruff = [sys.executable, "-m", "ruff"]
    lint = [*ruff, "check", *_common_options(), "--select", _SELECT]
    fmt = [*ruff, "format", *_common_options()]
    if fix:
        lint.append("--fix")
    else:
        fmt.append("--check")
    return [[*lint, *targets], [*fmt, *targets]]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    # lint が落ちても format まで流して、両方の違反を一度に見せる。
    codes = [
        subprocess.run(cmd, cwd=_ROOT).returncode
        for cmd in build_commands(_ROOT, fix="--fix" in args)
    ]
    return 1 if any(codes) else 0


if __name__ == "__main__":
    sys.exit(main())
