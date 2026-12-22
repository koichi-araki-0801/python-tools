"""横の伸び率を持つ文字 (`TextElement.stretch_x`) と、縦横比の変わった画像の書き出し。

伸ばした文字は、幅を `stretch_x` で割った箱 (`text_wrap.layout_box`) で組んでから、左端を
動かさずに横だけ `stretch_x` 倍して描く。SVG は `transform` の行列、PDF は `TextOp.scale_x`。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest
from dictionary import apply as dict_apply
from engine import sys_fonts
from export import pdf_fonts, pdf_layout, svg_exporter
from model import text_wrap
from model.document import Page
from model.elements import DictMatch, ImageElement, Rect, TextElement

from .test_pdf_fonts import _build_font, _save

_MATRIX = re.compile(r"matrix\(([^)]*)\)")


@pytest.fixture(autouse=True)
def _fonts(monkeypatch, tmp_path):
    """OS の書体に頼らないよう、試験用の書体だけを見せる (和文は同梱の書体で描く)。"""
    _save(_build_font("Foo", "Regular", "Abc"), tmp_path / "foo.ttf")
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    sys_fonts._reset()
    pdf_fonts._reset()
    yield
    sys_fonts._reset()
    pdf_fonts._reset()


def _el(kind, **kw):
    base = dict(
        bbox=Rect(40, 60, 80, 12),
        text="Abc",
        font_family="Foo",
        font_size=10.0,
        origin_x=40,
        origin_y=70,
        dict_match=DictMatch("x", "y"),
    )
    base.update(
        {
            "raw": {},
            "punct": dict(text="（"),
            "dot": dict(text="・"),
            "short": dict(text="銘柄", original_text="x"),
            "long": dict(text="外国債券外国債券外国債券", original_text="x"),
            "wrap": dict(
                text="外国債券外国債券外国債券外国",
                original_text="x",
                bbox=Rect(40, 40, 80, 36),
                wrap_align="right",
                wrap_line_count=3,
                wrap_first_baseline=50,
                line_pitch=12,
                origin_y=74,
            ),
            "cover": dict(
                text="外国債券外国債券",
                original_text="x",
                manual_cover=True,
                invisible=True,
            ),
        }[kind]
    )
    base.update(kw)
    return TextElement(**base)


_KINDS = ["raw", "punct", "dot", "short", "long", "wrap", "cover"]


def _narrowed(el, k):
    """左端を止めて箱の幅を 1/k にした、伸び率の無い写し (横書き)。"""
    b, x0 = el.bbox, el.bbox.x
    return replace(el, bbox=Rect(x0, b.y, b.w / k, b.h), stretch_x=1.0)


@pytest.mark.parametrize("kind", _KINDS)
def test_stretch_wraps_the_narrow_layout_in_a_matrix(kind):
    el = _el(kind, stretch_x=2.0)
    svg = svg_exporter._text_to_svg(el)
    assert 'transform="matrix(2 0 0 1 -40 0)"' in svg  # 左端 40 が動かない
    plain = svg_exporter._text_to_svg(_narrowed(el, 2.0))
    assert svg.replace(' transform="matrix(2 0 0 1 -40 0)"', "") == plain


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("rotation", [0, 90])
def test_no_stretch_adds_no_matrix(kind, rotation):
    assert "matrix" not in svg_exporter._text_to_svg(_el(kind, rotation=rotation))


@pytest.mark.parametrize("kind", ["raw", "short", "wrap"])
def test_rotated_stretch_keeps_one_transform(kind):
    """回転と伸びは 1 つの transform にまとめる (属性が 2 つあると SVG 全体が読めない)。"""
    svg = svg_exporter._text_to_svg(_el(kind, rotation=90, stretch_x=1.5))
    turn = ET.fromstring(svg).get("transform")
    assert re.match(r"rotate\(90 [^)]*\) matrix\(1\.5 0 0 1 [^)]* 0\)$", turn)


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_pdf_ops_apply_the_svg_matrix(kind, rotation):
    k = 1.7
    el = _el(kind, stretch_x=k, rotation=rotation)
    ops = pdf_layout._text_ops(el, lambda c: c)
    m = _MATRIX.search(svg_exporter._text_to_svg(el)).group(1).split()
    # 同じ「回転前の箱」を狭めた伸び率 1 の命令へ、SVG の行列を当てた値と一致する
    edited = svg_exporter.is_drawn_edited(el)
    if edited:
        flat = svg_exporter.local_copy(el)
        x0 = flat.bbox.x
    else:
        x0 = el.origin_x
        box = el.bbox
        if rotation:
            box = svg_exporter.turn_box(box, -rotation % 360, el.origin_x, el.origin_y)
        flat = replace(el, bbox=box, rotation=0)
    b = flat.bbox
    flat = replace(
        flat, bbox=Rect(x0 + (b.x - x0) / k, b.y, b.w / k, b.h), stretch_x=1.0
    )
    base = pdf_layout._text_ops(flat, lambda c: c)
    assert len(ops) == len(base) > 0
    for got, want in zip(ops, base):
        assert got.x == pytest.approx(want.x * float(m[0]) + float(m[4]), abs=0.01)
        assert got.y == pytest.approx(want.y)
        assert got.scale_x == pytest.approx(want.scale_x * k)
        assert got.rotation == rotation
        if not rotation:
            assert got.pivot == (got.x, got.y)


def _scaled(el, sx, sy):
    b = el.bbox
    return replace(
        el,
        bbox=Rect(b.x * sx, b.y * sy, b.w * sx, b.h * sy),
        font_size=el.font_size * sy,
        line_pitch=None if el.line_pitch is None else el.line_pitch * sy,
        stretch_x=sx / sy,
    )


# 3 字 x 8pt = 24pt がちょうど箱の幅。浮動小数の誤差で折り方が変わりやすい境目
@pytest.mark.parametrize("sx,sy", [(0.7, 0.7), (1.2, 0.9), (3.0, 1.0), (1.0, 1.9)])
@pytest.mark.parametrize("lines", [1, 2, 3, 5])
def test_layout_is_the_same_after_scaling_at_the_exact_width(sx, sy, lines):
    el = _el(
        "wrap",
        text="外国債券インデックスファンド",
        bbox=Rect(40, 40, 24.0, 36),
        font_size=8.0,
        wrap_line_count=lines,
    )
    rows, size = text_wrap.element_layout(el)
    rows2, size2 = text_wrap.element_layout(_scaled(el, sx, sy))
    assert rows2 == rows
    assert size2 == pytest.approx(size * sy, abs=1e-5)


@pytest.mark.parametrize("kind", ["short", "long", "wrap"])
@pytest.mark.parametrize("sx,sy", [(1.0, 2.0), (2.0, 1.0)])
def test_overflow_warning_is_the_same_after_scaling(kind, sx, sy):
    el = _el(kind)
    assert text_wrap.element_overflow(_scaled(el, sx, sy)) == (
        text_wrap.element_overflow(el)
    )


def test_wrap_does_not_join_lines_with_different_stretch():
    top = _el("raw")
    below = _el("raw", bbox=Rect(40, 72, 80, 12), origin_y=82)
    assert dict_apply._is_wrap_follower(top, below)
    assert not dict_apply._is_wrap_follower(top, replace(below, stretch_x=1.5))


@pytest.mark.parametrize("orient", [(1, 0, 0, 1), (0, 1, -1, 0)])
def test_only_stretched_image_ignores_aspect_ratio(orient):
    img = ImageElement(
        bbox=Rect(0, 0, 40, 10), rect=Rect(0, 0, 40, 10), img_bytes=b"x", orient=orient
    )
    page = Page(index=0, width_pt=100.0, height_pt=100.0)
    page.elements = [img]
    assert "preserveAspectRatio" not in svg_exporter.page_to_svg(page)
    page.elements = [replace(img, stretched=True)]
    assert 'preserveAspectRatio="none"' in svg_exporter.page_to_svg(page)
