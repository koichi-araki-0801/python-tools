"""設計正典の要約が抜粋元と同期しているかの検査。

``.claude/rules/design-canon-summary.md`` は ``paths`` を持たない常駐ルールで、設計正典から
「却下済み設計」と「触る前のチェックリスト」を抜き出したもの。常駐するぶん、古くなったまま
放置すると誤った前提で設計判断をすることになる。

検査は 4 本立て:

1. SHA256 — 要約に埋めた ``canon-sync`` マーカーの sha256 と、抜粋元の節の現在値を比較する。
   節が変わっていれば落ちる。節の見出しが見つからない・2 つ以上ある場合も落とす(節名の変更・
   削除・重複の検出)。
2. 件数 — 「却下済み設計」系の節について、正典の項目数と要約の列挙数を突き合わせる。項目が
   増えたのに要約へ反映されていない、という一番ありがちな抜けをここで捕まえる。文面は要約側で
   言い換えるため、ラベルの一致までは見ない。
3. 書式 — ``canon-sync`` を含む HTML コメントは、すべてマーカーの書式に完全一致しなければ
   落とす。書式が崩れたマーカーは読み飛ばされ、その節が黙って検査対象から外れるため。
4. 網羅 — ``docs/*/src/設計正典.md`` ごとに「却下」系の節と「触る前のチェックリスト」の
   マーカーが要約にあることを求める。要約から節がマーカーごと消えても通る、を防ぐ。

``--update`` で現在の sha256 を要約へ書き戻す。**本文を直してから**実行すること(直さずに実行
すると、古い要約に新しい sha が付いて検査が素通りする)。書き戻したときは警告を出す。改行
コードは要約の元のまま保つ。

``.claude/`` は ``.gitignore`` 対象で CI 上には存在しない。要約が無い環境ではスキップし、
ローカルの pre-push が唯一のゲートになる。

monorepo の ``scripts/check-canon-summary.mjs`` と同じ仕組みの並行実装で、行の分け方・空白の
扱い・判定を揃えてある(片方を変えたらもう片方も変える)。

実行: ``.venv/Scripts/python.exe scripts/check_canon_summary.py [--update]``
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUMMARY = ROOT / ".claude" / "rules" / "design-canon-summary.md"
_TAG = "[check_canon_summary]"
_CHECKLIST = "触る前のチェックリスト"

# 形式: <!-- canon-sync src="<相対パス>" section="<## 見出し>" sha256="<64hex|空>" -->
_MARKER = re.compile(
    r'<!--\s*canon-sync\s+src="(?P<src>[^"]+)"\s+section="(?P<section>[^"]+)"'
    r'\s+sha256="(?P<sha>[0-9a-f]*)"\s*-->'
)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_REJECTED_HINT = re.compile(r"却下|してはならない")
# 行の分け方は monorepo の check-canon-summary.mjs (`/\r?\n/`) に揃える。`str.splitlines()` は
# U+2028 や改ページ (\x0c) でも分けるので、同じ正典から 2 つの実装で違う sha が出る。
_NEWLINE = re.compile(r"\r?\n")
# 空白の集合も JavaScript の `\s` (= `String.prototype.trim` が落とす集合) に揃える。
# Python の `str.strip()` は U+0085 や U+001C〜U+001F を落とし、U+FEFF (BOM) を落とさない。
_JS_SPACE = "\t\n\v\f\r    -     　﻿"
_TRAILING = re.compile(f"[{_JS_SPACE}]+$")
_EDGES = re.compile(f"^[{_JS_SPACE}]+|[{_JS_SPACE}]+$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _trim(line: str) -> str:
    return _EDGES.sub("", line)


def extract_section(src: str, heading: str) -> tuple[list[str] | None, str | None]:
    """``## <heading>`` から次の ``## `` の直前までを返す。見出し自身は含めない。"""
    path = ROOT / src
    if not path.exists():
        return None, f"抜粋元が見つかりません: {src}"
    lines = _NEWLINE.split(path.read_bytes().decode("utf-8"))
    hits = [i for i, line in enumerate(lines) if _trim(line) == f"## {heading}"]
    if not hits:
        return None, f'節が見つかりません: {src} の "## {heading}"'
    if len(hits) > 1:
        return None, f'節の見出しが {len(hits)} 個あります: {src} の "## {heading}"(どれを抜粋したか決まらない)'
    start = hits[0]
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    return lines[start + 1 : end], None


def digest(body: list[str]) -> str:
    """整形差分で落ちないよう、行末空白と末尾の空行を揃えてから hash する。"""
    normalized = re.sub(r"\n+$", "", "\n".join(_TRAILING.sub("", line) for line in body))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _count_summary_items(text: str, marker_end: int) -> int:
    """マーカー直後から、次の見出し・``---``・次のマーカーまでの番号付き列挙を数える。
    コードブロックの中の ``1. `` は列挙ではないので数えない。"""
    count = 0
    in_fence = False
    for line in _NEWLINE.split(text[marker_end:]):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if re.match(r"^#{1,3} ", line) or re.match(r"^---\s*$", line) or "canon-sync" in line:
            break
        if re.match(r"^\d+\.\s", line):
            count += 1
    return count


def _malformed_markers(text: str) -> list[str]:
    """``canon-sync`` を含むのにマーカーの書式に完全一致しない HTML コメントを返す。"""
    return [c for c in _COMMENT.findall(text) if "canon-sync" in c and not _MARKER.fullmatch(c)]


def _missing_coverage(markers: list[re.Match]) -> list[str]:
    """正典ごとに「却下」系と「触る前のチェックリスト」のマーカーが揃っているかを見る。"""
    missing = []
    for canon in sorted(ROOT.glob("docs/*/src/設計正典.md")):
        src = canon.relative_to(ROOT).as_posix()
        sections = [m.group("section") for m in markers if m.group("src") == src]
        if not any(_REJECTED_HINT.search(s) for s in sections):
            missing.append(f"{src} の「却下」系の節")
        if _CHECKLIST not in sections:
            missing.append(f"{src} の「{_CHECKLIST}」")
    return missing


def main() -> int:
    # フック経由では標準出力がパイプになりロケールの符号化 (cp932) になる。節名に符号化できない
    # 文字が入っても落ちないよう、ほかのスクリプトと同じく UTF-8 + replace に揃える。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    update = "--update" in sys.argv[1:]

    if not SUMMARY.exists():
        print(f"{_TAG} .claude/rules/design-canon-summary.md が無いためスキップします。")
        return 0

    # 改行コードは書き戻しで保つので、変換せずに読む。
    text = SUMMARY.read_bytes().decode("utf-8")
    markers = list(_MARKER.finditer(text))
    if not markers:
        print(f"{_TAG} NG: canon-sync マーカーが 1 つもありません。要約が抜粋元と紐づいていません。")
        return 1

    failed = False
    for bad in _malformed_markers(text):
        failed = True
        print(f"{_TAG} NG: マーカーの書式が崩れています(この節は検査されません): {bad}")
    for gap in _missing_coverage(markers):
        failed = True
        print(f"{_TAG} NG: 要約に {gap} のマーカーがありません。")

    updated = text
    for m in markers:
        src, section, sha = m.group("src"), m.group("section"), m.group("sha")
        label = f'{src} "{section}"'
        body, error = extract_section(src, section)
        if error:
            failed = True
            print(f"{_TAG} NG: {error}")
            continue

        actual = digest(body)
        marker_failed = False

        if _REJECTED_HINT.search(section):
            src_count = sum(1 for line in body if line.startswith("- **"))
            sum_count = _count_summary_items(text, m.end())
            if src_count != sum_count:
                failed = marker_failed = True
                print(
                    f"{_TAG} NG: {label} の項目数が一致しません"
                    f"(正典 {src_count} 件 / 要約 {sum_count} 件)。増減を要約へ反映してください。"
                )

        if sha == actual:
            # 件数で落ちた節に OK を併記すると紛らわしいので、両方通ったときだけ OK を出す。
            if not marker_failed:
                print(f"{_TAG} OK: {label}")
            continue

        if update:
            updated = updated.replace(m.group(0), m.group(0).replace(f'sha256="{sha}"', f'sha256="{actual}"'))
            print(f"{_TAG} 更新: {label} → {actual[:12]}…")
            continue

        failed = True
        print(
            f"{_TAG} NG: {label} が変更されています"
            f"(記録 {sha[:12] + '…' if sha else '未設定'} / 現在 {actual[:12]}…)。"
            " design-canon-summary.md の該当節を直してから"
            " `.venv/Scripts/python.exe scripts/check_canon_summary.py --update` を実行してください。"
        )

    if update and updated != text:
        SUMMARY.write_bytes(updated.encode("utf-8"))
        print(
            f"{_TAG} 注意: sha を貼り直しました。要約の本文も直したか確認してください"
            "(本文を直さずに --update すると、古い要約のまま検査が素通りします)。"
        )
    # 見出しや抜粋元が見つからない節・書式の崩れ・網羅の欠けは sha を貼り直しても直らない。
    # --update でも 0 を返すと、節の改名・削除を黙って通してしまう。
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
