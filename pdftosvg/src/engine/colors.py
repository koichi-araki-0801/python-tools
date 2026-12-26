"""色変換ヘルパ。

PyMuPDF は span 色を sRGB 整数、drawings 色を 0..1 の float タプルで返す。
SVG 用の "#rrggbb" 文字列に統一し、半透明なら末尾に不透明度を足した "#rrggbbaa" にする。
"""

from __future__ import annotations

from typing import Optional, Sequence


def int_to_hex(c: int) -> str:
    """sRGB 整数 `c` を `"#rrggbb"` 文字列へ変換する (span 色用)。"""
    r = (c >> 16) & 0xFF
    g = (c >> 8) & 0xFF
    b = c & 0xFF
    return f"#{r:02x}{g:02x}{b:02x}"


def rgbf_to_hex(t: Optional[Sequence[float]]) -> Optional[str]:
    """0..1 の float タプル `t` を `"#rrggbb"` へ変換する (drawings 色用。None は None)。"""
    if t is None:
        return None
    vals = [max(0, min(255, round(x * 255))) for x in t[:3]]
    return "#{:02x}{:02x}{:02x}".format(*vals)


def with_opacity(color: Optional[str], opacity: Optional[float]) -> Optional[str]:
    """6 桁の `color` に不透明度 (0〜1) を付ける。不透明なら 6 桁のまま返す (`ff` を付けると、
    書き出しが半透明とみなして、まとめと四角の採色から外す)。"""
    if color is None or opacity is None:
        return color
    alpha = max(0, min(255, round(opacity * 255)))
    return color if alpha == 255 else f"{color}{alpha:02x}"
