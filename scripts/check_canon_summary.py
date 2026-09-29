"""設計正典の要約が抜粋元と同期しているかの検査。

``.claude/rules/design-canon-summary.md`` は ``paths`` を持たない常駐ルールで、設計正典から
「却下済み設計」と「触る前のチェックリスト」を抜き出したもの。常駐するぶん、古くなったまま
放置すると誤った前提で設計判断をすることになる。

検査は 2 本立て:

1. SHA256 — 要約に埋めた ``canon-sync`` マーカーの sha256 と、抜粋元の節の現在値を比較する。
   節が変わっていれば落ちる。節の見出しが見つからない場合も落とす(節名の変更・削除の検出)。
2. 件数 — 「却下済み設計」系の節について、正典の項目数と要約の列挙数を突き合わせる。項目が
   増えたのに要約へ反映されていない、という一番ありがちな抜けをここで捕まえる。文面は要約側で
   言い換えるため、ラベルの一致までは見ない。

``--update`` で現在の sha256 を要約へ書き戻す。**本文を直してから**実行すること(直さずに実行
すると、古い要約に新しい sha が付いて検査が素通りする)。そのため常に警告を出す。

``.claude/`` は ``.gitignore`` 対象で CI 上には存在しない。要約が無い環境ではスキップし、
ローカルの pre-push が唯一のゲートになる。

実行: ``py -3.13 scripts/check_canon_summary.py [--update]``
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUMMARY = ROOT / ".claude" / "rules" / "design-canon-summary.md"
TAG = "[check_canon_summary]"

# 形式: <!-- canon-sync src="<相対パス>" section="<## 見出し>" sha256="<64hex|空>" -->
MARKER = re.compile(
    r'<!--\s*canon-sync\s+src="(?P<src>[^"]+)"\s+section="(?P<section>[^"]+)"'
    r'\s+sha256="(?P<sha>[0-9a-f]*)"\s*-->'
)
REJECTED_HINT = re.compile(r"却下|してはならない")
# 行の分け方は monorepo の check-canon-summary.mjs (`/\r?\n/`) に揃える。`str.splitlines()` は
# U+2028 や改ページ (\x0c) でも分けるので、同じ正典から 2 つの実装で違う sha が出る。
NEWLINE = re.compile(r"\r?\n")


def extract_section(src: str, heading: str) -> tuple[list[str] | None, str | None]:
    """``## <heading>`` から次の ``## `` の直前までを返す。見出し自身は含めない。"""
    path = ROOT / src
    if not path.exists():
        return None, f"抜粋元が見つかりません: {src}"
    lines = NEWLINE.split(path.read_bytes().decode("utf-8"))
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == f"## {heading}")
    except StopIteration:
        return None, f'節が見つかりません: {src} の "## {heading}"'
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    return lines[start + 1 : end], None


def digest(body: list[str]) -> str:
    """整形差分で落ちないよう、行末空白と末尾の空行を揃えてから hash する。"""
    normalized = "\n".join(line.rstrip() for line in body).rstrip("\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def count_summary_items(text: str, marker_end: int) -> int:
    """マーカー直後から、次の見出し・``---``・次のマーカーまでの番号付き列挙を数える。"""
    count = 0
    for line in NEWLINE.split(text[marker_end:]):
        if re.match(r"^#{1,3} ", line) or re.match(r"^---\s*$", line) or "canon-sync" in line:
            break
        if re.match(r"^\d+\.\s", line):
            count += 1
    return count


def main() -> int:
    update = "--update" in sys.argv[1:]

    if not SUMMARY.exists():
        print(f"{TAG} .claude/rules/design-canon-summary.md が無いためスキップします。")
        return 0

    text = SUMMARY.read_text(encoding="utf-8")
    markers = list(MARKER.finditer(text))
    if not markers:
        print(f"{TAG} NG: canon-sync マーカーが 1 つもありません。要約が抜粋元と紐づいていません。")
        return 1

    failed = False
    updated = text

    for m in markers:
        src, section, sha = m.group("src"), m.group("section"), m.group("sha")
        label = f'{src} "{section}"'
        body, error = extract_section(src, section)
        if error:
            failed = True
            print(f"{TAG} NG: {error}")
            continue

        actual = digest(body)
        marker_failed = False

        if REJECTED_HINT.search(section):
            src_count = sum(1 for line in body if line.startswith("- **"))
            sum_count = count_summary_items(text, m.end())
            if src_count != sum_count:
                failed = marker_failed = True
                print(
                    f"{TAG} NG: {label} の項目数が一致しません"
                    f"(正典 {src_count} 件 / 要約 {sum_count} 件)。増減を要約へ反映してください。"
                )

        if sha == actual:
            # 件数で落ちた節に OK を併記すると紛らわしいので、両方通ったときだけ OK を出す。
            if not marker_failed:
                print(f"{TAG} OK: {label}")
            continue

        if update:
            updated = updated.replace(m.group(0), m.group(0).replace(f'sha256="{sha}"', f'sha256="{actual}"'))
            print(f"{TAG} 更新: {label} → {actual[:12]}…")
            continue

        failed = True
        print(
            f"{TAG} NG: {label} が変更されています"
            f"(記録 {sha[:12] + '…' if sha else '未設定'} / 現在 {actual[:12]}…)。"
            " design-canon-summary.md の該当節を直してから"
            " `py -3.13 scripts/check_canon_summary.py --update` を実行してください。"
        )

    if update:
        if updated != text:
            SUMMARY.write_text(updated, encoding="utf-8", newline="\n")
        print(
            f"{TAG} 注意: sha を貼り直しました。要約の本文も直したか確認してください"
            "(本文を直さずに --update すると、古い要約のまま検査が素通りします)。"
        )
        # 見出しや抜粋元が見つからない節は sha を貼り直せない。0 を返すと、節の改名・削除を
        # --update で黙って通してしまう。
        return 1 if failed else 0

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
