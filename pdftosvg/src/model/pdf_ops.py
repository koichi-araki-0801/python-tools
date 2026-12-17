"""PDF 書き出しの描画命令と、文字を描く書体 (`FontFace`) の型。

`engine/pdf_engine.py` が `export/` を読まずに済むよう、書き出し側と PDF エンジンが共有する型は
ここに置く。フォントファイルを読むのは `engine/sys_fonts.py` で、送り幅もそこへ委ねる。
"""

from __future__ import annotations

from dataclasses import dataclass

from engine import sys_fonts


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
