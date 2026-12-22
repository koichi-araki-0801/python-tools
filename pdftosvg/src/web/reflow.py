"""行の分け直し: 折り返した文字の幅を変え、字を伸ばさずに行を組み直す。

手順 3「移動・編集」で左右の辺のつまみを引いたときに使う。できることは 2 つ。

- 折り返しの行情報 (`wrap_align`) を持つ文字の幅を変える。
- PDF に元からある 2 行以上を選んでいれば、先に 1 つの文字へつなぐ。

何行になるかは描くときに `model/text_wrap.py` の `element_layout` が決める。ここは、分け直せる選択か
(`can_reflow`)、新しい幅 (`fit_width`)、書き換える項目 (`ReflowCommand`) だけを受け持つ。
"""

from __future__ import annotations

import unicodedata
from typing import List, Sequence, Tuple

from dictionary.apply import is_wrap_follower, wrap_fields
from model.document import Page
from model.elements import (
    Element,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    revert_info_of,
)
from model.fonts import estimate_text_width
from model.geometry_ops import Point, Step, path_outlines
from model.text_style import draw_size, is_raw_text
from model.text_wrap import element_lines

from web.commands import ChangeCommand

# 続き行とみなす行間の上限 (字の大きさの倍数)。利用者が自分で選んだ行なので、辞書の自動の連結
# (`dictionary/apply.py` の `_LINE_GAP_RATIO`) より緩くし、行間の広い本文も通す。
_PICKED_GAP_RATIO = 2.0

# 行の間の罫線の見分け方。見る高さは、上の行の下線のすぐ下から、下の行の字の上の方まで (字の上端に
# 食い込んで引かれた罫線も拾う)。上の 2 つは、ベースラインからの距離 (字の大きさの倍数)。
_UNDERLINE_RATIO = 0.2
_RULE_BOTTOM_RATIO = 0.6
_RULE_MAX_PT = 3.0  # 罫線の太さの上限
_RULE_GAP_PT = (
    3.0  # この幅までの切れ目は、続いた線とみなす (点線や、列ごとに分かれた罫線)
)
_RULE_COVER_RATIO = 0.5  # 横線が文字の幅のこの割合以上に掛かれば、罫線とみなす

# 実際の幅 / 見積もりの幅の範囲。壊れた箱の幅で行分けが崩れないように抑える。
_ADVANCE_RATIO_MIN = 0.5
_ADVANCE_RATIO_MAX = 1.5


# ── 分け直せる選択か ──


def can_reflow(page: Page, els: Sequence[Element]) -> bool:
    """左右の辺で行を分け直せる選択か。"""
    if len(els) == 1:
        return _is_wrapped_text(els[0])
    return _is_picked_run(page, els)


def _is_wrapped_text(el: Element) -> bool:
    """折り返しの行情報を持つ 2 行以上の文字か。

    一度分け直した文字は、1 行になっていてもよい (狭めれば 2 行に戻せるように)。
    「文字追加」の文字は、専用のハンドルが行を分け直すので対象にしない。
    """
    if not isinstance(el, TextElement) or el.manual_cover or el.rotation != 0:
        return False
    if el.wrap_align is None:
        return False
    return el.reflow or len(element_lines(el)) > 1


def _is_picked_run(page: Page, els: Sequence[Element]) -> bool:
    """上から下へ 1 列に並ぶ元の文字だけで、1 つの文の続き行とみなせるか。

    行の間に横の罫線があれば、表の別の行なのでつながない。
    """
    if len(els) < 2 or not all(_is_plain_line(e) for e in els):
        return False
    run = sorted(els, key=lambda e: e.origin_y)
    pairs = list(zip(run, run[1:]))
    if not all(
        _look(a) == _look(b) and is_wrap_follower(a, b, _PICKED_GAP_RATIO)
        for a, b in pairs
    ):
        return False
    return not any(_has_rule_between(page, a, b) for a, b in pairs)


def _is_plain_line(el: Element) -> bool:
    """PDF に元からある横書きの 1 行で、まだ何にもつないでいないか。"""
    if not isinstance(el, TextElement) or not is_raw_text(el):
        return False
    if el.invisible or el.rotation != 0:
        return False
    return el.wrap_align is None and el.dict_revert is None


def _look(el: TextElement) -> tuple:
    """つなぐ行どうしで揃っているべき見た目。元の書体名は含めない (表に無い書体は、同じ 1 つの
    書体でも、和文の行と英数字だけの行で別の名前に置き換わる)。"""
    return el.weight, el.italic, el.color, el.manual_style, el.cover_box


def _has_rule_between(page: Page, above: TextElement, below: TextElement) -> bool:
    """上下に並ぶ 2 行の間を、横の罫線が仕切っているか。

    ABCDEFG      <- above
    ___ ___      <- 横線。短く分かれていても、合わせた幅で判定する
    HIJKLMN      <- below
    """
    text = Rect.around([above.bbox, below.bbox])
    top = above.origin_y + above.font_size * _UNDERLINE_RATIO
    bottom = below.origin_y - below.font_size * _RULE_BOTTOM_RATIO
    spans = sorted(
        (max(text.x, line.x), min(text.x1, line.x1 + _RULE_GAP_PT))
        for el in page.live_elements()
        if el.bbox.touches(text)
        for line in _horizontal_lines(el)
        if top < line.y + line.h / 2 < bottom
    )
    covered, end = 0.0, text.x
    for x0, x1 in spans:  # 重なる所は 1 回だけ数える
        covered += max(0.0, x1 - max(x0, end))
        end = max(end, x1)
    return covered >= text.w * _RULE_COVER_RATIO


def _horizontal_lines(el: Element) -> List[Rect]:
    """要素が描く横線。斜めの線・縦線・枠の無い背景の塗りには無い。

    表の罫線は、線・細く塗った四角・枠線・それらを 1 つにまとめたパスのどれでも描かれる。曲線は
    制御点も含めた箱で見て、両端だけが同じ高さの弧を除く。
    """
    if isinstance(el, LineElement):
        lines = [el.bbox]
    elif isinstance(el, (RectElement, PathElement)):
        is_path = isinstance(el, PathElement)
        outlines = path_outlines(el.d) if is_path else [_corners(el)]
        if el.stroke and el.stroke != "none":
            sides = [[a[-1], *b] for line in outlines for a, b in zip(line, line[1:])]
        else:  # 塗りだけなら、図形ごと細いものが罫線
            sides = [[p for step in line for p in step] for line in outlines]
        lines = [_box_of(points) for points in sides]
    else:
        return []
    return [r for r in lines if r.h <= _RULE_MAX_PT and r.h <= r.w]


def _box_of(points: Sequence[Point]) -> Rect:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return Rect.from_xyxy(min(xs), min(ys), max(xs), max(ys))


def _corners(el: RectElement) -> List[Step]:
    r = el.rect
    points = [(r.x, r.y), (r.x1, r.y), (r.x1, r.y1), (r.x, r.y1), (r.x, r.y)]
    return [[p] for p in points]


# ── 新しい幅 ──


def fit_width(
    els: Sequence[TextElement], u: Rect, page_w: float, x0: float, x1: float
) -> Tuple[float, float]:
    """引き直した横の範囲 (x0, x1) をページ内に収め、1 文字分より狭くしない。`u` は今の箱。

    狭すぎるときは、引いていない側の辺を動かさない。もとからはみ出している端は押し戻さない。
    """
    least = max(draw_size(e) * e.stretch_x for e in els)
    x0 = max(min(0.0, u.x), x0)
    x1 = min(max(page_w, u.x1), x1)
    if x1 - x0 >= least:
        return x0, x1
    if abs(x0 - u.x) > abs(x1 - u.x1):  # 左の辺を引いた
        return x1 - least, x1
    return x0, x0 + least


# ── 書き換え ──


class ReflowCommand(ChangeCommand):
    """箱を横 x0〜x1 に引き直し、行を分け直した印 (`reflow`) を付ける。

    2 つ以上の行を渡すと、先頭の 1 つ (`head`) につないで残り (`extras`) を隠す。つなぐ前の行は
    `dict_revert` に持つので、「元の文字に戻す」で元の場所に戻る。
    """

    def __init__(self, page: Page, els: Sequence[TextElement], x0: float, x1: float):
        if not can_reflow(page, els):
            raise ValueError("この選択は行を分け直せません。")
        super().__init__(page)
        run = sorted(els, key=lambda e: e.origin_y)
        self.head: TextElement = run[0]
        self.extras: List[TextElement] = run[1:]
        fields = _join_fields(run) if self.extras else {}
        box = fields.get("bbox", self.head.bbox)
        fields.update(bbox=Rect(x0, box.y, x1 - x0, box.h), reflow=True)
        self._set(self.head, **fields)
        for ex in self.extras:
            self._set(ex, deleted=True)


def _join_fields(run: Sequence[TextElement]) -> dict:
    """行 `run` を 1 つにつなぐとき、先頭の行へ書く項目 (項目名 -> 値)。"""
    return {
        **wrap_fields(run),
        "text": _join_visible([t.text for t in run]),
        # 元の文字もつないだ文にする (手で直した扱いにならず、辞書の候補に残る)
        "original_text": _join_visible([t.original_text for t in run]),
        "advance_ratio": _advance_ratio(run),
        "dict_revert": revert_info_of(run[0], run[1:]),
    }


def _join_visible(parts: Sequence[str]) -> str:
    """描く文としてつなぐ。欧文どうしの境目にだけ空白をはさむ。"""
    out = ""
    for part in (p.strip() for p in parts):
        out += (" " if _needs_space(out, part) else "") + part
    return out


def _needs_space(left: str, right: str) -> bool:
    """行の境目に空白をはさむか。桁の続き (`10,` と `000`) は詰める。"""
    if not left or not right:
        return False
    a, b = left[-1], right[0]
    if any(unicodedata.east_asian_width(c) in ("W", "F") for c in (a, b)):
        return False
    return not (b.isdigit() and (a.isdigit() or a in ",."))


def _advance_ratio(run: Sequence[TextElement]) -> float:
    """元の行の実際の幅 / 見積もりの幅。行分けの見積もりを、元の PDF の字幅に合わせる。"""
    real = sum(t.bbox.w / t.stretch_x for t in run)
    guess = sum(estimate_text_width(t.original_text, t.font_size) for t in run)
    if real <= 0 or guess <= 0:
        return 1.0
    return min(_ADVANCE_RATIO_MAX, max(_ADVANCE_RATIO_MIN, real / guess))
