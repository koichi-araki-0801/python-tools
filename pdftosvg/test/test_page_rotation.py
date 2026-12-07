"""`/Rotate` 付きページの抽出で、座標が表示上 (`page.rect`) の空間へ写ることを確かめる。

PyMuPDF は文字・描画・画像・クリップを回転前の空間で返し、`page.rect` だけが回転後になる。
抽出結果の箱がページ内に収まり、文字の向き (`TextElement.rotation`) が表示上の向きに
なることを、合成 PDF (`rotation_pdfs.py` の `build_rotated_pdf`) で見る。
"""
from __future__ import annotations

import pymupdf
import pytest

from engine import pdf_engine
from engine.pdf_engine import ElementBudget, RasterBudget
from dictionary import apply
from model.document import Page
from model.elements import Rect, TextElement, local_box
from web import rpc_methods

from .rotation_pdfs import build_rotated_pdf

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
    pg = _extract(build_rotated_pdf(tmp_path / "d.pdf", rotate, counter_rotated=True))
    for el in pg.elements:
        if not isinstance(el, TextElement):
            assert _inside(el.bbox, pg.width_pt, pg.height_pt)


def test_rotation_keeps_matching(tmp_path):
    a = _extract(build_rotated_pdf(tmp_path / "a.pdf", 0, counter_rotated=True))
    b = _extract(build_rotated_pdf(tmp_path / "b.pdf", 90, counter_rotated=True))

    def key(pg):
        return [(type(e).__name__, e.z, getattr(e, "invisible", None)) for e in pg.elements]

    assert key(a) == key(b)


def test_cropbox_offset_rotated(tmp_path):
    pg = _extract(build_rotated_pdf(tmp_path / "c.pdf", 90, counter_rotated=True, cropbox_offset=30))
    assert all(_inside(e.bbox, pg.width_pt, pg.height_pt) for e in pg.elements)


def test_local_box_swaps_for_quarter_turns():
    b = Rect(10, 20, 4, 30)
    assert local_box(b, 0) == b and local_box(b, 180) == b
    assert local_box(b, 90) == Rect(-3, 33, 30, 4)


def test_rotated_lines_do_not_wrap_join():
    # 縦に 2 行並んだ (折返しに見える) 要素でも、rotation=90 なら別グループ
    a = TextElement(bbox=Rect(10, 10, 50, 12), text="上の行", font_size=12, origin_x=10, origin_y=20, rotation=90)
    b = TextElement(bbox=Rect(10, 24, 50, 12), text="下の行", font_size=12, origin_x=10, origin_y=34, rotation=90)
    assert apply._wrap_groups([a, b]) == [[a], [b]]


def test_rotated_text_is_not_header():
    page = Page(index=0, width_pt=600, height_pt=800, elements=[
        TextElement(bbox=Rect(10, 5, 50, 12), text="縦ラベル", font_size=12, origin_x=10, origin_y=15, rotation=270)])
    apply.detect_headers(page)
    assert page.elements[0].is_header is False


def test_fingerprint_sees_rotation():
    el = TextElement(bbox=Rect(0, 0, 10, 10), text="a")
    page = Page(index=0, width_pt=100, height_pt=100, elements=[el])
    before = rpc_methods._page_fingerprint(page)
    el.rotation = 90
    assert rpc_methods._page_fingerprint(page) != before
