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

import bisect
import dataclasses
import functools
import itertools
import math
from dataclasses import dataclass
from typing import (
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Literal,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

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
# 線に分ける候補の絞り込み (`may_frame`) での、覆う判定の許し。`_COVER_SLACK_PT` より広くとる
# (広い分は、分けてみて使わない候補が増えるだけで、狭いと付いてくるはずの枠を逃す)
_MAY_FRAME_SLACK_PT = 3.0
_OPEN_ROW_RATIO = 2.0  # 縦線の無い行を探す、辺からの距離 (セルの高さとの比)
_CORNER_PT = (
    0.5  # 直交する線が、太さの半分にこの長さを足した所までに角を通れば、角に当たる
)
_REACH_PT = (
    0.5  # 直交する線が、辺の太さの半分の先へこの長さを超えて続けば、辺の外側へ伸びる
)
# 幅か高さがページのこの割合を超える囲みはセルとみなさない。ページ全体を囲む外枠の中の文字を
# 選んで動かすと、外枠ごと動いてしまう
_MAX_CELL_RATIO = 0.5
# 解析したパスの罫線を覚えておく数と、覚える `d` の長さの上限 (文字)。理由は `_path_lines`
_PATH_CACHE_SIZE = 4096
_PATH_CACHE_MAX_CHARS = 4000
_MEMO_ATTR = (
    "_rule_lines_memo"  # 長い `d` の解析結果を覚える、要素の属性 (`_path_lines`)
)
_TIE_PT = 0.01  # 距離の差がこれ以下なら同じ距離とみなす
_MIN_PIECE_PT = 0.1  # これより短い片は作らない
_EPS = 1e-6

_SIDES = ("top", "bottom", "left", "right")
_OPPOSITE = {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}

# 切り出す区間: (長さの向きの始まり, 終わり, 元の場所に残すか, 枠を持っていく文字の id の集まり)
_Cut = Tuple[float, float, bool, FrozenSet[int]]


# ── 罫線の見分け方 ──


def is_thin_fill(el: Element) -> bool:
    """塗りだけの細い矩形 (罫線とみなす) か。"""
    if (
        not isinstance(el, RectElement)
        or is_painted(el.stroke)
        or not is_painted(el.fill)
    ):
        return False
    short, long = sorted((el.rect.w, el.rect.h))
    return short <= RULE_MAX_THICKNESS and long >= short * RULE_MIN_ASPECT


def rule_lines(el: Element, vertical: bool) -> List[Rect]:
    """要素が描く横線 (`vertical` なら縦線)。斜めの線・向きの違う線・枠の無い背景の塗りには無い。

    表の罫線は、線・細く塗った四角・枠線・それらを 1 つにまとめたパスのどれでも描かれる。曲線は
    制御点も含めた箱で見て、両端だけが同じ高さの弧を除く。
    """
    if isinstance(el, LineElement):
        lines: Sequence[Rect] = [el.bbox]
    elif isinstance(el, PathElement):
        lines = _path_lines(el)
    elif isinstance(el, RectElement):
        r = el.rect
        lines = _rect_lines(r.x, r.y, r.w, r.h, is_painted(el.stroke))
    else:
        return []
    return [r for r in lines if _is_thin(r, vertical)]


def _path_lines(el: PathElement) -> Tuple[Rect, ...]:
    """パスが描く罫線の候補。解析した結果は覚えておく。

    移動のたびにページの全パスを解析し直すと、パスの多いページ (曲線 100 本のパス 1,000 個) で
    文字 1 つを 10 回動かすのに約 7 秒かかった (今は 0.5 秒ほど)。覚え方は `d` の長さで分ける:

    - 短い `d`: `d` をキーに `_remembered_lines` (`lru_cache`) で覚える。同じ形のパス (表の罫線の
      写しなど) で使い回せる。数の上限 (`_PATH_CACHE_SIZE`) は密なページのパスの数 (1〜2 千) より
      多くし、抱える量を 4096 x `_PATH_CACHE_MAX_CHARS` 文字までに抑える。
    - 長い `d` (地図の輪郭など): 要素そのものに覚える (`_MEMO_ATTR`)。`lru_cache` に入れると要素が
      消えた後も長い `d` を抱え続けるが、要素に置けば要素と一緒に消える。`d` が変われば (動かした
      など) 別の文字列になるので、覚えた `d` と同じ文字列のときだけ使う。dataclass の欄では
      ないので、比較・写し (`fresh_copy`)・保存には出ない。
    """
    stroked = is_painted(el.stroke)
    if len(el.d) <= _PATH_CACHE_MAX_CHARS:
        return _remembered_lines(el.d, stroked)
    memo = getattr(el, _MEMO_ATTR, None)
    if memo is not None and memo[0] is el.d and memo[1] == stroked:
        return memo[2]
    lines = _thin_sides(path_outlines(el.d), stroked)
    setattr(el, _MEMO_ATTR, (el.d, stroked, lines))
    return lines


@functools.lru_cache(maxsize=_PATH_CACHE_SIZE)
def _remembered_lines(d: str, stroked: bool) -> Tuple[Rect, ...]:
    return _thin_sides(path_outlines(d), stroked)


def _thin_sides(outlines: List[List[Step]], stroked: bool) -> Tuple[Rect, ...]:
    """図形の辺 (塗りだけなら図形ごと) の箱のうち、横か縦の線になる細いもの。"""
    if stroked:
        sides = [[a[-1], *b] for line in outlines for a, b in zip(line, line[1:])]
    else:  # 塗りだけなら、図形ごと細いものが罫線
        sides = [[p for step in line for p in step] for line in outlines]
    boxes = (box_of(points) for points in sides)
    return tuple(r for r in boxes if _is_thin(r, False) or _is_thin(r, True))


def _is_thin(r: Rect, vertical: bool) -> bool:
    across, along = (r.w, r.h) if vertical else (r.h, r.w)
    return across <= _DRAWN_RULE_MAX_PT and across <= along


def box_of(points: Sequence[Point]) -> Rect:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return Rect.from_xyxy(min(xs), min(ys), max(xs), max(ys))


@functools.lru_cache(maxsize=_PATH_CACHE_SIZE)
def _rect_lines(
    x: float, y: float, w: float, h: float, stroked: bool
) -> Tuple[Rect, ...]:
    """矩形が描く罫線の候補。移動 1 回で同じ矩形を何度も見る (古い印・分ける候補・セル探し) ので、
    位置をキーに覚える (`Rect` は書き換えられるので、キーにしない)。"""
    points = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
    return _thin_sides([[[p] for p in points]], stroked)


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


# ── パスや枠線の矩形を、線に分ける ──


def split_drawn(el: Element) -> Optional[List[Element]]:
    """パスや枠線付きの矩形を、直線の辺 1 本ずつの要素に分ける。分けないなら None。

    パスや矩形で描いた表の罫線は、1 つの要素が何本もの辺を描くので、そのままでは切り出せない
    (`is_cuttable`)。文字を動かして枠を切るときだけ、呼び手がこの片で差し替えてから切る。上の行から
    順に当てる:

    | 要素                                                  | 扱い                                   |
    |-------------------------------------------------------|----------------------------------------|
    | `d` に曲線 (`C`) があるパス (解析しない)              | 分けない                               |
    | 手で置いた枠線 (`manual_border`)・破線・`even_odd`    | 分けない                               |
    | 枠線付きの矩形                                        | 4 辺の線。塗りもあれば塗りの矩形を下に |
    | 枠線のあるパスで、全部の区間が縦か横                  | 区間ごとの線。塗りは下の行と同じ扱い   |
    | 塗りだけのパスで、輪郭が全部重ならない縦横の矩形      | 輪郭ごとの塗りの矩形                   |
    | それ以外 (斜めの区間・重なる塗り・知らない命令など)   | 分けない                               |

    塗りの矩形のうち細いものは罫線 (`is_thin_fill`)、セル大のものはセルの塗り (`_cell_fill`) になる。
    片は元と同じ `z` を持つ新しい id の要素で、線に線端の形の欄は無いので、太い枠では角に小さな欠けが
    出ることがある。
    """
    if isinstance(el, RectElement):
        return _split_rect(el)
    if not isinstance(el, PathElement):
        return None
    if "C" in el.d or el.dash is not None or el.even_odd:
        return None
    outlines = path_outlines(el.d)
    if not outlines:
        return None
    fills = _fill_parts(el, outlines) if is_painted(el.fill) else []
    if fills is None:
        return None
    if not is_painted(el.stroke):
        return fills or None
    lines = []
    for line in outlines:
        for a, b in zip(line, line[1:]):
            part = _line_part(el, a[-1], b[-1], el.stroke, el.stroke_width)
            if part is False:
                return None
            if part is not None:
                lines.append(part)
    return fills + lines


def is_painted(color: Optional[str]) -> bool:
    return color not in (None, "", "none")


def _split_rect(el: RectElement) -> Optional[List[Element]]:
    if el.manual_border or el.dash is not None or not is_painted(el.stroke):
        return None
    r = el.rect
    fills = [_fill_rect(el, r, el.fill)] if is_painted(el.fill) else []
    if r.w < _EPS or r.h < _EPS:  # 潰れた矩形は 1 本の線
        lines = [_line_part(el, (r.x, r.y), (r.x1, r.y1), el.stroke, el.stroke_width)]
        return fills + [ln for ln in lines if ln]
    corners = [(r.x, r.y), (r.x1, r.y), (r.x1, r.y1), (r.x, r.y1), (r.x, r.y)]
    return fills + [
        _line_part(el, a, b, el.stroke, el.stroke_width)
        for a, b in zip(corners, corners[1:])
    ]


def _fill_parts(el: PathElement, outlines: List[List[Step]]) -> Optional[List[Element]]:
    """塗りの輪郭ごとの矩形。どれかが縦横の矩形でない、または 2 つが重なるなら None。"""
    rects = [outline_rect(line) for line in outlines]
    if any(r is None for r in rects):
        return None
    for i, a in enumerate(rects):
        for b in rects[i + 1 :]:
            if (
                min(a.x1, b.x1) - max(a.x, b.x) > _EPS
                and min(a.y1, b.y1) - max(a.y, b.y) > _EPS
            ):
                return None
    return [_fill_rect(el, r, el.fill) for r in rects]


def outline_rect(line: List[Step]) -> Optional[Rect]:
    """輪郭が縦横の辺 4 本の矩形ならその箱 (閉じていない 4 点の輪郭も矩形とみなす)。"""
    points = [step[-1] for step in line]
    if _apart(points[0], points[-1]):
        points.append(points[0])
    if len(points) != 5:
        return None
    for a, b in zip(points, points[1:]):
        if (abs(a[0] - b[0]) < _EPS) == (abs(a[1] - b[1]) < _EPS):
            return None  # 斜めか、長さ 0
    return box_of(points)


def _apart(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) >= _EPS or abs(a[1] - b[1]) >= _EPS


def _fill_rect(el: Element, r: Rect, fill: Optional[str]) -> RectElement:
    return RectElement(bbox=r, z=el.z, rect=r, stroke=None, fill=fill)


def _line_part(
    el: Element, a: Point, b: Point, color: str, width: float
) -> Union[LineElement, None, Literal[False]]:
    """a から b への縦か横の線。長さ 0 なら None、斜めなら False (呼び手は分けるのをやめる)。"""
    flat_x, flat_y = abs(a[0] - b[0]) < _EPS, abs(a[1] - b[1]) < _EPS
    if flat_x and flat_y:
        return None
    if not (flat_x or flat_y):
        return False
    box = box_of([a, b])
    return LineElement(
        bbox=box, z=el.z, x0=a[0], y0=a[1], x1=b[0], y1=b[1], width=width, color=color
    )


def may_frame(el: Element, text: TextElement, page: Page) -> bool:
    """`el` が、文字 `text` のセルの辺になりうる罫線を描くか。

    辺は、文字の幅を覆う横線か、高さを覆う縦線で (`_pick`)、セルはページの半分 (`_MAX_CELL_RATIO`)
    より小さいので、文字からその距離の内にある。隣のセルとの境目に同じ線を描く要素も、同じ帯に入る。
    覆う判定の許しは `_MAY_FRAME_SLACK_PT`。呼び手は、線に分ける候補を絞るのに使う。
    """
    b, pad = text.bbox, _MAY_FRAME_SLACK_PT
    cx, cy = b.x + b.w / 2, b.y + b.h / 2
    reach_x = page.width_pt * _MAX_CELL_RATIO
    reach_y = page.height_pt * _MAX_CELL_RATIO
    for r in rule_lines(el, False):
        if (
            r.x <= b.x + pad
            and r.x1 >= b.x1 - pad
            and abs(r.y + r.h / 2 - cy) <= reach_y
        ):
            return True
    for r in rule_lines(el, True):
        if (
            r.y <= b.y + pad
            and r.y1 >= b.y1 - pad
            and abs(r.x + r.w / 2 - cx) <= reach_x
        ):
            return True
    return False


def line_key(el: Element) -> Optional[tuple]:
    """同じ所の同じ線かを見分ける鍵 (線だけ。向き・位置・範囲・太さ・色)。線でなければ None。"""
    if not isinstance(el, LineElement):
        return None
    ends = sorted(
        [(round(el.x0, 3), round(el.y0, 3)), (round(el.x1, 3), round(el.y1, 3))]
    )
    return (*ends, el.width, el.color)


# ── 文字を囲むセル ──


@dataclass(frozen=True)
class _Cell:
    """文字を囲む 4 本の罫線と、罫線の中心で囲んだ箱。

    `fill` はセルとほぼ同じ大きさの背景の塗り (`_cell_fill`)。
    `owners` は枠を持っていく、このセルの文字の id (動かした片の `frame_for` に書く)。`shared` は
    元の場所に残す辺 (向こう側にも別のセルがある)、`carried` は前の移動で付いてきた片 (`frame_for`
    に動かす文字が入る) の辺。4 辺の一部だけのこともある (左辺だけが、一緒に動かすほかの文字の
    付いてきた片で、ほかは元の表の線、など)。
    """

    top: Element
    bottom: Element
    left: Element
    right: Element
    box: Rect
    owners: FrozenSet[int] = frozenset()
    shared: Tuple[str, ...] = ()
    carried: Tuple[str, ...] = ()
    fill: Optional[Element] = (
        None  # セル大の背景の塗り (枠と一緒に動かす。`_cell_fill`)
    )


# ページの罫線の候補: (要素, 縦線か, 線の箱)
_Line = Tuple[Element, bool, Rect]
# ある側で文字を覆う罫線: (文字の中心からの距離, 長さの向きの始まり, 終わり, 要素)
_Hit = Tuple[float, float, float, Element]
# 並べた罫線の候補: (太さの向きの中心, ページの並びでの番号, 候補)
_Row = Tuple[float, int, _Line]

# 角を通る直交の線を探す幅。線の太さの半分 (`rule_lines` の太さは `_DRAWN_RULE_MAX_PT` まで) と
# `_CORNER_PT` を足した所まで (`_has_neighbor`)
_CORNER_REACH_PT = _DRAWN_RULE_MAX_PT / 2 + _CORNER_PT + _EPS


def _lines_of(els: Iterable[Element]) -> List[_Line]:
    return [
        (el, vertical, r)
        for el in els
        for vertical in (False, True)
        for r in rule_lines(el, vertical)
    ]


class _Lines:
    """罫線の候補を、向きごとに太さの向きの中心 (横線なら y) で並べたもの。

    文字の近くから `bisect` で探す。文字ごとにページの全罫線を走査すると、文字と線の多い表
    (40x25 の線分の表で文字 1,000 個) では、移動 1 回に数秒かかった。
    """

    def __init__(self, rows: Iterable[Tuple[int, _Line]]) -> None:
        self._rows: Dict[bool, List[_Row]] = {False: [], True: []}
        for i, line in rows:
            _el, vertical, r = line
            c = r.x + r.w / 2 if vertical else r.y + r.h / 2
            self._rows[vertical].append((c, i, line))
        for found in self._rows.values():
            found.sort(key=lambda row: row[:2])
        self._keys = {v: [row[0] for row in found] for v, found in self._rows.items()}

    def only(self, wanted: Callable[[Element], bool]) -> "_Lines":
        """`wanted` に当たる要素の候補だけ (ページの並びでの番号は元のまま)。"""
        rows = self._rows[False] + self._rows[True]
        return _Lines((i, line) for _c, i, line in rows if wanted(line[0]))

    def around(self, vertical: bool, lo: float, hi: float) -> List[_Line]:
        """中心が lo..hi にある候補。"""
        keys = self._keys[vertical]
        a, b = bisect.bisect_left(keys, lo), bisect.bisect_right(keys, hi)
        return [line for _c, _i, line in self._rows[vertical][a:b]]

    def outward(self, vertical: bool, edge: float, down: bool) -> Iterator[_Line]:
        """中心が `edge` から遠ざかる順 (`down` なら小さくなる向き) の候補。

        中心が同じ候補は、ページの並びの順に出す (近い順に並べた `_hits` と同じ順になる)。
        """
        keys, rows = self._keys[vertical], self._rows[vertical]
        if down:
            i, step = bisect.bisect_right(keys, edge + _EPS) - 1, -1
        else:
            i, step = bisect.bisect_left(keys, edge - _EPS), 1
        while 0 <= i < len(rows):
            j = i
            while 0 <= j < len(rows) and keys[j] == keys[i]:
                j += step
            group = rows[i:j] if step == 1 else rows[j + 1 : i + 1]
            yield from (line for _c, _i, line in group)
            i = j


def _frame_for(el: Element) -> FrozenSet[int]:
    return getattr(el, "frame_for", None) or frozenset()


@dataclass(frozen=True)
class _PageRules:
    """ページの罫線の候補。`moving` は動かす対象に入っている罫線、`framed` は印 (`frame_for`) の
    付いた罫線 (`_pick` の 1 と 2 は、この少ない方から探す)。`page_size` はページの幅と高さ。"""

    all: _Lines
    moving: _Lines
    framed: _Lines
    staying: List[TextElement]  # 動かさない文字
    page_size: Tuple[float, float]

    @classmethod
    def of(cls, page: Page, moving_ids: Set[int]) -> "_PageRules":
        lines = _Lines(enumerate(_lines_of(page.live_elements())))
        moving = lines.only(lambda el: el.id in moving_ids)
        framed = lines.only(lambda el: bool(_frame_for(el)))
        staying = [
            e
            for e in page.live_elements()
            if isinstance(e, TextElement) and e.id not in moving_ids
        ]
        return cls(lines, moving, framed, staying, (page.width_pt, page.height_pt))


def _cell_in(
    rules: _PageRules, text: TextElement, text_ids: Set[int]
) -> Optional[_Cell]:
    """文字 `text` を囲むセル。辺ごとの罫線の採り方は `_pick`。`text_ids` は一緒に動かす文字の id。

    採った 4 本がセルを閉じていなければ (下線だけ・縦線が途中で切れている)、または幅か高さが
    ページの半分 (`_MAX_CELL_RATIO`) を超えれば (ページ全体を囲む外枠など) None。
    """
    picked = {}
    for side in _SIDES:
        picked[side] = _pick(rules, text.bbox, side, text.id, text_ids)
    if any(el is None or not is_cuttable(el) for el in picked.values()):
        return None
    top, bottom, left, right = (picked[side] for side in _SIDES)
    cell_box = Rect.from_xyxy(
        _center(left), _center(top), _center(right), _center(bottom)
    )
    page_w, page_h = rules.page_size
    if max(cell_box.w / page_w, cell_box.h / page_h) > _MAX_CELL_RATIO:
        return None
    if not all(_closes(picked[side], cell_box) for side in _SIDES):
        return None
    carried = tuple(k for k in _SIDES if _frame_for(picked[k]) & text_ids)
    shared = tuple(
        side
        for side in _SIDES
        if _has_neighbor(rules, picked[side], side, cell_box, carried=side in carried)
    )
    owners = frozenset({text.id})
    return _Cell(top, bottom, left, right, cell_box, owners, shared, carried)


def _hits(lines: _Lines, box: Rect, side: str) -> Iterator[_Hit]:
    """`side` の側で文字を覆う罫線を、近い順に (同じ距離ならページの並びの順に)。

    文字の箱の真ん中の半分より外 (`_distance` の条件) の所から、外へ向かって探す。
    """
    vertical = side in ("left", "right")
    mid, size = (box.x + box.w / 2, box.w) if vertical else (box.y + box.h / 2, box.h)
    down = side in ("top", "left")
    edge = mid - size / 4 if down else mid + size / 4
    for line in lines.outward(vertical, edge, down):
        hit = _distance(line, box, side)
        if hit is not None:
            yield hit


def _pick(
    rules: _PageRules,
    box: Rect,
    side: str,
    text_id: int,
    text_ids: Set[int],
) -> Optional[Element]:
    """辺にする罫線。次の順に採る (それぞれ、当たるものの中で一番近いもの)。

    1. 動かす対象に入っている罫線 (前の移動で付いてきて、選択に加わった枠)
    2. `frame_for` にこの文字が入る罫線、次に、一緒に動かすほかの文字が入る罫線 (前の移動で
       付いてきた枠)
    3. 一番近い罫線 (同じ距離なら短い方)

    1 と 2 は、それより近くに元の表の罫線があっても採る。動かした枠のそばには元の表の線が残って
    いて、近い方を採ると隣のセルまで切ってしまう。
    """
    for lines, wanted in (
        (rules.moving, lambda _el: True),
        (rules.framed, lambda el: text_id in _frame_for(el)),
        (rules.framed, lambda el: bool(_frame_for(el) & text_ids)),
    ):
        mine = next((h for h in _hits(lines, box, side) if wanted(h[3])), None)
        if mine is not None:
            return mine[3]
    hits = _hits(rules.all, box, side)
    first = next(hits, None)
    if first is None:
        return None
    near = itertools.takewhile(lambda h: h[0] <= first[0] + _TIE_PT, hits)
    return min([first, *near], key=lambda h: h[2] - h[1])[3]


def _distance(line: _Line, box: Rect, side: str) -> Optional[_Hit]:
    """罫線が `side` の側で文字を覆っていれば、その `_Hit`。"""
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
    return gap, lo, hi, el


def _has_neighbor(
    rules: _PageRules, rule: Element, side: str, box: Rect, *, carried: bool
) -> bool:
    """辺の向こうにも別のセルがあるか。辺の両端の角から、辺の外側へ伸びる直交の線があれば、ある。

    表をまたぐ線の表では、隣の線は角を通り抜ける。1 セルずつの線分の表では、隣のセルの線分が角で
    始まる。`carried` は、この辺が前の移動で付いてきた片か。そうなら角で始まる線だけを数える:
    動かした枠の角には元の表の線が通り抜けていることがあるが、その向こうは元のセルで、この枠の隣
    ではない。辺ごとに決める: ほかの辺だけが付いてきた片のセルでも、元の表の線の辺は、角を通り
    抜ける線で隣を数える (数えないと、隣と共有の元の横線を外周とみなして抜いてしまう)。
    """
    edge = _center(rule)
    margin = _thickness(rule) / 2 + _REACH_PT
    edge_vertical = side in ("left", "right")
    corners = (box.y, box.y1) if edge_vertical else (box.x, box.x1)
    outward_neg = side in ("top", "left")  # 外側が座標の小さい向き
    lines = rules.all
    near = [
        line
        for c in corners
        for line in lines.around(
            not edge_vertical, c - _CORNER_REACH_PT, c + _CORNER_REACH_PT
        )
    ]
    for el, vertical, r in near:
        if el is rule:
            continue
        across, half = (
            (r.x + r.w / 2, r.w / 2) if vertical else (r.y + r.h / 2, r.h / 2)
        )
        if not any(abs(across - c) <= half + _CORNER_PT for c in corners):
            continue
        a, b = (r.y, r.y1) if vertical else (r.x, r.x1)
        out, inner = (a, b) if outward_neg else (b, a)  # 外側の端と、辺に近い側の端
        if abs(out - edge) <= margin:
            continue  # 外側へ伸びていない
        if (out < edge) != outward_neg:
            continue
        starts_here = abs(inner - edge) <= margin
        passes = (inner > edge) if outward_neg else (inner < edge)
        if starts_here or (passes and not carried):
            return True
    return not carried and _has_wide_neighbor(rules, rule, side, box)


def _has_wide_neighbor(rules: _PageRules, rule: Element, side: str, box: Rect) -> bool:
    """辺の向こうに、辺より幅の広いセル (結合したセル) があるか。

        +-----------------+     B の上辺の角 (b, c) から上へ伸びる線は無いので、`_has_neighbor` では
        |                 |     分からない。上辺とつながる罫線を端までたどり (a から d)、辺の左右の
        a-----b-----c-----d     両方に、上へ伸びる線 (a と d) があれば、向こうにセルがある。
        |  A  |  B  |  C  |

    段違いの表では、向こうのセルの端が辺の途中に来る。そこで、辺の左・途中・右の 3 か所のうち
    2 か所に線があれば、辺の一部でもセルと接しているとみなす。1 か所だけ (段違いの表の角、
    フローチャートのつなぎ線など) なら、向こうを囲まない。縦線の無い行は `_has_open_row` で見る。
    """
    edge_vertical = side in ("left", "right")
    outward_neg = side in ("top", "left")  # 外側が座標の小さい向き
    edge = _center(rule)
    margin = _thickness(rule) / 2 + _REACH_PT
    start, end = (box.y, box.y1) if edge_vertical else (box.x, box.x1)
    lines = rules.all
    lo, hi = _joined_span(lines, edge_vertical, edge, start, end)
    before = inside = after = False
    for _el, vertical, r in lines.around(
        not edge_vertical, lo - _CORNER_REACH_PT, hi + _CORNER_REACH_PT
    ):
        at = r.x + r.w / 2 if vertical else r.y + r.h / 2
        a, b = (r.y, r.y1) if vertical else (r.x, r.x1)
        touches = a <= edge + margin and b >= edge - margin
        reaches_out = a < edge - margin if outward_neg else b > edge + margin
        if touches and reaches_out:
            before = before or at < start
            inside = inside or start <= at <= end
            after = after or at > end
    if before + inside + after >= 2:
        return True
    return _has_open_row(rules, side, box, edge, lo, hi)


def _has_open_row(
    rules: _PageRules,
    side: str,
    box: Rect,
    edge: float,
    lo: float,
    hi: float,
) -> bool:
    """辺の向こうが、縦線の無い行 (左右の開いた表の、全幅の結合など) か。

    辺につながる罫線 (`lo`..`hi`) の端が縦線で閉じていなくて、すぐ外の平行な線と両端がそろい、
    間に動かさない文字があれば、行とみなす。離れた別の表や飾り線を行とみなさないよう、
    セルの高さの `_OPEN_ROW_RATIO` 倍までの所だけを見る。
    """
    lines = rules.all
    vertical = side in ("left", "right")
    out = -1 if side in ("top", "left") else 1
    if _is_closed(lines, vertical, edge, lo, hi):
        return False
    size = box.w if vertical else box.h
    reach = sorted(
        (edge + out * _DRAWN_RULE_MAX_PT, edge + out * size * _OPEN_ROW_RATIO)
    )
    rows = [
        (abs(_mid(r, v) - edge), _mid(r, v), r)
        for _el, v, r in lines.around(vertical, *reach)
    ]
    for _far, at, r in sorted(rows, key=lambda row: row[0]):
        a, b = _joined_span(
            lines, vertical, at, *((r.y, r.y1) if vertical else (r.x, r.x1))
        )
        if abs(a - lo) > _COVER_SLACK_PT or abs(b - hi) > _COVER_SLACK_PT:
            continue
        near, far = sorted((edge, at))
        between = (
            Rect.from_xyxy(near, lo, far, hi)
            if vertical
            else Rect.from_xyxy(lo, near, hi, far)
        )
        return any(between.contains(t.bbox) for t in rules.staying)
    return False


def _mid(r: Rect, vertical: bool) -> float:
    return r.x + r.w / 2 if vertical else r.y + r.h / 2


def _is_closed(lines: _Lines, vertical: bool, at: float, lo: float, hi: float) -> bool:
    """罫線の両端に、直交する線が触れているか。"""

    def touched(end: float) -> bool:
        near = lines.around(
            not vertical, end - _CORNER_REACH_PT, end + _CORNER_REACH_PT
        )
        return any(
            (r.y if v else r.x) <= at + _CORNER_REACH_PT
            and (r.y1 if v else r.x1) >= at - _CORNER_REACH_PT
            for _el, v, r in near
        )

    return touched(lo) and touched(hi)


def _joined_span(
    lines: _Lines, vertical: bool, at: float, lo: float, hi: float
) -> Tuple[float, float]:
    """`at` の位置で lo..hi につながる罫線の、端から端まで (1 セルずつの線分はつないでたどる)。"""
    spans = [
        (r.y, r.y1) if v else (r.x, r.x1)
        for _el, v, r in lines.around(vertical, at - _CORNER_PT, at + _CORNER_PT)
    ]
    for a, b in sorted(spans):
        if a <= hi + _COVER_SLACK_PT:
            hi = max(hi, b)
    for a, b in sorted(spans, key=lambda s: -s[1]):
        if b >= lo - _COVER_SLACK_PT:
            lo = min(lo, a)
    return lo, hi


def _closes(rule: Element, box: Rect) -> bool:
    """罫線がセルの辺を端から端まで覆うか (下線だけ・縦線が途中で切れている、を除く)。"""
    lo, hi = _span(rule)
    want_lo, want_hi = (box.y, box.y1) if _is_vertical(rule) else (box.x, box.x1)
    slack = _COVER_SLACK_PT
    return lo <= want_lo + slack and hi >= want_hi - slack


def cells_for(page: Page, moving: Sequence[Element]) -> List[_Cell]:
    """動かす文字ごとのセル。同じ 4 本の組は 1 つにまとめる。

    セルの中に動かさない要素 (罫線を除く) があるセルは捨てる。枠だけ動かすと、残した要素が枠の外に
    出てしまう。ただし背景の塗りは、次の表のとおり扱う:

    | 塗り (枠線の無い、細くない矩形)          | 扱い                                     |
    |------------------------------------------|------------------------------------------|
    | セルとほぼ同じ大きさ (`_cell_fill`)      | セルの塗りとして、枠と一緒に動かす       |
    | セルを含む大きさ (行の帯・表全体の背景)  | 数えない (動かさず、枠の追従も止めない)  |
    """
    moving_ids = {e.id for e in moving}
    texts = [e for e in moving if isinstance(e, TextElement)]
    text_ids = {e.id for e in texts}
    rules = _PageRules.of(page, moving_ids)
    cells: Dict[Tuple[int, ...], _Cell] = {}
    owners: Dict[Tuple[int, ...], Set[int]] = {}
    for el in texts:
        cell = _cell_in(rules, el, text_ids)
        if cell is not None:
            key = tuple(getattr(cell, side).id for side in _SIDES)
            cells.setdefault(key, cell)
            owners.setdefault(key, set()).add(el.id)
    live = page.live_elements()
    others = [e for e in live if e.id not in moving_ids and not is_cuttable(e)]
    out = []
    for key, cell in cells.items():
        fill = _cell_fill(cell.box, others)
        inside = [e for e in others if e is not fill and not _covers(e, cell.box)]
        if _holds_any(cell.box, inside):
            continue
        shared = _kept_sides(cell, rules.framed, rules.staying)
        out.append(
            dataclasses.replace(
                cell, owners=frozenset(owners[key]), shared=shared, fill=fill
            )
        )
    return out


def framed_texts(els: Sequence[Element]) -> Set[int]:
    """`els` の罫線で四辺を囲まれた文字の id (セルや箱を、枠ごと選んだとき)。"""
    lines = _Lines(enumerate(_lines_of(els)))
    return {
        e.id
        for e in els
        if isinstance(e, TextElement)
        and all(next(_hits(lines, e.bbox, side), None) for side in _SIDES)
    }


def is_flat_rule(el: Element) -> bool:
    """横線だけを描く要素か (1 つのパスに何本あってもよい。縦線も描く枠や格子は除く)。"""
    return bool(rule_lines(el, False)) and not rule_lines(el, True)


def widened(area: Rect, page: Page, own: Set[int], others: Sequence[Rect] = ()) -> Rect:
    """囲んだ範囲を、中を通る横線の端まで左右に広げる。

        area     +=======+        左にはみ出した切れ端は、囲んだ幅より短く、上下にほかの文字も
        el     --+-------+---     無いので、一緒に動かす (囲み方が少し狭いだけで、元の場所に
                 |  123  | 45     短い線が残るのを防ぐ)。右は「45」があるので広げない。
                 +=======+

    `own` は、この範囲に囲んだ文字の id。`others` は一緒に囲んだほかの範囲で、そこまでの短い
    すき間も切れ端とみなす。
    """
    live = page.live_elements()
    rows = [
        r
        for el in live
        if is_flat_rule(el)
        for r in rule_lines(el, False)
        if area.y < r.y + r.h / 2 < area.y1 and r.x < area.x1 and r.x1 > area.x
    ]
    texts = [e.bbox for e in live if isinstance(e, TextElement) and e.id not in own]

    def is_free(x0: float, x1: float) -> bool:
        strip = Rect(x0, area.y, x1 - x0, area.h)
        return not any(strip.picks(b) for b in texts)

    # 隣の範囲より先へは広げない
    stop_left = max((o.x1 for o in others if o.x1 <= area.x), default=-math.inf)
    stop_right = min((o.x for o in others if o.x >= area.x1), default=math.inf)
    lefts = [max(r.x, stop_left) for r in rows]
    rights = [min(r.x1, stop_right) for r in rows]
    left = min((x for x in lefts if 0 < area.x - x <= area.w), default=area.x)
    right = max((x for x in rights if 0 < x - area.x1 <= area.w), default=area.x1)
    if not is_free(left, area.x):
        left = area.x
    if not is_free(area.x1, right):
        right = area.x1
    return Rect.from_xyxy(left, area.y, right, area.y1)


def _is_backdrop(el: Element) -> bool:
    """背景の塗りか (枠線の無い、細くない塗りの矩形。細いものは罫線)。"""
    if not isinstance(el, RectElement) or is_painted(el.stroke):
        return False
    return is_painted(el.fill) and not is_thin_fill(el)


def _cell_fill(box: Rect, others: Sequence[Element]) -> Optional[Element]:
    """セルの塗り: 4 辺がそれぞれセルの箱 (罫線の中心で囲んだ箱) から `_DRAWN_RULE_MAX_PT` 以内の
    背景の塗り。いくつもあれば一番上 (`z` の大きい) の 1 つ。`others` は動かさない要素だけ。"""
    near = _DRAWN_RULE_MAX_PT
    found = [
        e
        for e in others
        if _is_backdrop(e)
        and abs(e.rect.x - box.x) <= near
        and abs(e.rect.y - box.y) <= near
        and abs(e.rect.x1 - box.x1) <= near
        and abs(e.rect.y1 - box.y1) <= near
    ]
    return max(found, key=lambda e: e.z, default=None)


def _covers(el: Element, box: Rect) -> bool:
    """セルを含む背景の塗り (行の帯・表全体の背景) か。"""
    if not _is_backdrop(el):
        return False
    r, slack = el.rect, _COVER_SLACK_PT
    return (
        r.x <= box.x + slack
        and r.y <= box.y + slack
        and r.x1 >= box.x1 - slack
        and r.y1 >= box.y1 - slack
    )


def _kept_sides(
    cell: _Cell, framed: _Lines, staying: Sequence[TextElement]
) -> Tuple[str, ...]:
    """元の場所に残す辺。ほかの辺は、向こう側にセルがあれば残す。

    付いてきた片の辺 (`carried`) は、印に入っている文字のうち今回動かさないものが、まだ自分の枠の
    中にいて、その辺が今の枠の 1 本なら残し (その文字の枠でもある)、ほかは全長を持っていく。
    消えた・別のページへ移った・枠の外 (隣のセルなど) へ動いた文字は数えない。その文字が前に
    いた所の古い枠 (印が残っている) も数えない。
    """
    kept = []
    for side in _SIDES:
        rule = getattr(cell, side)
        if side not in cell.carried:
            if side in cell.shared:
                kept.append(side)
            continue
        marks = _frame_for(rule)
        if any(t.id in marks and rule.id in _own_frame(framed, t) for t in staying):
            kept.append(side)
    return tuple(kept)


def stale_marks(page: Page, moving: Sequence[Element]) -> Dict[int, FrozenSet[int]]:
    """枠を探す前に外す、古い枠の印。罫線の id -> 外した後の `frame_for` (空なら空の集合)。

    動かす文字の印 (`frame_for`) が付いていても、その文字を今囲む自分の枠 (`_own_frame`) の 4 本に
    入らない罫線は、前の移動で残った古い枠である。印を残したまま枠を探すと、`_pick` が古い枠の辺を
    今の枠の辺と混ぜて採り、元の表の線を欠けさせる (2 行のセルの片方を隣のセルへ動かし、もう一度
    動かしたとき)。動かす対象に入っている罫線は、文字と一緒に動くので外さない。
    """
    moving_ids = {e.id for e in moving}
    marked = [
        e for e in page.live_elements() if _frame_for(e) and e.id not in moving_ids
    ]
    if not marked:
        return {}
    framed = _PageRules.of(page, moving_ids).framed
    stale: Dict[int, Set[int]] = {}
    for text in (e for e in moving if isinstance(e, TextElement)):
        mine = [e for e in marked if text.id in _frame_for(e)]
        if not mine:
            continue
        own = _own_frame(framed, text)  # 文字ごとに 1 回だけ求める (重いため)
        for e in mine:
            if e.id not in own:
                stale.setdefault(e.id, set()).add(text.id)
    by_id = {e.id: e for e in marked}
    return {i: _frame_for(by_id[i]) - frozenset(ids) for i, ids in stale.items()}


def _own_frame(framed: _Lines, text: TextElement) -> Set[int]:
    """文字を囲む自分の枠の id: 上下左右それぞれで一番近い、印 (`frame_for`) にその文字が入る
    罫線。どれかの側に無ければ (枠の外にいる) 空。"""
    mine = framed.only(lambda el: text.id in _frame_for(el))
    found = [next(_hits(mine, text.bbox, side), None) for side in _SIDES]
    return set() if None in found else {hit[3].id for hit in found}


def _holds_any(box: Rect, els: Iterable[Element]) -> bool:
    """要素の箱の中心が、セルの中にあるものがあるか (表全体に敷いた背景は数えない)。"""
    for e in els:
        cx, cy = e.bbox.x + e.bbox.w / 2, e.bbox.y + e.bbox.h / 2
        if box.x < cx < box.x1 and box.y < cy < box.y1:
            return True
    return False


# ── 切り出す区間 ──


def plan_cuts(cells: List[_Cell], moving_ids: Set[int]) -> Dict[int, List[_Cut]]:
    """罫線の id ごとの、切り出す区間と、元の場所に残すか。

    区間はセルの角で、直交する罫線の太さの半分ずつ外へ広げる (広げないと角が欠ける)。
    並んだ 2 つのセルを一緒に動かすと、間の辺は 2 つのセルから 1 回ずつ挙がるので、1 回の
    切り出しにまとめ、元の場所には残さない。既に動かす対象に入っている罫線は切り出さない。
    前の移動で付いてきた片の辺 (`carried`) は、切らずに全長を持っていく。
    """
    by_rule: Dict[int, List[Tuple[float, float, str, _Cell]]] = {}
    for cell in cells:
        for side in _SIDES:
            rule = getattr(cell, side)
            if rule.id in moving_ids:
                continue
            lo, hi = _cut_span(cell, side)
            by_rule.setdefault(rule.id, []).append((lo, hi, side, cell))
    return {rule_id: _rule_cuts(entries) for rule_id, entries in by_rule.items()}


def _cut_span(cell: _Cell, side: str) -> Tuple[float, float]:
    """`side` の辺の、長さの向きの区間 (角で直交する罫線の太さの半分ずつ広げる)。"""
    if side in cell.carried:
        return _span(getattr(cell, side))
    if side in ("top", "bottom"):
        a, b = cell.left, cell.right
    else:
        a, b = cell.top, cell.bottom
    return _center(a) - _thickness(a) / 2, _center(b) + _thickness(b) / 2


def _rule_cuts(entries: List[Tuple[float, float, str, _Cell]]) -> List[_Cut]:
    """1 本の罫線に挙がった区間を、切り出しの並びにする。向かい合う側から挙がった区間は 1 つにまとめる。"""
    cuts: List[_Cut] = []
    used: Set[int] = set()
    for i, (lo, hi, side, cell) in enumerate(entries):
        if i in used:
            continue
        j = _facing(entries, i)
        if j is not None:
            used.add(j)
            lo, hi = min(lo, entries[j][0]), max(hi, entries[j][1])
            cuts.append((lo, hi, False, cell.owners | entries[j][3].owners))
            continue
        cuts.append((lo, hi, side in cell.shared, cell.owners))
    return cuts


def _facing(entries: List[Tuple[float, float, str, _Cell]], i: int) -> Optional[int]:
    """i 番目と向かい合う側 (自分の下辺に対する相手の上辺) から挙がり、半分以上重なる区間の番号。"""
    lo, hi, side, _cell = entries[i]
    for j, (a, b, other, _c) in enumerate(entries):
        if j <= i or other != _OPPOSITE[side]:
            continue
        if min(hi, b) - max(lo, a) >= min(hi - lo, b - a) / 2:
            return j
    return None


# ── 切り出し ──


def split_rule(
    rule: Element, cuts: List[_Cut], new_id: Callable[[], int]
) -> Tuple[List[Element], List[Element]]:
    """罫線 1 本を (元の場所に残る片, 動かす片) に分ける。`rule` は書き換えない。

    残す区間 (`keep`) は元の場所にも残し、残さない区間は元の線から抜く。元の要素の id を持つ片は
    1 つだけで、残る片があればその先頭、無ければ動かす片の先頭になる (呼び手がその要素を縮める)。
    ほかは新しい id の写しで、z は元と同じ。動かす片の `frame_for` には区間の文字の id を書き、
    残る片の `frame_for` からは、動かす文字の id を抜く (残った文字だけの枠になる)。

        元の線   |-----------------------------|
        cuts            [===keep===]  [==no==]
        残る片   |----------------------|      |---|   (先頭が元の id)
        動かす片        [==========]  [======]          (新しい id)
    """
    start, end = _span(rule)
    moves = [(max(lo, start), min(hi, end), owner) for lo, hi, _keep, owner in cuts]
    moves = [m for m in moves if m[1] - m[0] >= _MIN_PIECE_PT]
    removed = [(max(lo, start), min(hi, end)) for lo, hi, keep, _o in cuts if not keep]
    stays = [
        (a, b) for a, b in _complement(start, end, removed) if b - a >= _MIN_PIECE_PT
    ]
    ids = [rule.id] + [new_id() for _ in range(len(stays) + len(moves) - 1)]
    pieces = [_piece(rule, a, b, i) for (a, b, *_o), i in zip(stays + moves, ids)]
    for piece, (_a, _b, owners) in zip(pieces[len(stays) :], moves):
        piece.frame_for = owners
    leaving = frozenset().union(*(owners for *_r, owners in cuts))
    for piece in pieces[: len(stays)]:
        piece.frame_for = (_frame_for(rule) - leaving) or None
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
