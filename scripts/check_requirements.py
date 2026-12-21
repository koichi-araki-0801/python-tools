#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""requirements.txt が「名前 + 省略可能なバージョン指定子」だけで書かれているかを検査する。

monorepo `offline/lib/verify.ps1` の `Test-OfflineRequirementLine` /
`Assert-OfflineRequirementsFile` の移植。pip は requirements ファイル内のオプション行
(`--extra-index-url` / `--find-links` / `-e` 等)・直 URL 参照 (`pkg @ https://...`)・
ベアなローカルパス (`./downloads/numpy-1.9.2-cp34-none-win32.whl` は pip 公式ドキュメントに
載る正式な形) をすべて requirement として受け取る。編集 1 行で解決先そのものを差し替え
られるため、ここは**受け入れる形だけを書く** (危険物の列挙にしない)。

拒否条件を並べる方式は、書いた本人が思いつかなかった形を必ず通す。受け入れるのは
「名前 + 省略可能なバージョン指定子」だけ。extras / 環境マーカ / URL / パス / ハッシュ指定は
すべて不可。

CLI は `-Path <file>` と位置引数の両方を受け付ける。`-Path` は、monorepo の
`docs/_build/build_all.bat` (本リポの `docs/_build/` と対で保守する) が monorepo 側の
`check-requirements.bat` を `-Path` 付きで呼ぶ形と揃えるために残す。
複数ファイルを渡すと全件を検査する。`--pin <file> ...` で PyMuPDF の pin ファイル
(`pdftosvg/pymupdf-pin.txt`) を `assert_pin_file` の形式で検査する。

pip を呼ぶ入口の列挙ガード(`KNOWN_PIP_ENTRYPOINTS` / `find_pip_call_files`)もここに置く。
検査を経ない pip 入口を作らないための機械検査で、`scripts/test_python_tools_scripts.py` が
既知集合との一致を固定する。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_SPEC = r"(?:==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9][A-Za-z0-9.*+!-]*"
_LINE_RE = re.compile(rf"^{_NAME}(?:\s*{_SPEC})*$")

# pip が**拡張子でアーカイブと判定**する綴りの全集合 (pip の `is_archive_file` と対になる
# 集合。ここが漏れると pip が別解釈で解決してしまう)。tar 系の別綴り (tbz / tlz /
# tar.lz = 末尾 lz / tar.lzma = 末尾 lzma) まで含めて網羅する。
_ARCHIVE_EXT_RE = re.compile(
    r"(?i)\.(?:whl|zip|tar|tgz|tbz2|tbz|txz|tlz|egg|gz|bz2|xz|lz|lzma)$"
)


def is_offline_requirement_line(line: str) -> bool:
    """1 行が「名前 + 省略可能なバージョン指定子」だけかを判定する。"""
    # 行内コメント (` #` 以降) は pip も無視するので落としてから見る。
    t = re.sub(r"\s+#.*$", "", line).strip()
    if not t:
        return True
    if not _LINE_RE.match(t):
        return False
    if _ARCHIVE_EXT_RE.search(t):
        return False
    # パス区切りを含む行はローカルパス参照。拡張子網羅と二重で、リポジトリ内ファイルを
    # 指す形を確実に落とす (ベアな名前は index/wheelhouse からしか解決されない)。
    if "\\" in t or "/" in t:
        return False
    return True


def check_requirements_file(path: Path) -> list[str]:
    """`path` の全行を検査し、違反の説明文字列の一覧を返す (空なら合格)。"""
    violations: list[str] = []
    text = path.read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), start=1):
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        if not is_offline_requirement_line(line):
            violations.append(
                f"{path}:{lineno}: 名前とバージョン指定子だけを書けます: {t}"
            )
    return violations


def assert_requirements_file(path: Path) -> None:
    """検査に落ちたら `RuntimeError`。**pip へ渡すすべての入口から呼ぶこと。**

    ガードが一部の入口にしか無いと、そこを迂回する経路 (別のビルドスクリプト・
    別のドキュメントビルド等) が素通りする。`--no-index` は requirements 内の
    `--find-links <URL>` を止めないので「オフラインだから安全」も成立しない。

    `SystemExit` でなく `RuntimeError` を送出する: `SystemExit` は `BaseException` 直系で
    `Exception` を継承しないため、呼び出し側 (`build_venv.py` 経由の `graph-editor` /
    `pdftosvg` の `scripts/build.py`) が持つ通常の `except Exception` を素通りしてしまう
    (捕まらないと `[エラー] ...` 表示とダブルクリック起動時の一時停止が飛ぶ)。CLI (`main`)
    側でこの例外を受けて終了コード化する。
    """
    violations = check_requirements_file(path)
    if violations:
        for v in violations:
            print(f"[requirements] {v}", file=sys.stderr)
        raise RuntimeError(f"requirements の形式検査に失敗しました: {path}")


# ── pin ファイル (PyMuPDF だけを --no-deps で入れる) ──

_PIN_NAME = "pymupdf"


def normalize_name(name: str) -> str:
    """PEP 503 の正規化 (小文字化し `-`・`_`・`.` の連続を `-` 1 つに揃える)。"""
    return re.sub(r"[-_.]+", "-", name).lower()


def assert_pin_file(path: Path) -> None:
    """`pymupdf-pin.txt` の形式を検査し、落ちたら `RuntimeError` (`assert_requirements_file` と同じ契約)。

    pin は `pip install --no-deps -r <pin>` で入れる。依存を連れてこないので、ここに
    PyMuPDF 以外の行や範囲指定が混ざると、その分だけ依存の解決を経ないまま入ってしまう。
    受け入れるのは「PyMuPDF を `==` で 1 つの版に固定した 1 行」だけにする。
    """
    assert_requirements_file(path)
    lines = [
        re.sub(r"\s+#.*$", "", line).strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if len(lines) != 1:
        raise RuntimeError(
            f"pin ファイルには 1 行だけを書けます ({len(lines)} 行): {path}"
        )
    m = re.match(rf"^({_NAME})\s*(.*)$", lines[0])
    name, spec = (m.group(1), m.group(2)) if m else ("", "")
    if normalize_name(name) != _PIN_NAME:
        raise RuntimeError(
            f"pin ファイルに書けるのは PyMuPDF だけです: {path}: {lines[0]}"
        )
    if not re.fullmatch(r"==\s*[A-Za-z0-9][A-Za-z0-9.+!-]*", spec):
        raise RuntimeError(
            f"pin ファイルの版は == で 1 つに固定してください: {path}: {lines[0]}"
        )


# ── pip 入口列挙ガード ──

# 「入口」= リポ内で pip install/download を実行するファイル。`.py` / `.yml` / `.yaml` に
# 加えて `.bat` も走査する(かつて `docs/_build/build_all.bat` が `.bat` から直接 pip を
# 呼んでいたように、拡張子で機械的に対象外にはできない)。
KNOWN_PIP_ENTRYPOINTS = frozenset(
    {
        "scripts/setup_dev.py",
        "scripts/lib/build_venv.py",
    }
)

# 除外は「ガード自身の定義・テストファイル」という構造的な 2 件だけ(どちらも
# 「pip install」という語を含む説明コメントを持つため、自己参照的に誤検知する)。
# 個々の pip 呼び出しファイルを見つけてから除外リストへ足す、という運用はしない
# (それは `KNOWN_PIP_ENTRYPOINTS` へ登録する形で行う)。
_GUARD_SELF_EXCLUDE = frozenset(
    {"scripts/check_requirements.py", "scripts/test_python_tools_scripts.py"}
)

_PIP_SCAN_EXTENSIONS = (".py", ".yml", ".yaml", ".bat")

# 走査から外すディレクトリ名。git の管理対象に頼らずファイルシステムを直接歩くため、
# 生成物・依存物・撤去済み複製の置き場はここで名前によって落とす(列挙しないと
# `local-only/` に残る撤去済み配布機構等が「未検査の pip 入口」として挙がる)。
# `scripts/check_comments.py` の `skip_dir_names` と同じ考え方で、集合は各ガードが
# 自前に持つ(検査どうしを相互 import しない)。
_SCAN_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        "local-only",
        "node_modules",
        "dist",
        "build",
        "out",
        "coverage",
        "test-results",
        "vendor",
    }
)
_SCAN_SKIP_DIR_PREFIXES = (".venv",)

# python-tools の直下のフォルダ。直下ではこれ以外のフォルダを歩かない（会社の複製に同居する別の
# ツールや差分パッチの作業の置き場を、未検査の pip 入口として挙げない）。直下のファイルは見る。
# .venv を作る前に標準ライブラリだけで動くので `dev_projects.OWN_DIRS` を import せず写しを持つ
# （一致はテストが固定する）。
_OWN_DIRS = (".github", "docs", "graph-editor", "pdftosvg", "scripts")

# check_requirements の呼び出しを示す語。Python 側は識別子 `check_requirements`
# (import / 関数名)、`.bat` 側は同ランチャのファイル名 `check-requirements`(ハイフン形。
# `scripts/check-requirements.bat`)を呼ぶため、どちらの表記でも「検査を経由している」と
# 判定できるようにする。
_CHECK_REQUIREMENTS_MARKERS = ("check_requirements", "check-requirements")


def has_check_requirements_marker(text: str) -> bool:
    return any(marker in text for marker in _CHECK_REQUIREMENTS_MARKERS)


# `pip`(または `pip3`)の直後、空白・引用符・バッククォート・カンマ・ハイフンだけを挟んで
# `install`/`download` が続く形を拾う。Python の list リテラル形式(`"pip",\n "install"`)と
# シェル形式(`pip install ...`)の両方を捉える一方、`pip は requirements ...` のような
# 日本語散文中の「pip」への言及(その後に install/download が来ない、または全角文字を挟む)は
# 拾わない拒否リストの逆(許可する形だけを書く)にしてある。
_PIP_CALL_RE = re.compile(
    r"(?<![A-Za-z0-9_])pip3?[\s\"'`,\-]{0,20}(install|download)\b"
)


def _is_scan_skip_dir(name: str) -> bool:
    return name in _SCAN_SKIP_DIR_NAMES or name.startswith(_SCAN_SKIP_DIR_PREFIXES)


def find_pip_call_files(repo_root: Path) -> set[str]:
    """`pip install` / `pip download` を呼ぶ(と読める)ファイルの相対パス集合を返す。

    走査はファイルシステムを直接歩く(git の管理対象は問わない)。git 列挙に頼ると、
    ガードの結果が「作業コピーが git repo か」「そのファイルが追跡済みか」に左右され、
    未追跡のまま置かれた無検査の pip 入口を素通しする。除外は `_SCAN_SKIP_DIR_NAMES` /
    `_SCAN_SKIP_DIR_PREFIXES` のディレクトリ名と、直下の python-tools の外のフォルダ（`_OWN_DIRS`）で行う。

    走査対象の拡張子は `_PIP_SCAN_EXTENSIONS`(`.py` / `.yml` / `.yaml` / `.bat`)に絞る。
    ガード自身の定義ファイルとテストファイルは除外する(`_GUARD_SELF_EXCLUDE`)。
    """
    hits: set[str] = set()

    # os.scandir の DirEntry.is_dir は列挙時に得た情報を使う。Path.is_dir はエントリごとに
    # 問い合わせるので、ネットワーク共有の上では 1 件ごとの往復が積み重なって遅くなる。
    def walk(directory: Path) -> None:
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            # リンク先の無いジャンクションは列挙時にはフォルダに見え、開くと落ちる。
            # 中身は無いので、今までどおり何も拾わずに進む
            return
        for entry in entries:
            if entry.is_dir():
                foreign = directory == repo_root and entry.name not in _OWN_DIRS
                if not foreign and not _is_scan_skip_dir(entry.name):
                    walk(directory / entry.name)
                continue
            if os.path.splitext(entry.name)[1] not in _PIP_SCAN_EXTENSIONS:
                continue
            path = directory / entry.name
            rel = path.relative_to(repo_root).as_posix()
            if rel in _GUARD_SELF_EXCLUDE:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if _PIP_CALL_RE.search(text):
                hits.add(rel)

    walk(repo_root)
    return hits


# ── CLI ──


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-Path",
        dest="path_flag",
        default=None,
        help="検査対象 requirements.txt (monorepo の build_all.bat と同じ -Path 付きの呼び出し形)",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="検査対象 requirements.txt (複数可。-Path 未指定時に使う)",
    )
    parser.add_argument(
        "--pin",
        nargs="+",
        action="extend",
        default=[],
        help=(
            "検査対象 pin ファイル (複数可。assert_pin_file の形式で検査する)。"
            "後ろの値はすべて pin として扱うので、位置引数より後ろに置く"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    targets = [args.path_flag] if args.path_flag else list(args.paths)
    if not targets and not args.pin:
        print(
            "[error] 検査対象の requirements.txt か pin ファイルを指定してください"
            " (-Path・位置引数・--pin)",
            file=sys.stderr,
        )
        return 1

    ok = True
    for t in targets:
        violations = check_requirements_file(Path(t))
        if violations:
            ok = False
            for v in violations:
                print(f"[requirements] {v}", file=sys.stderr)
        else:
            print(f"[ok] {t}")

    for pin in args.pin:
        try:
            assert_pin_file(Path(pin))
        except RuntimeError as exc:
            ok = False
            print(f"[requirements] {exc}", file=sys.stderr)
        else:
            print(f"[ok] {pin} (pin)")

    if not ok:
        print("requirements の形式検査に失敗しました", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
