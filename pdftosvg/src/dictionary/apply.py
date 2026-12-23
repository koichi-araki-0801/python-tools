"""ヘッダ検出と辞書の適用。

PDF には意味的な「表ヘッダ」が無いため、ヒューリスティックで is_header を推定する
(太字、または最上段の行バンド)。取りこぼしは UI から手動トグルで救済する。
ここは「置換案 (_Replacement) のリスト」を返すだけで、反映は `web/commands.py` の
`ReplaceTextCommand` が行う (Undo できるように)。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import List, Optional, Sequence, Tuple

from model.document import Page
from model.elements import (
    DictMatch,
    Rect,
    TextElement,
)
from model.text_style import is_hand_worded, is_joined_raw
from model.text_wrap import CJK_CHAR, element_overflow, layout_box, target_overflow

from dictionary.store import DictionaryStore

_TOP_BAND_RATIO = 0.25  # ページ上端からこの割合内の最初の行をヘッダ候補とする
_ROW_TOLERANCE = 3.0  # 同一行とみなす baseline の許容差(pt)

# 折返しヘッダ (複数行に分割されたセル) を 1 語として連結照合するためのしきい値。
# PyMuPDF は折返し各行を別 span = 別 TextElement に分けるため、縦に隣接する
# 同一列・同一サイズの要素を 1 グループに束ねて辞書を引く (照合と置換のときだけ
# 連結し、描くときは行ごとの <text> のまま)。
_COLUMN_OVERLAP_RATIO = 0.5  # 同一列とみなす bbox 横方向オーバーラップ率 (狭い方基準)
# 縦隣接とみなす baseline 差 (フォントサイズ比)。折返し leading は実測で font*1.0〜1.2
# が標準。表の行ピッチ (= 別行のセル) を巻き込んで誤連結しないよう上限を 1.3 に絞る。
_LINE_GAP_RATIO = 1.3
_FONT_SIZE_TOL = 0.5  # 同一スタイルとみなす font_size 許容差(pt)
_STRETCH_TOL = 1e-6  # 同一スタイルとみなす stretch_x の許容差 (計算の誤差の分だけ)

# `_wrap_groups` の走査上限。要素は y 昇順に並ぶので通常は「縦ギャップが上限を超えた」
# 時点で打ち切れるが、**同じ y 帯へ大量の要素を並べる**細工ページでは打ち切りが効かず
# 全要素 x 全要素の走査に戻る (1 ページ 10 万 span で約 5e9 回)。そこで 1 要素あたりの
# 走査数を切り、超えたら**折返し探索を諦める** (グループ化の精度が落ちるだけで、置換も
# 描画も成立する = degrade)。実ページで折返しの相手は数百要素以内に必ず現れる。
MAX_WRAP_SCAN = 1024
# 並べ替えキーが `round(origin_y, 1)` なので、走査順の `origin_y` は最大 0.1 だけ前後
# しうる。打ち切り判定にはこの分を足し、**本当の追随候補を切り落とさない**側へ倒す。
_GAP_SORT_EPS = 0.1


@dataclass
class _Replacement:
    element: TextElement
    source: str
    target: str
    # 置換語が収め先の箱を超える恐れ ("width_overflow" / "height_overflow")
    warning: Optional[str]
    # 折り返した行をまとめて置き換えるときの、2 行目以降 (隠す) と、先頭の行へ書く項目
    extras: Sequence[TextElement] = ()
    layout: Optional[dict] = None


def wrap_fields(group: Sequence[TextElement]) -> dict:
    """上から下へ並ぶ行 `group` を 1 つの文字にまとめるとき、先頭の行へ書く項目 (項目名 -> 値)。

    箱は全行を包む範囲。縦は最終行のベースラインに下揃えし、横は元の行の揃えを引き継ぐ。行の間隔・
    1 行目の位置・行数は、複数行で描くとき (`svg_exporter.py` の `line_ys`) に使う。
    """
    first, last = group[0].origin_y, group[-1].origin_y
    return {
        "bbox": Rect.around([t.bbox for t in group]),
        "origin_y": last,
        "wrap_align": _detect_wrap_align(group),
        "line_pitch": (last - first) / (len(group) - 1),
        "wrap_first_baseline": first,
        "wrap_line_count": len(group),
    }


def _detect_wrap_align(group: List[TextElement]) -> str:
    """折返し各行の bbox から元の水平揃えを推定する ("left"/"center"/"right")。

    左端・中央・右端それぞれの行間ばらつき (max-min) を比べ、最も揃っている辺を
    元の揃えとみなす。全行同幅などの同点は左揃えを既定とする。
    """
    lefts = [t.bbox.x for t in group]
    centers = [(t.bbox.x + t.bbox.x1) / 2 for t in group]
    rights = [t.bbox.x1 for t in group]
    spreads = [
        ("left", max(lefts) - min(lefts)),
        ("center", max(centers) - min(centers)),
        ("right", max(rights) - min(rights)),
    ]
    return min(spreads, key=lambda kv: kv[1])[0]


def _text_elements(page: Page) -> List[TextElement]:
    # 手動の上書き (`manual_cover`) は利用者が手順 3 で置いたもので辞書由来ではないため、
    # 折返し連結・置換候補のどちらの対象からも外す (`rpc_common._page_match_counts`
    # の除外と対で保つ)。
    return [
        e
        for e in page.elements
        if isinstance(e, TextElement) and not e.deleted and not e.manual_cover
    ]


def _x_overlap_ratio(a: TextElement, b: TextElement) -> float:
    ov = min(a.bbox.x1, b.bbox.x1) - max(a.bbox.x, b.bbox.x)
    narrow = min(a.bbox.w, b.bbox.w)
    return ov / narrow if (ov > 0 and narrow > 0) else 0.0


def is_wrap_follower(
    top: TextElement, below: TextElement, gap_ratio: float = _LINE_GAP_RATIO
) -> bool:
    """below が top の直下に折り返された同一セルの続き行とみなせるか。"""
    gap = below.origin_y - top.origin_y
    if not 0 < gap <= max(top.font_size, below.font_size) * gap_ratio:
        return False
    if _x_overlap_ratio(top, below) < _COLUMN_OVERLAP_RATIO:
        return False
    return (
        abs(top.font_size - below.font_size) <= _FONT_SIZE_TOL
        and abs(top.stretch_x - below.stretch_x) <= _STRETCH_TOL
    )


def _wrap_groups(texts: List[TextElement]) -> List[List[TextElement]]:
    """縦に折り返された同一列・同一スタイルの要素を上→下のグループに束ねる。

    単独行は要素 1 個のグループになる (= 連結対象外)。向きのある文字 (`rotation != 0`) は
    縦に並んでも折返しではないので、横書きの走査 (`_horizontal_wrap_groups`) に入れず
    単独のグループにする。グループは先頭要素の並び (y 昇順、同じ y なら x 昇順) の順に返す。
    """
    ordered = sorted(texts, key=lambda t: (round(t.origin_y, 1), t.origin_x))
    # 行をつないだ文字は、隠した行を自分で持っている。ほかの行とまとめると、その控えが食い違う。
    horizontal = [t for t in ordered if t.rotation == 0 and not t.reflow]
    by_head = {id(g[0]): g for g in _horizontal_wrap_groups(horizontal)}
    groups: List[List[TextElement]] = []
    for t in ordered:
        if t.rotation != 0 or t.reflow:
            groups.append([t])
        elif id(t) in by_head:
            groups.append(by_head[id(t)])
    return groups


def _horizontal_wrap_groups(ordered: List[TextElement]) -> List[List[TextElement]]:
    """`_wrap_groups` の横書きの部分。``ordered`` は横書きの要素だけを並べ替えたもの。

    走査量の上限が要点である。要素ごとに `ordered[i + 1:]` を**毎回スライスして
    全部見る**素朴な走査だと、ページ内テキスト要素数 n に対して n^2/2 回の判定 + 同数の
    リストコピーになる。n は PDF 作成者が決める値で上限が無く、再適用ボタンは
    `server.lock` を握ったまま走るのでアプリ全体が固まる。対策は 3 つ:
    ①スライスをやめて添字で回す ②y 昇順である性質を使い、縦ギャップが上限を超えた
    時点で打ち切る ③それでも効かない「同じ y 帯に大量の要素」は `MAX_WRAP_SCAN` で
    諦める。①②は結果が変わらない純粋な高速化で、劣化しうるのは③だけである。

    打ち切りの上限には**残り候補の最大 font_size** を使う。追随判定
    (`is_wrap_follower`) の許容ギャップが `max(cur, u)` の font_size 基準であるため、
    残りに存在しうる最大サイズで押さえれば追随候補を取りこぼさない。
    """
    n = len(ordered)
    if n == 0:
        return []
    # suffix_max_font[j] = ordered[j:] の最大 font_size (打ち切り上限の材料)。
    suffix_max_font = [0.0] * (n + 1)
    for j in range(n - 1, -1, -1):
        suffix_max_font[j] = max(ordered[j].font_size, suffix_max_font[j + 1])

    used = [False] * n
    groups: List[List[TextElement]] = []
    for i in range(n):
        if used[i]:
            continue
        cur = ordered[i]
        group = [cur]
        used[i] = True
        j = i + 1
        scanned = 0
        while j < n and scanned < MAX_WRAP_SCAN:
            u = ordered[j]
            limit = max(cur.font_size, suffix_max_font[j]) * _LINE_GAP_RATIO
            if u.origin_y - cur.origin_y > limit + _GAP_SORT_EPS:
                break  # 以降はさらに下 = どれも追随になりえない
            scanned += 1
            if not used[j] and is_wrap_follower(cur, u):
                group.append(u)
                used[j] = True
                cur = u
            j += 1
        groups.append(group)
    return groups


def detect_headers(page: Page) -> None:
    """is_header を推定して各 TextElement に設定する。"""
    all_texts = _text_elements(page)
    # 見出しは横書きの行の概念。向きのある文字は候補に入れない。
    for t in all_texts:
        if t.rotation != 0:
            t.is_header = False
    texts = [t for t in all_texts if t.rotation == 0]
    if not texts:
        return

    # 最上段の行バンド (top band 内で最小 y のクラスタ)
    band_limit = page.height_pt * _TOP_BAND_RATIO
    top_candidates = [t for t in texts if t.origin_y <= band_limit]
    top_row_ys: List[float] = []
    if top_candidates:
        min_y = min(t.origin_y for t in top_candidates)
        top_row_ys = [
            t.origin_y
            for t in top_candidates
            if abs(t.origin_y - min_y) <= _ROW_TOLERANCE
        ]

    for t in texts:
        in_top_row = any(abs(t.origin_y - y) <= _ROW_TOLERANCE for y in top_row_ys)
        t.is_header = bool(t.bold or in_top_row)

    # 折返しヘッダ: 先頭行がヘッダのグループは後続行も is_header にする
    # (top band 判定だと 2 行目以降は baseline がずれて取りこぼすため)。
    for group in _wrap_groups(texts):
        if group[0].is_header:
            for t in group:
                t.is_header = True


# 行の境目で空白をはさまない文字 (和文のほか)
_NO_SPACE_BEFORE = tuple(")]},.:;!?%")
_NO_SPACE_AFTER = tuple("([{$¥€£△▲")
_WORD_HYPHEN = re.compile(r"[A-Za-z0-9]-$")


def join_lines(parts: Sequence[str]) -> str:
    """折り返した行を 1 つの文につなぐ。欧文と数字の境目にだけ空白をはさむ。

    数字どうしも空白を空ける。桁の続きか別の値かは見分けられず、詰めると別の数になるため
    (`1,234` と `5,678`)。
    """
    out = ""
    for part in (p.strip() for p in parts):
        out += (" " if _needs_space(out, part) else "") + part
    return out


def _needs_space(left: str, right: str) -> bool:
    if not left or not right or any(_is_wide(c) for c in (left[-1], right[0])):
        return False
    if left.endswith(_NO_SPACE_AFTER) or _WORD_HYPHEN.search(left):
        return False
    return not right.startswith(_NO_SPACE_BEFORE)


def _is_wide(c: str) -> bool:
    return unicodedata.east_asian_width(c) in "WF" or bool(CJK_CHAR.match(c))


def _lookup_joined(
    store: DictionaryStore, parts: Sequence[str]
) -> Optional[Tuple[str, str]]:
    """折り返した行 `parts` をつないで辞書を引き、一致した (元の語, 訳) を返す。

    引くのは「連結」の印のある語だけ (`lookup_wrap`)。1 行で登録した語が偶然つないだ形と一致して、
    2 行をまとめてしまわないため。`join_lines` の形のほか、詰めた形と空白の形で登録した語にも当てる。
    """
    parts = [p.strip() for p in parts]
    for joined in (join_lines(parts), "".join(parts), " ".join(parts)):
        target = store.lookup_wrap(joined)
        if target is not None:
            return joined, target
    return None


def joined_candidate(
    page: Page, element: TextElement, join_wrapped: bool = False
) -> Tuple[str, bool]:
    """`element` の辞書 source 候補と「連結したか」を返す (UI の取り込み用)。

    `join_wrapped=True` のとき、折返しグループをマッチャ (`_wrap_groups` /
    `_lookup_joined`) と同じ束ね方で連結する。行をつないだ文字は、その文を「連結」の語として返す。返り値をそのまま辞書へ登録すれば
    複数行にまたがる 1 文 (折返しセル) に再適用で一致する。第 2 要素の連結印は
    登録エントリの `joined` フラグ (連結照合の対象にするか) の記録に使う。
    `join_wrapped=False` (既定)・単独行はクリック行のテキストをそのまま返す。
    """
    if not join_wrapped:
        return element.text.strip(), False
    texts = _text_elements(page)
    for group in _wrap_groups(texts):
        if any(t is element for t in group):
            if len(group) < 2:
                return element.text.strip(), is_joined_raw(element)
            return join_lines([t.text for t in group]), True
    return element.text.strip(), False


def _has_hand_edit(group: List[TextElement]) -> bool:
    return any(is_hand_worded(t) for t in group)


def _joined_parts(page: Page, el: TextElement) -> List[str]:
    """つないだ文字 `el` の、つなぐ前の行の文言。"""
    info = el.dict_revert
    hidden = {e.id: e for e in page.elements if e.id in info.extra_ids}
    return [info.text, *(hidden[i].text for i in info.extra_ids if i in hidden)]


def plan_replacements(page: Page, store: DictionaryStore) -> List[_Replacement]:
    """辞書に一致する置換案を列挙する (実際の書き換えはしない)。ヘッダ・本文を問わない。"""
    plans: List[_Replacement] = []
    texts = _text_elements(page)
    consumed: set = set()

    # 折返し連結照合 (要素単位より優先)。一致は連結由来エントリのみ (`_lookup_joined`
    # 参照)。連結で一致しなければグループを解き、
    # 各行を 1 つずつ照合する。
    for group in _wrap_groups(texts):
        if len(group) < 2:
            continue
        hit = _lookup_joined(store, [t.text for t in group])
        if hit is None:
            continue
        source, target = hit
        top = group[0]
        # 手で文言を決めた要素 (`is_hand_worded`) は利用者が決めた文言と値を持つので置換し直さない。
        # グループは一致したときと同じく使用済みにし、隣の行の単独照合の結果を変えない。
        if target != top.text and not _has_hand_edit(group):
            layout = wrap_fields(group)
            warning = target_overflow(
                target,
                top.font_size,
                # 置換後は先頭行の伸び率のまま、全行の範囲へ組む
                layout_box(replace(top, bbox=layout["bbox"])),
                layout["line_pitch"],
                auto=True,
                max_lines=len(group),
            )
            plans.append(_Replacement(top, source, target, warning, group[1:], layout))
        for t in group:
            consumed.add(id(t))

    for el in texts:
        if id(el) in consumed or is_hand_worded(el):
            continue
        source, target = el.text, store.lookup(el.text)
        if target is None and is_joined_raw(el):
            source, target = _lookup_joined(store, _joined_parts(page, el)) or (
                source,
                None,
            )
        if target is not None and target != el.text:
            placed = replace(el, text=target, dict_match=DictMatch(source, target))
            plans.append(_Replacement(el, source, target, element_overflow(placed)))
    return plans
