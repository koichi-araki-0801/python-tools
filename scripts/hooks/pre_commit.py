#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pre-commit フック本体。ステージ済みファイルへコメント規約検査を掛ける。

`scripts/hooks/pre-commit`(sh シム。`git config core.hooksPath scripts/hooks` で
有効化する)から、リポジトリ直下の `.venv` の Python で起動される。`.venv` が無い・古いときは
setup-dev を案内して止める (requirements の stamp の検査は小さなファイル 6 本の SHA256 なので
コミットの速度には効かない)。検査ロジックは `scripts/check_comments.py` (`--staged`) を
呼ぶだけで、フック自身は薄いディスパッチャに留める。今後フックへ検査を足す場合もこの
ファイルへ積み増す。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import dev_venv  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent.parent
_CHECK_COMMENTS = _ROOT / "scripts" / "check_comments.py"


def main() -> int:
    if not dev_venv.hook_ready("pre-commit"):
        return 1

    result = subprocess.run(
        [sys.executable, str(_CHECK_COMMENTS), "--staged"], cwd=_ROOT
    )
    if result.returncode != 0:
        print(
            "[pre-commit] コメント規約検査で失敗しました。上記を修正して再度 commit してください。",
            file=sys.stderr,
        )
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
