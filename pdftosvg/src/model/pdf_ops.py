"""PDF 書き出しの描画命令と、文字を描く書体 (`FontFace`) の型。

`engine/pdf_engine.py` が `export/` を読まずに済むよう、書き出し側と PDF エンジンが共有する型は
ここに置く。書体の寸法は fontTools で読み、PyMuPDF には触れない。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Dict

from fontTools.ttLib import TTCollection, TTFont

_NOTDEF = ".notdef"
_WEIGHT_AXIS = "wght"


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
        width_of = _width_table(self.path, self.index, self.weight, self.variable)
        return sum(width_of(ord(ch)) for ch in text)


def _open_font(path: str, index: int) -> TTFont:
    if path.lower().endswith(".ttc"):
        return TTCollection(path, lazy=True).fonts[index]
    return TTFont(path, lazy=True)


@lru_cache(maxsize=None)
def _width_table(
    path: str, index: int, weight: int, variable: bool
) -> Callable[[int], float]:
    """文字コードから送り幅 (1em あたり) を引く関数。字ごとに測った値を覚える。

    可変フォントは全体をインスタンス化せず、`wght` の位置で字形の幅だけを補間する。
    """
    font = _open_font(path, index)
    glyphs = font.getGlyphSet(location={_WEIGHT_AXIS: weight} if variable else None)
    cmap = font.getBestCmap() or {}
    upem = font["head"].unitsPerEm
    memo: Dict[int, float] = {}

    def width_of(code: int) -> float:
        if code not in memo:
            name = cmap.get(code, _NOTDEF)
            memo[code] = glyphs[name].width / upem if name in glyphs else 0.0
        return memo[code]

    return width_of
