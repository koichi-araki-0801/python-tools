#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""コメント規約 (`docs/コメント規約.md`) のうち機械判定できる項目だけを検査する。

「日本語かどうか」の厳密判定はしない (誤検知を避けるため)。検査項目は 3 ルール族:

  - 失敗 (exit 1): `.ps1` があること、コメント・テスト名・docs 原稿に残るレビュー所見番号
    (英字 1 文字 + 番号の識別子)。
  - 警告のみ (exit 0): `.ts`/`.js` 系ファイル先頭の装飾ボックスヘッダ有無。

検査の設定 (見るフォルダ・除くフォルダ) は、冒頭の `_CFG` にまとめてある。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# ── 0. 設定 ──
# キーの意味:
#   skip_dir_names / skip_dir_prefixes : すべての検査で見ないフォルダ
#   ps1_skip_dir_names : `.ps1` を探すときに見ないフォルダ (生成物の置き場は見る)
#   own_dirs : python-tools が持つ最上位のフォルダ。この外のフォルダ (同居する別のツール) は読まない。
#              直下のファイルは常に読む。`None` は全体 (テスト用)
_CFG: dict = {
    "skip_dir_names": frozenset(
        {
            ".git",
            "__pycache__",
            ".pytest_cache",
            "local-only",
            "dist",
            "build",
            "out",
            "coverage",
            "test-results",
            "vendor",
        }
    ),
    "skip_dir_prefixes": (".venv",),
    "ps1_skip_dir_names": frozenset({".git", "local-only"}),
    # 会社の複製には python-tools の外のフォルダが同居する。値は
    # `scripts/lib/dev_projects.py` の `OWN_DIRS` と同じ (一致はテストが見る)。
    "own_dirs": (".github", "docs", "graph-editor", "pdftosvg", "scripts"),
}

# 拡張子の無いファイルをシェルスクリプトとして扱う所 (git のフック)
_SHELL_SHIM_PREFIXES = ("scripts/hooks/",)
# 原稿として所見番号を見る所
_DOCS_SRC_RE = re.compile(r"^docs/[^/]+/src/")
_LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")


def _rel(f: Path) -> str:
    """`ROOT` 基準の相対パスを `/` 区切りで返す。"""
    return f.relative_to(ROOT).as_posix()


# ── 1. ファイル収集 ──
def _is_skip_dir(name: str) -> bool:
    if name in _CFG["skip_dir_names"]:
        return True
    return any(name.startswith(p) for p in _CFG["skip_dir_prefixes"])


def _is_own_rel(rel: str) -> bool:
    """`ROOT` 基準の相対パス (`/` 区切り) が `own_dirs` の内側か。直下のファイルは常に内側。"""
    own = _CFG["own_dirs"]
    parts = rel.split("/")
    return own is None or len(parts) == 1 or parts[0] in own


def _is_checked_rel(rel: str, is_skip=_is_skip_dir) -> bool:
    """検査するパスか (`own_dirs` の内側で、見ないフォルダの中でない)。"""
    folders = rel.split("/")[:-1]
    return _is_own_rel(rel) and not any(is_skip(name) for name in folders)


def _is_own_dir(d: Path) -> bool:
    """フォルダ `d` が `own_dirs` の内側か (最上位のフォルダ名で決める)。"""
    own = _CFG["own_dirs"]
    return own is None or _rel(d).split("/")[0] in own


def _walk(directory: Path, acc: list[Path], is_skip=_is_skip_dir) -> None:
    """`directory` 配下のファイルを再帰収集する (`skip_dir_names` 等と `own_dirs` の外は降りない)。"""
    for entry in sorted(directory.iterdir(), key=lambda p: p.name):
        if entry.is_dir():
            if is_skip(entry.name) or not _is_own_dir(entry):
                continue
            _walk(entry, acc, is_skip)
        else:
            acc.append(entry)


def _repo_files(is_skip=_is_skip_dir) -> list[Path] | None:
    """全ツリー検査で読むファイル。git が知っているもの (追跡中 + 無視されない未追跡) だけ。

    フォルダを直接たどると、`.gitignore` で外した大きなフォルダ (ネットワークドライブ上の
    資料置き場など) まで 1 ファイルずつ開いて終わらなくなる。リポジトリに入りうるファイル
    だけを見れば検査としては足りる。フォルダの除外は `is_skip` (既定は `skip_dir_names` 等) と
    `own_dirs` で掛ける。
    git の管理下でない (または git が無い) ときは None を返し、呼び出し側は `_walk` に戻る。
    `-z` を使う理由は `_staged_files` と同じ (日本語のパスをエスケープさせない)。
    """
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    if out.returncode != 0:
        return None
    files: list[Path] = []
    for rel in sorted(set(out.stdout.split("\0"))):
        if not rel or not _is_checked_rel(rel, is_skip):
            continue
        f = ROOT / rel
        if f.is_file():  # 追跡中でも作業ツリーから消したものは読まない
            files.append(f)
    return files


# ── 2. `.ps1` が無いこと (Python と `.bat` だけで構成する方針) ──
def _find_ps1_files() -> list[Path]:
    def is_skip(name: str) -> bool:
        if name in _CFG["ps1_skip_dir_names"]:
            return True
        return any(name.startswith(p) for p in _CFG["skip_dir_prefixes"])

    files = _repo_files(is_skip)
    if files is None:
        files = []
        _walk(ROOT, files, is_skip)
    return [f for f in files if f.suffix.lower() in (".ps1", ".psm1")]


def _check_ps1(errors: list[str], restrict_to: frozenset[str] | None = None) -> None:
    for f in _find_ps1_files():
        if restrict_to is None or _rel(f) in restrict_to:
            errors.append(
                f"{_rel(f)}: .ps1 は使用しない方針 (.py と、それを呼ぶ .bat に書き換える)"
            )


# ── 3. TS/JS のファイル先頭装飾ボックスヘッダ (警告のみ) ──
_TSJS_EXT = {".ts", ".tsx", ".js", ".cjs", ".mjs"}


def _starts_with_box_header(text: str) -> bool:
    # 先頭の shebang / triple-slash 指示子 / 'use strict' 行は読み飛ばして判定する。
    lines = _LINE_SPLIT_RE.split(text)
    i = 0
    while i < len(lines):
        t = lines[i].strip()
        if t == "":
            i += 1
            continue
        if t.startswith("#!") or t.startswith("///") or t.startswith("'use "):
            i += 1
            continue
        break
    return i < len(lines) and lines[i].strip().startswith("// ===")


def _check_box_headers(warnings: list[str], all_files: list[Path]) -> None:
    for f in all_files:
        if f.suffix not in _TSJS_EXT:
            continue
        r = _rel(f)
        if r.endswith(".d.ts"):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "AUTO-GENERATED" in text[:200]:  # 自動生成物は手編集しない
            continue
        if not _starts_with_box_header(text):
            warnings.append(f"{r}: ファイル先頭の装飾ボックスヘッダ (// ===) が無い")


# ── 4. レビュー所見番号の残存 (失敗にする) ──
# 規約「過去の経緯を書かない」のうち機械判定できる形 = 監査所見の識別子 (「所見」+ 番号、
# 英字 F/P/R + 番号、root + 英字番号、run + 番号) を、コメント行・テスト名・docs 原稿から
# 締め出す。番号は監査資料の中でしか意味を持たず、コードを読む人には解決できない参照になる
# ため。誤検知が出たら除外表を足すのではなく文面を直す。
FINDING_ID_CODE = [
    re.compile(r"所見\s*[A-Z]?\d"),
    re.compile(r"(?<![A-Za-z0-9_])[FPR]\d{1,3}(?![A-Za-z0-9_.])"),
    re.compile(r"root A\d"),
    re.compile(r"旧 P\d{3}"),
    re.compile(r"前回 R\d"),
    re.compile(r"(?<![A-Za-z0-9_])run \d(?![A-Za-z0-9_])"),
]
# docs 原稿は mermaid のノード ID (英字 + 番号) やキー名を含むため、番号単独では見ず
# 所見参照の言い回しだけを拾う。
_FINDING_ID_DOCS = [
    re.compile(r"所見\s*[A-Z]?\d"),
    re.compile(r"旧 P\d{3}"),
    re.compile(r"前回 R\d"),
    re.compile(
        r"(?<![A-Za-z0-9_])[FPR]\d{1,3}\s*(の|と同じ|と同一)\s*"
        r"(判断|経路|脅威|仕様|主張|実害|再発)"
    ),
]
_TEST_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?:describe|it|test)(?:\.\w+)*\(\s*(['\"`])((?:\\.|(?!\1).)*)\1"
)

# 拡張子ごとの行コメント接頭辞とブロックコメントの開閉。ブロック内の行は全部コメント行。
_COMMENT_SYNTAX = {
    "ts": {"line": ["//"], "block": [("/*", "*/"), ("<!--", "-->")]},
    "py": {"line": ["#"], "block": [('"""', '"""'), ("'''", "'''")]},
    "ps1": {"line": ["#"], "block": [("<#", "#>")]},
    "sh": {"line": ["#"], "block": []},
    "sql": {"line": ["--"], "block": [("/*", "*/")]},
    "bat": {"line": ["rem ", "REM ", "::"], "block": []},
    "css": {"line": [], "block": [("/*", "*/")]},
    "html": {"line": [], "block": [("<!--", "-->")]},
}
_EXT_SYNTAX = {
    ".ts": "ts",
    ".tsx": "ts",
    ".js": "ts",
    ".cjs": "ts",
    ".mjs": "ts",
    ".vue": "ts",
    ".py": "py",
    ".ps1": "ps1",
    ".psm1": "ps1",
    ".sh": "sh",
    ".sql": "sql",
    ".bat": "bat",
    ".cmd": "bat",
    ".css": "css",
    ".html": "html",
}
# 原稿から作った HTML (元の原稿の側で見る)
_GENERATED_HTML_RE = re.compile(r"^docs/[^/]+/[^/]+\.html$")
_IS_TEST_FILE_RE = re.compile(r"(\.test\.|\.e2e\.|\.spec\.|/test_[^/]*\.py$)")


def _is_test_file(r: str) -> bool:
    return bool(_IS_TEST_FILE_RE.search(r))


def _syntax_key_for(r: str, ext: str) -> str | None:
    if _GENERATED_HTML_RE.match(r):
        return None
    if ext in _EXT_SYNTAX:
        return _EXT_SYNTAX[ext]
    if ext == "" and any(r.startswith(p) for p in _SHELL_SHIM_PREFIXES):
        return "sh"
    return None


def _comment_lines(text: str, syntax: dict) -> list[tuple[int, str]]:
    """コメント行を列挙する。ブロックコメントは開始行〜終了行までを丸ごと拾う。"""
    out: list[tuple[int, str]] = []
    open_end: str | None = None
    lines = _LINE_SPLIT_RE.split(text)
    for i, raw in enumerate(lines):
        t = raw.strip()
        if open_end is not None:
            out.append((i + 1, raw))
            if open_end in t:
                open_end = None
            continue
        if any(t.startswith(p) for p in syntax["line"]) or t.startswith("*"):
            out.append((i + 1, raw))
            continue
        # 行末コメント (`code  # 説明`)。文字列中の `#`/`//` を拾う誤検知は、所見番号の形が
        # 文字列に現れないこと (URL・色コードは英字+数字の並びが違う) で実用上避けられる。
        trailing = min(
            (p for p in (raw.find(f" {t2}") for t2 in syntax["line"]) if p >= 0),
            default=len(raw),
        )
        for start, end in syntax["block"]:
            at = raw.find(start)
            # 行コメントの中の開始記号は数えない。逆に、ブロックの 1 行目に行コメントの記号が
            # あっても、先に始まったブロックの方を採る
            if at < 0 or at > trailing:
                continue
            out.append((i + 1, raw))
            if (
                end not in raw[at + len(start) :]
            ):  # 同じ行で閉じていなければ開いたまま次行へ
                open_end = end
            break
        else:
            if trailing < len(raw):
                out.append((i + 1, raw[trailing:]))
    return out


def _check_finding_ids(
    errors: list[str], r: str, text: str, syntax_key: str, patterns: list
) -> None:
    syntax = _COMMENT_SYNTAX[syntax_key]
    for ln, line in _comment_lines(text, syntax):
        hit = next((p for p in patterns if p.search(line)), None)
        if hit:
            errors.append(
                f"{r}:{ln}: コメントにレビュー所見番号が残っている ({hit.pattern}) — "
                "現在形の理由へ書き換える"
            )
    if _is_test_file(r):
        for m in _TEST_NAME_RE.finditer(text):
            name = m.group(2)
            hit = next((p for p in patterns if p.search(name)), None)
            if not hit:
                continue
            ln = text[: m.start()].count("\n") + 1
            errors.append(
                f"{r}:{ln}: テスト名にレビュー所見番号が残っている ({hit.pattern}) — "
                "番号を外し内容で名付ける"
            )


def _check_finding_ids_all(errors: list[str], all_files: list[Path]) -> None:
    for f in all_files:
        r = _rel(f)
        ext = f.suffix.lower()
        key = _syntax_key_for(r, ext)
        is_docs = ext == ".md" and bool(_DOCS_SRC_RE.match(r))
        if not (key or is_docs) or r.endswith(".d.ts"):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            errors.append(f"{r}: UTF-8 で読めないので検査できない ({exc})")
            continue
        if key:
            _check_finding_ids(errors, r, text, key, FINDING_ID_CODE)
        if is_docs:
            for i, line in enumerate(_LINE_SPLIT_RE.split(text)):
                hit = next((p for p in _FINDING_ID_DOCS if p.search(line)), None)
                if hit:
                    errors.append(
                        f"{r}:{i + 1}: docs 原稿にレビュー所見番号が残っている ({hit.pattern}) — "
                        "番号を消し内容で書く"
                    )


# ── 5. エントリポイント ──
def _force_utf8_streams() -> None:
    # Windows既定コンソールは cp932 等になり、メッセージ中の em dash 等が
    # UnicodeEncodeError で出力を落とす。検査結果を確実に出せるよう UTF-8 へ固定する。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _staged_files() -> frozenset[str]:
    """`git diff --cached` のステージ済みファイル一覧を `/` 区切り相対パスで返す。

    削除 (`D`) はここでは対象外にする (ファイル実体が無く検査できないため)。名前を変えたファイルは、
    `--no-renames` で「追加」として数える。

    列挙は `-z` (NUL 区切り) 出力を使う。git は既定 (`core.quotepath=true`) では非 ASCII
    パスを `"docs/\350\250\255..."` のように引用符 + 8 進エスケープした文字列で返し、
    後続の `(ROOT / p).is_file()` 判定が常に偽になって検査対象から黙って落ちる (実証済み。
    本リポの docs 原稿 14 件は全件日本語ファイル名でこれに該当していた)。`-z` は
    `core.quotepath` の設定に関わらずエスケープなしの生バイト列を NUL 区切りで返すため、
    この問題が構造的に起きない。git の列挙を使う検査は現在ここだけで (pip 入口ガードと
    setup の requirements 列挙は git に依存しない形へ移した)、`-z` の規約もここで閉じている。
    """
    out = subprocess.run(
        [
            "git",
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "--diff-filter=ACM",
            "-z",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        # `encoding` を明示しないと Windows既定ロケール(cp932 等)で decode され、`git` が
        # 出す UTF-8 出力で読み取りスレッド内 `UnicodeDecodeError` になりうる
        # (`scripts/hooks/post_commit.py` 等で実機確認した不具合と同一クラス)。
        encoding="utf-8",
        errors="replace",
    )
    return frozenset(p for p in out.stdout.split("\0") if p)


def main() -> int:
    _force_utf8_streams()

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--staged",
        action="store_true",
        help=(
            "全ツリーではなく `git diff --cached` のステージ済みファイルだけを検査する "
            "(pre-commit フック用。無関係な既存ファイルの警告/エラーで commit を止めない)"
        ),
    )
    args = parser.parse_args()

    restrict: frozenset[str] | None = None
    if args.staged:
        restrict = frozenset(p for p in _staged_files() if _is_checked_rel(p))
        all_files = [f for p in restrict if (f := ROOT / p).is_file()]
    else:
        all_files = _repo_files()
        if all_files is None:
            all_files = []
            _walk(ROOT, all_files)

    errors: list[str] = []
    warnings: list[str] = []

    _check_ps1(errors, restrict_to=restrict)
    _check_box_headers(warnings, all_files)
    _check_finding_ids_all(errors, all_files)

    for w in warnings:
        print(f"WARN  {w}", file=sys.stderr)
    for e in errors:
        print(f"ERROR {e}", file=sys.stderr)

    print(
        f"\ncheck-comments: {len(errors)} error(s), {len(warnings)} warning(s) "
        f"(走査 {len(all_files)} files)"
    )

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
