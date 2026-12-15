"""`/Rotate` 付きページの抽出で、座標が表示上 (`page.rect`) の空間へ写ることを確かめる。

PyMuPDF は文字・描画・画像・クリップを回転前の空間で返し、`page.rect` だけが回転後になる。
抽出結果の箱がページ内に収まり、文字の向き (`TextElement.rotation`) が表示上の向きに
なることを、合成 PDF (`rotation_pdfs.py` の `build_rotated_pdf`) で見る。
"""

from __future__ import annotations

import re

import pymupdf
import pytest
from dictionary import apply
from engine import pdf_engine
from engine.pdf_engine import ElementBudget, RasterBudget
from model.document import Page
from model.elements import (
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    local_box,
)
from web import rpc_methods

from .rotation_pdfs import (
    FILL_RECT,
    LINE_FROM,
    LINE_TO,
    PAGE_H,
    build_rotated_pdf,
)

_TOL = 0.5  # 箱がページ内かを見る許容 (pt)


def _extract(path):
    doc = pymupdf.open(str(path))
    try:
        return pdf_engine._extract_page(doc[0], 0, RasterBudget(), ElementBudget())
    finally:
        doc.close()


def _visible_text(pg) -> TextElement:
    texts = [e for e in pg.elements if isinstance(e, TextElement) and not e.invisible]
    assert len(texts) == 1
    return texts[0]


def _inside_point(x, y, w, h) -> bool:
    return -_TOL <= x <= w + _TOL and -_TOL <= y <= h + _TOL


def _inside(b: Rect, w, h) -> bool:
    return _inside_point(b.x, b.y, w, h) and _inside_point(b.x1, b.y1, w, h)


def _drawing_points(el):
    """線・矩形・パスの要素が持つ点 (表示上の座標)。パスは `d` の "x,y" の組をすべて拾う。"""
    if isinstance(el, LineElement):
        return [(el.x0, el.y0), (el.x1, el.y1)]
    if isinstance(el, RectElement):
        return [(el.rect.x, el.rect.y), (el.rect.x1, el.rect.y1)]
    assert isinstance(el, PathElement)
    return [(float(x), float(y)) for x, y in re.findall(r"(-?[\d.]+),(-?[\d.]+)", el.d)]


def _in_box(x, y, b: Rect) -> bool:
    return b.x - _TOL <= x <= b.x1 + _TOL and b.y - _TOL <= y <= b.y1 + _TOL


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_counter_rotated_text_is_horizontal(tmp_path, rotate):
    pdf = build_rotated_pdf(tmp_path / "r.pdf", rotate, counter_rotated=True)
    pg = _extract(pdf)
    t = _visible_text(pg)
    assert t.rotation == 0
    assert t.bbox.w > t.bbox.h
    assert _inside(t.bbox, pg.width_pt, pg.height_pt)
    assert _inside_point(t.origin_x, t.origin_y, pg.width_pt, pg.height_pt)


@pytest.mark.parametrize("rotate,expected", [(0, 270), (90, 0), (180, 90), (270, 180)])
def test_upright_content_gets_rotation(tmp_path, rotate, expected):
    # 回転前の空間で下から上へ書いた文字 (insert_text rotate=90)
    pdf = build_rotated_pdf(tmp_path / "u.pdf", rotate, counter_rotated=False)
    assert _visible_text(_extract(pdf)).rotation == expected


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_drawings_follow_rotation(tmp_path, rotate):
    # 箱 (`bbox`) だけでなく、線の端点・矩形・パスの点も表示上へ写っている (ページ内かつ箱の内)。
    pdf = build_rotated_pdf(
        tmp_path / "d.pdf", rotate, counter_rotated=True, with_path=True
    )
    pg = _extract(pdf)
    drawings = [e for e in pg.elements if not isinstance(e, TextElement)]
    assert {type(e) for e in drawings} == {LineElement, RectElement, PathElement}
    for el in drawings:
        assert _inside(el.bbox, pg.width_pt, pg.height_pt)
        points = _drawing_points(el)
        assert len(points) >= 2
        for x, y in points:
            assert _inside_point(x, y, pg.width_pt, pg.height_pt)
            assert _in_box(x, y, el.bbox)


def test_rotation_keeps_matching(tmp_path):
    a = _extract(build_rotated_pdf(tmp_path / "a.pdf", 0, counter_rotated=True))
    b = _extract(build_rotated_pdf(tmp_path / "b.pdf", 90, counter_rotated=True))

    def key(pg):
        return [
            (type(e).__name__, e.z, getattr(e, "invisible", None)) for e in pg.elements
        ]

    assert key(a) == key(b)


def test_cropbox_offset_rotated(tmp_path):
    # 期待値は実装の行列を使わずに出す。CropBox の左上を (off, off) へずらすと、回転前の点
    # (x, y) は CropBox 基準で (x - off, y - off) になり、/Rotate 90 (時計回り) は回転前の
    # 高さ h を使って (x, y) -> (h - y, x) と写す。ずれを引き忘れても二重に引いても値が変わる。
    off = 30.0
    pg = _extract(
        build_rotated_pdf(
            tmp_path / "c.pdf", 90, counter_rotated=True, cropbox_offset=off
        )
    )
    h = PAGE_H - off

    def shown(x, y):
        return (h - (y - off), x - off)

    assert all(_inside(e.bbox, pg.width_pt, pg.height_pt) for e in pg.elements)
    line = next(e for e in pg.elements if isinstance(e, LineElement))
    assert (line.x0, line.y0, line.x1, line.y1) == pytest.approx(
        (*shown(*LINE_FROM), *shown(*LINE_TO)), abs=0.01
    )
    rect = next(e for e in pg.elements if isinstance(e, RectElement)).rect
    x0, y0, x1, y1 = FILL_RECT
    (ax, ay), (bx, by) = shown(x0, y0), shown(x1, y1)
    assert (rect.x, rect.y, rect.x1, rect.y1) == pytest.approx(
        (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)), abs=0.01
    )


def test_local_box_swaps_for_quarter_turns():
    b = Rect(10, 20, 4, 30)
    assert local_box(b, 0) == b and local_box(b, 180) == b
    assert local_box(b, 90) == Rect(-3, 33, 30, 4)


def test_rotated_lines_do_not_wrap_join():
    # 縦に 2 行並んだ (折返しに見える) 要素でも、rotation=90 なら別グループ
    a = TextElement(
        bbox=Rect(10, 10, 50, 12),
        text="上の行",
        font_size=12,
        origin_x=10,
        origin_y=20,
        rotation=90,
    )
    b = TextElement(
        bbox=Rect(10, 24, 50, 12),
        text="下の行",
        font_size=12,
        origin_x=10,
        origin_y=34,
        rotation=90,
    )
    assert apply._wrap_groups([a, b]) == [[a], [b]]


def test_mixed_rotation_wrap_keeps_horizontal_pair():
    # 横書き 2 行の間に、同じ列に入る向きのある要素が挟まっても、横書きの 2 行は連結され、
    # 向きのある要素は単独のまま。グループは先頭要素の並び (y 昇順) の順に並ぶ。
    a = TextElement(
        bbox=Rect(10, 10, 50, 12), text="上の行", font_size=12, origin_x=10, origin_y=20
    )
    r = TextElement(
        bbox=Rect(10, 17, 50, 12),
        text="縦",
        font_size=12,
        origin_x=10,
        origin_y=27,
        rotation=90,
    )
    b = TextElement(
        bbox=Rect(10, 24, 50, 12), text="下の行", font_size=12, origin_x=10, origin_y=34
    )
    assert apply._wrap_groups([b, r, a]) == [[a, b], [r]]


def test_rotated_elements_do_not_use_wrap_scan_budget():
    # 横書き 2 行の間 (同じ y 帯) に向きのある要素が走査上限ぶん並んでも、横書きの 2 行は連結
    # される (向きのある要素は追随の候補にならないので、走査の数に入れない)。
    a = TextElement(
        bbox=Rect(10, 10, 50, 12), text="上の行", font_size=12, origin_x=10, origin_y=20
    )
    b = TextElement(
        bbox=Rect(10, 24, 50, 12), text="下の行", font_size=12, origin_x=10, origin_y=34
    )
    rotated = [
        TextElement(
            bbox=Rect(200, 17, 12, 12),
            text="縦",
            font_size=12,
            origin_x=200 + i,
            origin_y=27,
            rotation=90,
        )
        for i in range(apply.MAX_WRAP_SCAN)
    ]
    groups = apply._wrap_groups([a, b, *rotated])
    assert groups[0] == [a, b]
    assert len(groups) == 1 + len(rotated)


def test_rotated_text_is_not_header():
    # 太字・最上段の行のどちらにも当たる向きのある文字。既定値 False のままでは検出力が無いので、
    # True にしておいて `detect_headers` が倒すことを見る。
    label = TextElement(
        bbox=Rect(10, 5, 50, 12),
        text="縦ラベル",
        font_size=12,
        origin_x=10,
        origin_y=15,
        rotation=270,
        weight=700,
        is_header=True,
    )
    page = Page(index=0, width_pt=600, height_pt=800, elements=[label])
    apply.detect_headers(page)
    assert label.is_header is False


def _text(rect: Rect, rotation: int, **kw) -> TextElement:
    return TextElement(bbox=rect, text="字", rotation=rotation, **kw)


def _cover_page(*elements) -> Page:
    return Page(index=0, width_pt=600, height_pt=800, elements=list(elements))


def test_cover_rotation_skips_deleted_and_manual():
    # 削除済み・手動の上書きは、重なりが最大でも向きの元にしない。
    pg = _cover_page(
        _text(Rect(0, 0, 100, 100), 90, deleted=True),
        _text(Rect(0, 0, 100, 100), 180, manual_cover=True),
        _text(Rect(0, 0, 10, 10), 270),
    )
    assert rpc_methods._cover_rotation(pg, Rect(0, 0, 100, 100)) == 270


def test_cover_rotation_nothing_under_is_zero():
    pg = _cover_page(
        _text(Rect(200, 200, 10, 10), 90), _text(Rect(0, 0, 10, 10), 180, deleted=True)
    )
    assert rpc_methods._cover_rotation(pg, Rect(0, 0, 100, 100)) == 0


def test_cover_rotation_takes_largest_overlap():
    # 並びの後ろでも、重なり面積が大きいほうの向きを採る。
    pg = _cover_page(_text(Rect(0, 0, 10, 10), 90), _text(Rect(20, 20, 50, 50), 270))
    assert rpc_methods._cover_rotation(pg, Rect(0, 0, 100, 100)) == 270


def test_cover_rotation_tie_takes_first():
    # 重なり面積が同じなら、ページの並びで先の要素の向き。
    pg = _cover_page(_text(Rect(0, 0, 10, 10), 270), _text(Rect(50, 50, 10, 10), 90))
    assert rpc_methods._cover_rotation(pg, Rect(0, 0, 100, 100)) == 270


def test_fingerprint_sees_rotation():
    el = TextElement(bbox=Rect(0, 0, 10, 10), text="a")
    page = Page(index=0, width_pt=100, height_pt=100, elements=[el])
    before = rpc_methods._page_fingerprint(page)
    el.rotation = 90
    assert rpc_methods._page_fingerprint(page) != before
