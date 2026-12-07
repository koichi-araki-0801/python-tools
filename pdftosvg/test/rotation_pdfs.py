"""`/Rotate` 付きページの合成 PDF を作るテスト用ヘルパ。

conftest.py に置かない理由は `pdftosvg_js_harness.py` と同じ (テストから import するため)。
内容はすべて回転前の空間へ置いてから最後に `set_rotation` するので、PyMuPDF が返す
文字・描画の座標は回転前の空間のまま、`page.rect` だけが回転後になる。
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

PAGE_W = 595.22
PAGE_H = 842.0
VISIBLE_TEXT = "Hello World 12345"
INVISIBLE_TEXT = "Hidden layer text"
_FONT_SIZE = 12
# 文字の起点。文字列の長さ (約 100pt) をどの向きへ伸ばしてもページ内に収まる位置に置く。
_VISIBLE_AT = (300.0, 421.0)
_INVISIBLE_AT = (250.0, 300.0)
_UPRIGHT_ROTATE = 90  # 回転前の空間で下から上へ書く向き (`insert_text` の rotate)


def build_rotated_pdf(
    path: Path, rotate: int, counter_rotated: bool, cropbox_offset: float = 0.0
) -> Path:
    """595.22x842 のページ 1 枚に文字・線・塗り矩形・不可視文字を置き、`rotate` で回す。

    `counter_rotated=True` は文字を `-rotate` 方向に回して置き、表示上で横書きに見せる。
    `False` は `rotate` に関係なく回転前の空間で下から上へ書く。`cropbox_offset > 0` なら
    CropBox の原点をその分ずらす。
    """
    text_rotate = rotate if counter_rotated else _UPRIGHT_ROTATE
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.insert_text(_VISIBLE_AT, VISIBLE_TEXT, fontsize=_FONT_SIZE, rotate=text_rotate)
    page.draw_line((50, 50), (150, 80), color=(0, 0, 0), width=1)
    page.draw_rect(pymupdf.Rect(60, 700, 160, 760), color=None, fill=(0.8, 0.2, 0.2))
    page.insert_text(
        _INVISIBLE_AT, INVISIBLE_TEXT, fontsize=_FONT_SIZE, rotate=text_rotate, render_mode=3
    )
    if cropbox_offset > 0:
        # 右下は MediaBox の値をそのまま使う (`PAGE_W` は保存時に float32 へ丸まり、
        # 定数で書くと MediaBox をわずかにはみ出して拒否される)。
        box = page.mediabox
        page.set_cropbox(pymupdf.Rect(cropbox_offset, cropbox_offset, box.x1, box.y1))
    page.set_rotation(rotate)
    doc.save(str(path))
    doc.close()
    return path
