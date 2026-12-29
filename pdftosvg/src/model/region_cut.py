"""囲んだ範囲の中の線だけを切り取る (手順 3 の範囲削除と、囲んで選んだものの移動)。

表の罫線は、左端から右端まで 1 本の線や、全部の罫線をまとめた 1 つのパスで描かれていることが多い。
範囲にかかった要素を丸ごと消すと、残したい列の罫線まで消えるので、範囲の境目で切る。

        area         +=======+
        el      -----+-------+-----        残す線: 左右の 2 本
                     |       |             切り取る線: 真ん中 (消すか、動かす)
                     +=======+

ここは幾何だけを受け持ち、ページを書き換えない (差し替えは `web/rpc_edit.py`)。
"""

from __future__ import annotations

import dataclasses
import math
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from .cell_frame import box_of, is_painted, outline_rect
from .elements import (
    Dash,
    Element,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    fresh_copy,
)
from .geometry_ops import Point, Step, outlines_d, path_outlines, rect_d

# 罫線とみなす塗りの太さの上限 (pt)。これより太い塗りは、行の帯や背景として残す
_FILL_RULE_MAX_PT = 3.0
_MIN_PIECE_PT = 0.1  # これより短い片は作らない
_CURVE_SAMPLES = 32  # 曲線が範囲の境目を横切る所を探すときの、区間の数
_BISECTIONS = 30
_SAME_PT = 1e-6  # 2 点がこれより近ければ同じ点とみなす

# ひと続きの線。`path_outlines` と同じく、先頭が始点で、あとは直線 1 点か曲線 3 点
_Chain = List[Step]
# 切った線の 1 本: (範囲の中か, 元の線の始点からの長さ, 線)
_Run = Tuple[bool, float, _Chain]
# 切り取りの結果: (元の要素と差し替える片の並び, そのうち範囲の中の片)
_Cut = Tuple[List[Element], List[Element]]
# いくつかの範囲で切った結果: (差し替える片の並び。切らなければ空, 範囲ごとの、中の片)
_Cuts = Tuple[List[Element], List[List[Element]]]


def _cut_one(
    el: Element, area: Rect, new_id: Callable[[], int], min_share: float
) -> Optional[_Cut]:
    """範囲 `area` に入る線を切り取る。`el` は書き換えない。

    線が範囲に入らなければ、片はどちらも空。手で置いた枠線は、後から太さを変えられるように
    切らずに None を返す。画像と、罫線より太い塗りは切らない (背景やスキャン画像を失わないため)。
    残す片の先頭は元の id を持つ。
    """
    if isinstance(el, LineElement):
        kept, gone = _cut_line(el, area, min_share)
    elif isinstance(el, (RectElement, PathElement)):
        kept, gone = _cut_shape(el, area, min_share)
    else:
        return [], []
    if not gone:
        return [], []
    if getattr(el, "manual_border", False):
        return None
    for piece in gone:
        if hasattr(piece, "frame_for"):
            piece.frame_for = None
        piece.follows = None
    pieces = kept + gone
    pieces[0].id = el.id
    for piece in pieces[1:]:
        piece.id = new_id()
    return pieces, gone


def cut_out(
    el: Element,
    areas: Sequence[Rect],
    new_id: Callable[[], int],
    min_shares: Optional[Sequence[float]] = None,
) -> Optional[_Cuts]:
    """いくつかの範囲 `areas` のどれかに入る線を切り取る。範囲が重なっていても、線は 1 回だけ切る。

    1 つ目の範囲で切り、残った片を次の範囲で切っていく。切る決まりは `_cut_one` と同じで、手で置いた
    枠線は None を返す。範囲に入る所が、範囲の幅と高さのどちらの `min_shares` (範囲ごとの割合。省けば
    0) 倍にも届かない線は、かすっただけとみなして切らない。
    """
    kept: List[Element] = [el]
    insides: List[List[Element]] = []
    for area, min_share in zip(areas, min_shares or [0.0] * len(areas)):
        rest: List[Element] = []
        taken: List[Element] = []
        for piece in kept:
            cut = _cut_one(piece, area, new_id, min_share)
            if cut is None:
                return None
            pieces, inside = cut
            taken += inside
            rest += [p for p in pieces if p not in inside] if inside else [piece]
        kept = rest
        insides.append(taken)
    gone = [piece for inside in insides for piece in inside]
    return (kept + gone if gone else []), insides


def _cut_line(el: LineElement, area: Rect, min_share: float) -> _Cut:
    runs = _cut_chain([[(el.x0, el.y0)], [(el.x1, el.y1)]], area, min_share, el.dash)
    kept = [_line(el, start, chain) for is_in, start, chain in runs if not is_in]
    return kept, [_line(el, start, chain) for is_in, start, chain in runs if is_in]


def _line(el: LineElement, start: float, chain: _Chain) -> LineElement:
    piece = fresh_copy(el)
    (piece.x0, piece.y0), (piece.x1, piece.y1) = chain[0][-1], chain[-1][-1]
    piece.bbox = box_of([chain[0][-1], chain[-1][-1]])
    piece.dash = _shifted(el.dash, start)
    return piece


def _shifted(dash: Optional[Dash], start: float) -> Optional[Dash]:
    """破線の模様が元の線と同じ位置に来るよう、切り口までの長さ `start` だけ模様を送る。"""
    if dash is None:
        return None
    return dataclasses.replace(dash, offset=dash.offset + start)


def _cut_shape(el: Element, area: Rect, min_share: float) -> _Cut:
    """矩形かパスを切る。枠線は境目で切り、塗りは罫線の太さの矩形だけを切る。"""
    d = _rect_outline(el.rect) if isinstance(el, RectElement) else el.d
    outlines = path_outlines(d)
    if not is_painted(el.stroke):
        return _cut_fill(el, outlines, area, min_share)
    runs = [
        run for chain in outlines for run in _cut_chain(chain, area, min_share, el.dash)
    ]
    if not any(is_in for is_in, _start, _chain in runs):
        return [], []
    kept: List[Element] = []
    gone: List[Element] = []
    if is_painted(el.fill):  # 塗りは枠線と別の要素に分け、罫線の太さの所だけを切る
        fill = fresh_copy(el)
        fill.stroke = None
        kept, gone = _cut_fill(fill, outlines, area, min_share)
        kept = kept if gone else [fill]
    kept += _strokes(el, [run for run in runs if not run[0]])
    gone += _strokes(el, [run for run in runs if run[0]])
    return kept, gone


def _strokes(el: Element, runs: List[_Run]) -> List[Element]:
    """切った線を描くパス。破線の模様を途中から始める線だけは、1 本ずつ別の要素にする。"""
    shifted = [run for run in runs if el.dash is not None and run[1] > 0]
    rest = [run[2] for run in runs if el.dash is None or run[1] == 0]
    out = [_path(el, rest, stroke=el.stroke, dash=el.dash)] if rest else []
    return out + [
        _path(el, [chain], stroke=el.stroke, dash=_shifted(el.dash, start))
        for _is_in, start, chain in shifted
    ]


def _cut_fill(
    el: Element, outlines: List[_Chain], area: Rect, min_share: float
) -> _Cut:
    """塗りの図形のうち、罫線の太さの矩形だけを、長さの向きに切る。"""
    if not is_painted(el.fill):
        return [], []
    rest: List[_Chain] = []
    outside: List[_Chain] = []
    inside: List[_Chain] = []
    for chain in outlines:
        r = outline_rect(chain)
        if r is None or min(r.w, r.h) > _FILL_RULE_MAX_PT:
            rest.append(chain)
            continue
        # 逆回りの矩形は穴のことがあるので、回る向きを変えない
        step = 1 if _turns_right(chain) else -1
        for part, is_in in _split_rect(r, area, min_share):
            outline = path_outlines(rect_d(*part))[0][::step]
            (inside if is_in else outside).append(outline)
    if not inside:
        return [], []
    if isinstance(el, RectElement):
        return [_rect(el, c) for c in outside], [_rect(el, c) for c in inside]
    kept = [_path(el, rest + outside, fill=el.fill)] if rest or outside else []
    return kept, [_path(el, inside, fill=el.fill)]


def _turns_right(chain: _Chain) -> bool:
    """矩形の輪郭が、`rect_d` と同じ右回り (画面で時計回り) か。"""
    ends = [step[-1] for step in chain]
    turns = zip(ends, [*ends[1:], ends[0]])
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in turns) >= 0


def _split_rect(
    r: Rect, area: Rect, min_share: float
) -> List[Tuple[Tuple[float, ...], bool]]:
    """細い矩形を長さの向きに切った ((x0, y0, x1, y1), 範囲の中か) の並び。

    範囲に入るかは、線と同じく太さの中心で決める (縁に触れただけでは切らない)。
    """
    flat = r.w >= r.h
    lo, hi = (r.x, r.x1) if flat else (r.y, r.y1)
    a = max(lo, area.x if flat else area.y)
    b = min(hi, area.x1 if flat else area.y1)
    if flat:
        centered = area.y < r.y + r.h / 2 < area.y1
    else:
        centered = area.x < r.x + r.w / 2 < area.x1
    least = max(_MIN_PIECE_PT, min_share * (area.w if flat else area.h))
    if not centered or b - a < min(least, hi - lo):
        return [((r.x, r.y, r.x1, r.y1), False)]
    parts = [(lo, a, False), (a, b, True), (b, hi, False)]
    return [
        ((s, r.y, e, r.y1) if flat else (r.x, s, r.x1, e), is_in)
        for s, e, is_in in parts
        if is_in or e - s >= _MIN_PIECE_PT
    ]


def _rect_outline(r: Rect) -> str:
    return rect_d(r.x, r.y, r.x1, r.y1)


def _rect(el: RectElement, chain: _Chain) -> RectElement:
    piece = fresh_copy(el)
    piece.rect = piece.bbox = box_of([step[-1] for step in chain])
    return piece


def _path(
    el: Element,
    chains: List[_Chain],
    *,
    stroke: Optional[str] = None,
    fill: Optional[str] = None,
    dash: Optional[Dash] = None,
) -> PathElement:
    return PathElement(
        bbox=_box(p for chain in chains for step in chain for p in step),
        z=el.z,
        d=outlines_d(chains),
        stroke=stroke,
        fill=fill,
        stroke_width=el.stroke_width,
        dash=dash,
        even_odd=getattr(el, "even_odd", False),
        follows=el.follows,
    )


def _box(points: Iterable[Point]) -> Rect:
    return box_of(list(points))


# ── ひと続きの線を、範囲の境目で切る ──


def _cut_chain(
    chain: _Chain, area: Rect, min_share: float, dash: Optional[Dash] = None
) -> List[_Run]:
    """ひと続きの線を、範囲の中と外に切る。中に入らなければ、元の線 1 本のまま返す。"""
    whole: List[_Run] = [(False, 0.0, chain)]
    if not area.picks(_box(p for step in chain for p in step)):
        return whole
    runs: List[_Run] = []
    length = 0.0
    for before, step in zip(chain, chain[1:]):
        curve = [before[-1], *step]
        for is_in, t0, t1 in _spans(curve, area):
            part = _part(curve, t0, t1)
            if not runs or runs[-1][0] != is_in:
                runs.append((is_in, length, [[part[0]]]))
            runs[-1][2].append(part[1:])
            if dash is not None:
                length += _length(part)
    closed = math.dist(chain[0][-1], chain[-1][-1]) < _SAME_PT
    if closed and dash is None and len(runs) > 1 and runs[0][0] == runs[-1][0]:
        # 輪の始点が切り口でなければ、そこでは切り離さない (角の形が元のまま残る)
        is_in, start, last = runs.pop()
        runs[0] = (is_in, start, last + runs[0][2][1:])
    runs = [run for run in runs if _is_long(run[2])]
    if min_share > 0 and len(runs) > 1:
        runs = _without_grazes(runs, area, min_share)
    return runs if any(is_in for is_in, _start, _chain in runs) else whole


def _without_grazes(runs: List[_Run], area: Rect, min_share: float) -> List[_Run]:
    """範囲の幅と高さのどちらの `min_share` 倍にも届かない所を、範囲の外とみなして前後の線につなぐ。"""
    out: List[_Run] = []
    for is_in, start, chain in runs:
        box = _box(p for step in chain for p in step)
        is_in = is_in and (box.w >= area.w * min_share or box.h >= area.h * min_share)
        if out and not is_in and not out[-1][0]:
            out[-1] = (False, out[-1][1], out[-1][2] + chain[1:])
        else:
            out.append((is_in, start, chain))
    return out


def _spans(curve: Step, area: Rect) -> List[Tuple[bool, float, float]]:
    """直線か曲線 1 つを、(範囲の中か, 始まりの割合, 終わりの割合) に分ける。"""
    if not area.picks(box_of(curve)):  # 範囲から遠い線では、横切る所を探さない
        return [(False, 0.0, 1.0)]
    spans: List[Tuple[bool, float, float]] = []
    cuts = [0.0, *_crossings(curve, area), 1.0]
    for t0, t1 in zip(cuts, cuts[1:]):
        is_in = _holds(area, _point(curve, (t0 + t1) / 2))
        if spans and spans[-1][0] == is_in:  # 辺を延ばした線を横切っただけ
            t0 = spans.pop()[1]
        spans.append((is_in, t0, t1))
    return spans


def _length(curve: Step) -> float:
    n = 1 if len(curve) == 2 else _CURVE_SAMPLES
    points = [_point(curve, i / n) for i in range(n + 1)]
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def _is_long(run: _Chain) -> bool:
    box = _box(p for step in run for p in step)
    return max(box.w, box.h) >= _MIN_PIECE_PT


def _holds(area: Rect, p: Point) -> bool:
    return area.x < p[0] < area.x1 and area.y < p[1] < area.y1


def _point(curve: Step, t: float) -> Point:
    """直線 (2 点) か 3 次ベジェ (4 点) の、割合 `t` の所の点 (ド・カステリョの方法)。"""
    while len(curve) > 1:
        curve = [_between(a, b, t) for a, b in zip(curve, curve[1:])]
    return curve[0]


def _between(a: Point, b: Point, t: float) -> Point:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


def _part(curve: Step, t0: float, t1: float) -> Step:
    """`t0` から `t1` までの部分を、同じ次数の点の並びで返す。"""
    if t1 < 1.0:
        curve = _head(curve, t1)
    if t0 > 0.0:
        curve = _head(curve[::-1], 1 - t0 / t1)[::-1]
    return curve


def _head(curve: Step, t: float) -> Step:
    """始点から `t` までの部分。"""
    out = [curve[0]]
    while len(curve) > 1:
        curve = [_between(a, b, t) for a, b in zip(curve, curve[1:])]
        out.append(curve[0])
    return out


def _crossings(curve: Step, area: Rect) -> List[float]:
    """範囲の 4 辺を延ばした線を横切る所の割合 (0 と 1 を除き、小さい順)。"""
    found = set()
    n = 1 if len(curve) == 2 else _CURVE_SAMPLES
    ts = [i / n for i in range(n + 1)]
    points = [_point(curve, t) for t in ts]
    for axis, edge in ((0, area.x), (0, area.x1), (1, area.y), (1, area.y1)):
        gaps = [p[axis] - edge for p in points]
        for t0, t1, g0, g1 in zip(ts, ts[1:], gaps, gaps[1:]):
            if g0 * g1 < 0 and n == 1:
                found.add(g0 / (g0 - g1))
            elif g0 * g1 < 0:
                found.add(_zero(curve, axis, edge, t0, t1))
            elif g1 == 0:
                found.add(t1)
    return sorted(t for t in found if 1e-9 < t < 1 - 1e-9)


def _zero(curve: Step, axis: int, edge: float, t0: float, t1: float) -> float:
    """`t0` と `t1` の間で `edge` を横切る所を、半分ずつ狭めて求める。"""
    low = _point(curve, t0)[axis] < edge
    for _ in range(_BISECTIONS):
        mid = (t0 + t1) / 2
        if (_point(curve, mid)[axis] < edge) == low:
            t0 = mid
        else:
            t1 = mid
    return (t0 + t1) / 2
