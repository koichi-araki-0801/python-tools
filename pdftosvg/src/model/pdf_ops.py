"""PDF 書き出しの描画命令と、文字を描く書体 (`FontFace`) の型。

`engine/pdf_engine.py` が `export/` を読まずに済むよう、書き出し側と PDF エンジンが共有する型は
ここに置く。フォントファイルを読むのは `engine/sys_fonts.py` で、送り幅もそこへ委ねる。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple, Union

from engine import sys_fonts

from model.elements import Dash, Rect

# 色 (R, G, B, 不透明度)。各成分は 0〜1。
Rgba = Tuple[float, float, float, float]
# パスの区間の列。命令は "M" (x, y) / "L" (x, y) / "C" (x1, y1, x2, y2, x, y) / "Z" () だけで、
# 座標はすべて絶対値 (ページ座標)。
Segments = List[Tuple[str, Tuple[float, ...]]]


@dataclass(frozen=True)
class FontFace:
    """文字を描く 1 つの書体。寸法は 1em あたり (descender は負)。

    可変フォントは `weight` のインスタンスとして扱い、送り幅もその太さで測る。
    """

    path: str
    index: int
    weight: int
    italic: bool
    variable: bool
    ascender: float
    descender: float

    def advance(self, text: str) -> float:
        """`text` の送り幅の合計 (1em あたり)。書体に無い字は `.notdef` の幅で数える。"""
        weight = self.weight if self.variable else None
        return sys_fonts.text_advance(self.path, self.index, weight, text)


# 以下の命令の座標はすべてページ座標 (左上原点・y 下向き・単位 pt) で、SVG の座標と同じ値を持つ。
# 書き出し領域の左上 (`PdfPageSpec.origin`) を引いて PDF のページへ置くのは書く側の仕事である。


@dataclass(frozen=True)
class LineOp:
    """線分。"""

    x0: float
    y0: float
    x1: float
    y1: float
    width: float
    color: Rgba
    dash: Optional[Dash] = None


@dataclass(frozen=True)
class RectOp:
    """軸に揃った矩形。`fill` / `stroke` が `None` なら塗らない / 線を引かない。"""

    rect: Rect
    fill: Optional[Rgba]
    stroke: Optional[Rgba]
    stroke_width: float
    dash: Optional[Dash] = None


@dataclass(frozen=True)
class PathOp:
    """パス。塗りは SVG の既定と同じ nonzero で、`even_odd` なら重なった所を穴にする。"""

    segments: Segments
    fill: Optional[Rgba]
    stroke: Optional[Rgba]
    stroke_width: float
    dash: Optional[Dash] = None
    even_odd: bool = False


@dataclass(frozen=True)
class ImageOp:
    """画像。`data` を時計回りに `rotate` 度 (0/90/180/270) 回したものを `rect` に貼る。

    反転は書き出し側が画素を並べ替えて済ませてあるので、回転だけを掛ければよい。`clip` は
    表示上の切り抜き形状 (無ければ `None`)。
    """

    rect: Rect
    data: bytes
    rotate: int
    clip: Optional[Segments]
    clip_even_odd: bool = False


@dataclass(frozen=True)
class TextOp:
    """文字 1 行。`runs` は (文字列, 書体) の連なりで、左から順に続けて描く。

    (`x`, `y`) は先頭の字のベースライン原点で、揃え (text-anchor) と縦中央の据え方
    (dominant-baseline) は計算済み。描き方:

        1. (x, y) を基点に、横だけ `scale_x` 倍に縮める (伸ばす)。
        2. その結果を `pivot` を中心に時計回りに `rotation` 度 (0/90/180/270) 回す。
    """

    runs: List[Tuple[str, FontFace]]
    x: float
    y: float
    size: float
    color: Rgba
    scale_x: float
    rotation: int
    pivot: Tuple[float, float]


Op = Union[LineOp, RectOp, PathOp, ImageOp, TextOp]


@dataclass(frozen=True)
class PdfPageSpec:
    """PDF の 1 ページ。`origin` は書き出し領域の左上のページ座標で、大きさは `width` x
    `height`。`ops` は描く順 (下から上) に並ぶ。"""

    width: float
    height: float
    origin: Tuple[float, float]
    ops: List[Op]
