"""表の罫線の見分け方と、文字を囲むセルの枠の切り出し。

手順 3 で表の中の文字を動かすと、そのセルの四辺を罫線から切り出して文字と一緒に動かす
(`web/rpc_edit.py` の `_detach_frames`)。ここは幾何だけを受け持ち、ページを書き換えない。

         x0   x1   x2
    y0   +----+----+      罫線は、たいてい複数のセルをまたぐ 1 本の線。
         | A  | B  |      A を動かすと、A の上辺 (y0 の x0..x1) と左辺 (x0 の y0..y1) は
    y1   +----+----+      外周なので元の場所から消し、右辺 (x1) と下辺 (y1) は隣の B と
         | C  | D  |      下の C の辺でもあるので元の場所に残し、写しを動かす。
    y2   +----+----+

罫線を見つける条件 (`rule_lines`) は行の分け直し (`web/reflow.py`) と共有し、太さを変えずに
写す細い塗り (`is_thin_fill`) は拡大縮小 (`web/commands.py`) と共有する。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .document import Page
from .elements import (
    Element,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    fresh_copy,
)
from .geometry_ops import Point, Step, path_outlines

# 罫線を細い塗り矩形で描く PDF がある。短辺がこの太さ (pt) 以下で、長辺が短辺のこの倍率以上の
# 塗りだけの矩形は罫線とみなす。拡大縮小では線と同じく太さを変えず (QR のセルは正方形なので
# 当たらない)、セルの枠としては切り出せる。
# 画面のプレビュー (`scale-preview.js` の `findRules`) と同じ条件に保つ。
RULE_MAX_THICKNESS = 2.0
RULE_MIN_ASPECT = 4.0

# 線・枠線・パスの辺も含めて罫線とみなす太さの上限 (`rule_lines`)。上の細い塗りより緩い。
_DRAWN_RULE_MAX_PT = 3.0

_COVER_SLACK_PT = 1.0  # 罫線が文字の幅 (高さ) を覆うとみなす、端の足りなさの許し
_SAME_EDGE_PT = (
    2.0  # 一番近い罫線からこの距離までの罫線は、同じ辺の候補として短い方を採る
)
_REACH_PT = 0.5  # 直交する罫線が、辺の外側へこの長さ (太さの半分の先) を超えて続けば、向こうにセルがある
_MIN_PIECE_PT = 0.1  # これより短い片は作らない
_EPS = 1e-6

_SIDES = ("top", "bottom", "left", "right")
_OPPOSITE = {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}

# 切り出す区間: (長さの向きの始まり, 終わり, 元の場所に残すか)
Cut = Tuple[float, float, bool]


# ── 罫線の見分け方 ──


def is_thin_fill(el: Element) -> bool:
    """塗りだけの細い矩形 (罫線とみなす) か。"""
    if not isinstance(el, RectElement) or el.stroke not in (None, "none"):
        return False
    if el.fill in (None, "none"):
        return False
    short, long = sorted((el.rect.w, el.rect.h))
    return short <= RULE_MAX_THICKNESS and long >= short * RULE_MIN_ASPECT


def rule_lines(el: Element, vertical: bool) -> List[Rect]:
    """要素が描く横線 (`vertical` なら縦線)。斜めの線・向きの違う線・枠の無い背景の塗りには無い。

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
    return [r for r in lines if _is_thin(r, vertical)]


def _is_thin(r: Rect, vertical: bool) -> bool:
    across, along = (r.w, r.h) if vertical else (r.h, r.w)
    return across <= _DRAWN_RULE_MAX_PT and across <= along


def _box_of(points: Sequence[Point]) -> Rect:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return Rect.from_xyxy(min(xs), min(ys), max(xs), max(ys))


def _corners(el: RectElement) -> List[Step]:
    r = el.rect
    points = [(r.x, r.y), (r.x1, r.y), (r.x1, r.y1), (r.x, r.y1), (r.x, r.y)]
    return [[p] for p in points]


def is_cuttable(el: Element) -> bool:
    """セルの分だけを切り出せる罫線か。横か縦の線 1 本と、細い塗りの矩形だけ。

    パスや枠線の矩形は、1 つの要素が何本もの辺を描くので切り出さない。
    """
    if is_thin_fill(el):
        return True
    if not isinstance(el, LineElement):
        return False
    flat_x, flat_y = abs(el.x1 - el.x0) < _EPS, abs(el.y1 - el.y0) < _EPS
    return flat_x != flat_y


def _is_vertical(rule: Element) -> bool:
    if isinstance(rule, LineElement):
        return abs(rule.x1 - rule.x0) < abs(rule.y1 - rule.y0)
    return rule.rect.w < rule.rect.h


def _center(rule: Element) -> float:
    """切り出せる罫線の、太さの向きの中心 (横線なら y、縦線なら x)。"""
    vertical = _is_vertical(rule)
    if isinstance(rule, LineElement):
        return rule.x0 if vertical else rule.y0
    r = rule.rect
    return r.x + r.w / 2 if vertical else r.y + r.h / 2


def _span(rule: Element) -> Tuple[float, float]:
    """切り出せる罫線の、長さの向きの範囲 (横線なら x の範囲)。"""
    vertical = _is_vertical(rule)
    if isinstance(rule, LineElement):
        a, b = (rule.y0, rule.y1) if vertical else (rule.x0, rule.x1)
        return min(a, b), max(a, b)
    r = rule.rect
    return (r.y, r.y1) if vertical else (r.x, r.x1)


def _thickness(rule: Element) -> float:
    if isinstance(rule, LineElement):
        return rule.width
    return min(rule.rect.w, rule.rect.h)


# ── 文字を囲むセル ──


@dataclass(frozen=True)
class Cell:
    """文字を囲む 4 本の罫線と、罫線の中心で囲んだ箱。"""

    top: Element
    bottom: Element
    left: Element
    right: Element
    box: Rect


# ページの罫線の候補: (要素, 縦線か, 線の箱)
_Line = Tuple[Element, bool, Rect]


def _page_lines(page: Page) -> List[_Line]:
    return [
        (el, vertical, r)
        for el in page.live_elements()
        for vertical in (False, True)
        for r in rule_lines(el, vertical)
    ]


def find_cell(page: Page, text: TextElement) -> Optional[Cell]:
    """`text` を上下左右から囲む、切り出せる 4 本の罫線。そろわなければ None。"""
    return _cell_in(_page_lines(page), text.bbox)


def _cell_in(lines: Sequence[_Line], box: Rect) -> Optional[Cell]:
    """上下左右それぞれ、文字の幅 (高さ) を覆う一番近い罫線を採り、セルを閉じているか確かめる。"""
    picked = {side: _nearest(lines, box, side) for side in _SIDES}
    if any(el is None or not is_cuttable(el) for el in picked.values()):
        return None
    top, bottom, left, right = (picked[side] for side in _SIDES)
    cell_box = Rect.from_xyxy(
        _center(left), _center(top), _center(right), _center(bottom)
    )
    if not all(_closes(picked[side], cell_box) for side in _SIDES):
        return None
    return Cell(top, bottom, left, right, cell_box)


def _nearest(lines: Sequence[_Line], box: Rect, side: str) -> Optional[Element]:
    """`side` の側で文字を覆う罫線のうち、一番近いもの。

    一番近いものから `_SAME_EDGE_PT` までに何本かあれば、短い方を採る。少し動かした直後は、
    切り出した辺のすぐそばに元の共有の辺が残っていて、長い共有の辺を採ると隣のセルまで切ってしまう。
    """
    found = [hit for line in lines if (hit := _distance(line, box, side)) is not None]
    if not found:
        return None
    best = min(d for d, _length, _el in found)
    near = [h for h in found if h[0] <= best + _SAME_EDGE_PT]
    return min(near, key=lambda h: (h[1], h[0]))[2]


def _distance(
    line: _Line, box: Rect, side: str
) -> Optional[Tuple[float, float, Element]]:
    """罫線が `side` の側で文字を覆っていれば (文字の中心からの距離, 線の長さ, 要素)。"""
    el, vertical, r = line
    if vertical != (side in ("left", "right")):
        return None
    if vertical:  # 縦線: 長さは y、太さの向きは x
        lo, hi, need_lo, need_hi = r.y, r.y1, box.y, box.y1
        c, mid, size = r.x + r.w / 2, box.x + box.w / 2, box.w
    else:
        lo, hi, need_lo, need_hi = r.x, r.x1, box.x, box.x1
        c, mid, size = r.y + r.h / 2, box.y + box.h / 2, box.h
    if lo > need_lo + _COVER_SLACK_PT or hi < need_hi - _COVER_SLACK_PT:
        return None
    gap = (mid - c) if side in ("top", "left") else (c - mid)
    # 文字の箱の真ん中の半分を通る線 (取り消し線など) は、辺とみなさない
    if gap < size / 4:
        return None
    return gap, hi - lo, el


def _closes(rule: Element, box: Rect) -> bool:
    """罫線がセルの辺を端から端まで覆うか (下線だけ・縦線が途中で切れている、を除く)。"""
    lo, hi = _span(rule)
    want_lo, want_hi = (box.y, box.y1) if _is_vertical(rule) else (box.x, box.x1)
    slack = _COVER_SLACK_PT
    return lo <= want_lo + slack and hi >= want_hi - slack


def cells_for(page: Page, moving: Sequence[Element]) -> List[Cell]:
    """動かす文字ごとのセル。同じ 4 本の組は 1 つにまとめる。

    セルの中に動かさない要素 (罫線を除く) があるセルは捨てる。枠だけ動かすと、残した要素が枠の外に
    出てしまう。
    """
    moving_ids = {e.id for e in moving}
    lines = _page_lines(page)
    cells: Dict[Tuple[int, ...], Cell] = {}
    for el in moving:
        if not isinstance(el, TextElement):
            continue
        cell = _cell_in(lines, el.bbox)
        if cell is not None:
            key = tuple(getattr(cell, side).id for side in _SIDES)
            cells.setdefault(key, cell)
    others = [
        e for e in page.live_elements() if e.id not in moving_ids and not is_cuttable(e)
    ]
    return [c for c in cells.values() if not _holds_any(c.box, others)]


def _holds_any(box: Rect, els: Iterable[Element]) -> bool:
    """要素の箱の中心が、セルの中にあるものがあるか (表全体に敷いた背景は数えない)。"""
    for e in els:
        cx, cy = e.bbox.x + e.bbox.w / 2, e.bbox.y + e.bbox.h / 2
        if box.x < cx < box.x1 and box.y < cy < box.y1:
            return True
    return False


# ── 切り出す区間 ──


def plan_cuts(cells: List[Cell], moving_ids: Set[int]) -> Dict[int, List[Cut]]:
    """罫線の id ごとの、切り出す区間と、元の場所に残すか。

    区間はセルの角で、直交する罫線の太さの半分ずつ外へ広げる (広げないと角が欠ける)。
    並んだ 2 つのセルを一緒に動かすと、間の辺は 2 つのセルから 1 回ずつ挙がるので、1 回の
    切り出しにまとめ、元の場所には残さない。既に動かす対象に入っている罫線は切り出さない。
    """
    by_rule: Dict[int, List[Tuple[float, float, str, Cell]]] = {}
    for cell in cells:
        for side in _SIDES:
            rule = getattr(cell, side)
            if rule.id in moving_ids:
                continue
            lo, hi = _cut_span(cell, side)
            by_rule.setdefault(rule.id, []).append((lo, hi, side, cell))
    return {rule_id: _rule_cuts(entries) for rule_id, entries in by_rule.items()}


def _cut_span(cell: Cell, side: str) -> Tuple[float, float]:
    """`side` の辺の、長さの向きの区間 (角で直交する罫線の太さの半分ずつ広げる)。"""
    if side in ("top", "bottom"):
        a, b = cell.left, cell.right
    else:
        a, b = cell.top, cell.bottom
    return _center(a) - _thickness(a) / 2, _center(b) + _thickness(b) / 2


def _rule_cuts(entries: List[Tuple[float, float, str, Cell]]) -> List[Cut]:
    """1 本の罫線に挙がった区間を、切り出しの並びにする。向かい合う側から挙がった区間は 1 つにまとめる。"""
    cuts: List[Cut] = []
    used: Set[int] = set()
    for i, (lo, hi, side, cell) in enumerate(entries):
        if i in used:
            continue
        j = _facing(entries, i)
        if j is not None:
            used.add(j)
            cuts.append((min(lo, entries[j][0]), max(hi, entries[j][1]), False))
            continue
        cuts.append((lo, hi, _reaches_out(cell, side)))
    return cuts


def _facing(entries: List[Tuple[float, float, str, Cell]], i: int) -> Optional[int]:
    """i 番目と向かい合う側 (自分の下辺に対する相手の上辺) から挙がり、半分以上重なる区間の番号。"""
    lo, hi, side, _cell = entries[i]
    for j, (a, b, other, _c) in enumerate(entries):
        if j <= i or other != _OPPOSITE[side]:
            continue
        if min(hi, b) - max(lo, a) >= min(hi - lo, b - a) / 2:
            return j
    return None


def _reaches_out(cell: Cell, side: str) -> bool:
    """辺の向こうにもセルがあるか。辺の両端で直交する罫線のどちらかが、辺の外側へ続いていれば、ある。"""
    rule = getattr(cell, side)
    edge = _center(rule)
    margin = _thickness(rule) / 2 + _REACH_PT
    ends = (
        (cell.left, cell.right)
        if side in ("top", "bottom")
        else (cell.top, cell.bottom)
    )
    for end in ends:
        lo, hi = _span(end)
        if side in ("top", "left") and lo < edge - margin:
            return True
        if side in ("bottom", "right") and hi > edge + margin:
            return True
    return False


# ── 切り出し ──


def split_rule(
    rule: Element, cuts: List[Cut], new_id: Callable[[], int]
) -> Tuple[List[Element], List[Element]]:
    """罫線 1 本を (元の場所に残る片, 動かす片) に分ける。`rule` は書き換えない。

    残す区間 (`keep`) は元の場所にも残し、残さない区間は元の線から抜く。元の要素の id を持つ片は
    1 つだけで、残る片があればその先頭、無ければ動かす片の先頭になる (呼び手がその要素を縮める)。
    ほかは新しい id の写しで、z は元と同じ。

        元の線   |-----------------------------|
        cuts            [===keep===]  [==no==]
        残る片   |----------------------|      |---|   (先頭が元の id)
        動かす片        [==========]  [======]          (新しい id)
    """
    start, end = _span(rule)
    moves = [(max(lo, start), min(hi, end)) for lo, hi, _keep in cuts]
    moves = [(a, b) for a, b in moves if b - a >= _MIN_PIECE_PT]
    removed = [(max(lo, start), min(hi, end)) for lo, hi, keep in cuts if not keep]
    stays = [
        (a, b) for a, b in _complement(start, end, removed) if b - a >= _MIN_PIECE_PT
    ]
    ids = [rule.id] + [new_id() for _ in range(len(stays) + len(moves) - 1)]
    pieces = [_piece(rule, a, b, i) for (a, b), i in zip(stays + moves, ids)]
    return pieces[: len(stays)], pieces[len(stays) :]


def _complement(
    start: float, end: float, removed: List[Tuple[float, float]]
) -> List[Tuple[float, float]]:
    """start..end から `removed` の区間を抜いた残り。"""
    out: List[Tuple[float, float]] = []
    pos = start
    for a, b in sorted(removed):
        if a > pos:
            out.append((pos, a))
        pos = max(pos, b)
    if pos < end:
        out.append((pos, end))
    return out


def _piece(rule: Element, a: float, b: float, el_id: int) -> Element:
    """罫線の長さの向きを a..b に切った写し。太さの向きと見た目は元のまま。"""
    vertical = _is_vertical(rule)
    start, end = _span(rule)
    piece = fresh_copy(rule)
    piece.id = el_id
    piece.bbox = _along(rule.bbox, vertical, a - start, b - end)
    if isinstance(piece, RectElement):
        piece.rect = _along(rule.rect, vertical, a - start, b - end)
        return piece
    forward = (rule.y0 <= rule.y1) if vertical else (rule.x0 <= rule.x1)
    first, last = (a, b) if forward else (b, a)
    if vertical:
        piece.y0, piece.y1 = first, last
    else:
        piece.x0, piece.x1 = first, last
    if rule.dash is not None:
        # 破線の模様が元の線と同じ位置に来るよう、描き始めの点が進んだ分だけ模様を送る
        advanced = (a - start) if forward else (end - b)
        piece.dash = dataclasses.replace(rule.dash, offset=rule.dash.offset + advanced)
    return piece


def _along(r: Rect, vertical: bool, d_lo: float, d_hi: float) -> Rect:
    """矩形の長さの向きの始まりを d_lo、終わりを d_hi だけずらす。"""
    if vertical:
        return Rect(r.x, r.y + d_lo, r.w, r.h - d_lo + d_hi)
    return Rect(r.x + d_lo, r.y, r.w - d_lo + d_hi, r.h)
