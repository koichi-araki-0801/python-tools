"""`export.pdf_layout` (ページを PDF の描画命令にする) のテスト。

命令の座標が、同じ要素を `svg_exporter` で書いた SVG の座標と一致することを確かめる。文字の
書体はシステムのフォントの場所を `tmp_path` に差し替え、合成フォント "Foo" (1 字 0.5em、
ascender 0.4・descender -0.1) と同梱の和文フォントだけで決まるようにする。
"""

import io
import re

import pytest
from engine import sys_fonts
from export import pdf_fonts, pdf_layout, svg_exporter
from export.grayscale import to_gray_color
from model.document import Page, RasterBackground
from model.elements import (
    DictMatch,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from model.pdf_ops import ImageOp, LineOp, PathOp, RectOp, TextOp
from model.text_wrap import element_layout
from PIL import Image

from .test_pdf_fonts import _build_font, _save

_CHARS = " abcdefghijklmnopqrstuvwxyzHW0123456789"
_EM = 0.5  # 合成フォントの 1 字の送り幅 (em)
_MID = (0.4 - 0.1) / 2  # 合成フォントの (ascender + descender) / 2


@pytest.fixture(autouse=True)
def _fonts(monkeypatch, tmp_path):
    _save(_build_font("Foo", "Regular", _CHARS), tmp_path / "foo.ttf")
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    sys_fonts._reset()
    pdf_fonts._reset()
    yield
    sys_fonts._reset()
    pdf_fonts._reset()


def _page(*elements, background=None):
    pg = Page(index=0, width_pt=300.0, height_pt=200.0, background=background)
    for z, el in enumerate(elements):
        el.z = z
        pg.elements.append(el)
    return pg


def _ops(*elements, **kw):
    return pdf_layout.page_to_pdf_spec(_page(*elements), **kw).ops


def _attrs(svg, tag):
    """`svg` の最初の `<tag ...>` の数値属性。"""
    m = re.search(rf"<{tag} ([^>]*)>", svg)
    return {k: v for k, v in re.findall(r'([\w:-]+)="([^"]*)"', m.group(1))}


def _num(attrs, key):
    return float(attrs[key])


def _width(op):
    return sum(face.advance(t) for t, face in op.runs) * op.size


def _text(text, **kw):
    base = dict(
        bbox=Rect(10, 88, 30, 12),
        text=text,
        font_family="Foo",
        font_size=12.0,
        origin_x=10,
        origin_y=100,
    )
    base.update(kw)
    return TextElement(**base)


def _png(w, h, pixels):
    im = Image.new("RGB", (w, h))
    im.putdata(pixels)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


_RED, _BLUE = (255, 0, 0), (0, 0, 255)


def _pixels(data):
    with Image.open(io.BytesIO(data)) as im:
        rgb = im.convert("RGB")
        pts = [(x, y) for y in range(rgb.height) for x in range(rgb.width)]
        return im.size, [rgb.getpixel(p) for p in pts]


def test_line_matches_svg():
    el = LineElement(x0=10, y0=20, x1=50, y1=20, width=0.75, color="#ff0000")
    a = _attrs(svg_exporter._element_to_svg(el), "line")
    (op,) = _ops(el)
    assert isinstance(op, LineOp)
    assert (op.x0, op.y0, op.x1, op.y1) == tuple(
        _num(a, k) for k in ("x1", "y1", "x2", "y2")
    )
    assert op.width == _num(a, "stroke-width")
    assert op.color == (1.0, 0.0, 0.0, 1.0)


def test_rect_fill_and_stroke():
    el = RectElement(
        rect=Rect(5, 6, 70, 8), fill="#00ff0080", stroke="blue", stroke_width=2
    )
    (op,) = _ops(el)
    assert isinstance(op, RectOp)
    assert (op.rect.x, op.rect.y, op.rect.w, op.rect.h) == (5, 6, 70, 8)
    assert op.fill == pytest.approx((0.0, 1.0, 0.0, 128 / 255))
    assert op.stroke == (0.0, 0.0, 1.0, 1.0)
    assert op.stroke_width == 2


def test_no_paint_color_ignores_case():
    # SVG の色名は大文字小文字を区別しない。`Transparent` も塗らない色として扱う。
    el = RectElement(
        rect=Rect(5, 6, 70, 8), fill="Transparent", stroke="none", stroke_width=2
    )
    (op,) = _ops(el)
    assert op.fill is None and op.stroke is None


def test_path_h_v_become_l():
    d = "M10,20H30V40H10Z M0,0C1,2 3,4 5,6 m1,1l2,0z"
    (op,) = _ops(PathElement(bbox=Rect(0, 0, 40, 40), d=d, fill="#000", stroke=None))
    assert isinstance(op, PathOp)
    assert op.segments == [
        ("M", (10.0, 20.0)),
        ("L", (30.0, 20.0)),
        ("L", (30.0, 40.0)),
        ("L", (10.0, 40.0)),
        ("Z", ()),
        ("M", (0.0, 0.0)),
        ("C", (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)),
        ("M", (6.0, 7.0)),
        ("L", (8.0, 7.0)),
        ("Z", ()),
    ]
    assert op.fill == (0.0, 0.0, 0.0, 1.0) and op.stroke is None


def test_path_unknown_command_raises():
    with pytest.raises(ValueError):
        _ops(PathElement(bbox=Rect(0, 0, 9, 9), d="M0,0A1,1 0 0 1 5,5"))


def test_small_rect_run_becomes_one_path():
    cells = [
        RectElement(
            bbox=Rect(i * 3, 0, 2, 2),
            rect=Rect(i * 3, 0, 2, 2),
            fill="#000",
            stroke=None,
        )
        for i in range(svg_exporter.MERGE_MIN_RUN)
    ]
    (op,) = _ops(*cells)
    assert isinstance(op, PathOp)
    assert op.segments[:5] == [
        ("M", (0.0, 0.0)),
        ("L", (2.0, 0.0)),
        ("L", (2.0, 2.0)),
        ("L", (0.0, 2.0)),
        ("Z", ()),
    ]
    assert len(op.segments) == 5 * len(cells)


def _image(orient=(1, 0, 0, 1), clip_d=""):
    return ImageElement(
        bbox=Rect(20, 30, 40, 20),
        rect=Rect(20, 30, 40, 20),
        img_bytes=_png(2, 1, [_RED, _BLUE]),
        ext="png",
        clip_d=clip_d,
        orient=orient,
    )


def test_image_upright_with_clip():
    el = _image(clip_d="M20,30L60,30L40,50Z")
    (op,) = _ops(el)
    assert isinstance(op, ImageOp)
    assert (op.rect.x, op.rect.y, op.rect.w, op.rect.h) == (20, 30, 40, 20)
    assert op.data == el.img_bytes and op.rotate == 0
    assert op.clip == [
        ("M", (20.0, 30.0)),
        ("L", (60.0, 30.0)),
        ("L", (40.0, 50.0)),
        ("Z", ()),
    ]


@pytest.mark.parametrize(
    "orient,turn", [((0, 1, -1, 0), 90), ((-1, 0, 0, -1), 180), ((0, -1, 1, 0), 270)]
)
def test_image_rotation_uses_rotate(orient, turn):
    el = _image(orient)
    (op,) = _ops(el)
    assert op.rotate == turn and op.data == el.img_bytes
    assert (op.rect.x, op.rect.y, op.rect.w, op.rect.h) == (20, 30, 40, 20)


@pytest.mark.parametrize(
    "orient,size,pixels",
    [
        ((-1, 0, 0, 1), (2, 1), [_BLUE, _RED]),
        ((1, 0, 0, -1), (2, 1), [_RED, _BLUE]),
        ((0, 1, 1, 0), (1, 2), [_RED, _BLUE]),
        ((0, -1, -1, 0), (1, 2), [_BLUE, _RED]),
    ],
)
def test_image_flip_is_baked(orient, size, pixels):
    (op,) = _ops(_image(orient))
    assert op.rotate == 0
    assert _pixels(op.data) == (size, pixels)


def test_scan_background_comes_first():
    png = _png(1, 1, [_RED])
    bg = RasterBackground(png, Rect(0, 0, 300, 200))
    page = _page(LineElement(x0=0, y0=0, x1=9, y1=9), background=bg)
    ops = pdf_layout.page_to_pdf_spec(page).ops
    assert isinstance(ops[0], ImageOp) and ops[0].data == png
    assert ops[0].rect.w == 300 and ops[0].rotate == 0 and ops[0].clip is None
    assert isinstance(ops[1], LineOp)


def test_unedited_text_at_origin_with_run_length():
    el = _text("abc")
    a = _attrs(svg_exporter._text_to_svg(el), "text")
    (op,) = _ops(el)
    assert isinstance(op, TextOp)
    assert (op.x, op.y) == (_num(a, "x"), _num(a, "y"))
    assert op.size == 12.0 and op.rotation == 0
    assert _width(op) == pytest.approx(3 * _EM * 12)
    assert _width(op) * op.scale_x == pytest.approx(_num(a, "textLength"))
    assert [t for t, _ in op.runs] == ["abc"]
    assert op.runs[0][1].path.endswith("foo.ttf")


def test_replaced_short_word_centered():
    el = _text("ab", original_text="abc")
    a = _attrs(svg_exporter._text_to_svg(el), "text")
    assert a["text-anchor"] == "middle" and "textLength" not in a
    (op,) = _ops(el)
    assert op.scale_x == 1.0
    assert op.x == pytest.approx(_num(a, "x") - _width(op) / 2)
    assert op.y == pytest.approx(_num(a, "y") + _MID * 12)


def test_replaced_long_word_compressed():
    el = _text("abcdefgh", original_text="abc")
    a = _attrs(svg_exporter._text_to_svg(el), "text")
    (op,) = _ops(el)
    assert op.x == _num(a, "x")
    assert _width(op) * op.scale_x == pytest.approx(_num(a, "textLength"))
    assert op.y == pytest.approx(_num(a, "y") + _MID * 12)


def _wrapped(text, box_w):
    return TextElement(
        bbox=Rect(100, 50, box_w, 22),
        text=text,
        original_text="x",
        font_size=9.0,
        wrap_align="right",
        line_pitch=11.0,
        wrap_first_baseline=61.0,
        wrap_line_count=2,
        origin_y=72.0,
    )


def test_wrapped_replacement_shrinks_like_svg():
    el = _wrapped("純資産比率（％）", 29.0)
    lines, size = element_layout(el)
    assert len(lines) == 2 and size < 9.0
    svg = svg_exporter._text_to_svg(el)
    ys = [float(y) for y in re.findall(r'<tspan x="[^"]*" y="([^"]*)"', svg)]
    ops = _ops(el)
    assert ["".join(t for t, _ in op.runs) for op in ops] == lines
    for op, y in zip(ops, ys):
        assert op.size == size
        assert op.y == pytest.approx(y)
        assert op.x + _width(op) * op.scale_x == pytest.approx(el.bbox.x1)


def test_manual_cover_draws_rect_then_lines():
    el = _text(
        "ab\ncd",
        bbox=Rect(10, 80, 30, 30),
        original_text="zz",
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch("zz", "ab\ncd"),
    )
    svg = svg_exporter.page_to_svg(_page(el))
    r = _attrs(svg, "rect")
    ys = [float(y) for y in re.findall(r'<tspan x="[^"]*" y="([^"]*)"', svg)]
    rect, *texts = _ops(el)
    assert isinstance(rect, RectOp) and rect.stroke is None
    assert (rect.rect.x, rect.rect.y, rect.rect.w, rect.rect.h) == tuple(
        _num(r, k) for k in ("x", "y", "width", "height")
    )
    assert rect.fill == (1.0, 1.0, 1.0, 1.0)
    assert len(texts) == 2
    for op, y in zip(texts, ys):
        assert op.color == (0.0, 0.0, 0.0, 1.0)
        assert op.y == pytest.approx(y + _MID * 12)


def test_cover_fallback_counted_like_svg():
    el = _text(
        "ab",
        bbox=Rect(10, 80, 30, 12),
        original_text="zz",
        invisible=True,
        dict_match=DictMatch("zz", "ab"),
    )
    # 下に画像があるのに読めないときだけ数える (何も無い所は紙の白で正しい)
    area = Rect(0, 60, 80, 60)
    broken = ImageElement(bbox=area, rect=area, img_bytes=b"broken")
    for els, want in (((broken, el), 1), ((el,), 0)):
        svg_report = svg_exporter.ExportReport()
        svg_exporter.page_to_svg(_page(*els), report=svg_report)
        report = svg_exporter.ExportReport()
        pdf_layout.page_to_pdf_spec(_page(*els), report=report)
        assert report.cover_fallback == svg_report.cover_fallback == want
    pdf_layout.page_to_pdf_spec(_page(el))  # report を渡さなくてもよい


def test_unreplaced_ocr_text_is_not_drawn():
    assert _ops(_text("abc", invisible=True)) == []


def _rotated(rotation, **kw):
    base = dict(
        bbox=Rect(100, 101.3, 16.5, 98.7),
        text="Hello World 12345",
        origin_x=113,
        origin_y=200,
        rotation=rotation,
    )
    base.update(kw)
    return _text(**base)


def _rotate_attr(svg):
    m = re.search(r'transform="rotate\(([^)]*)\)"', svg)
    return tuple(float(v) for v in m.group(1).split())


def test_unedited_rotated_text_turns_about_origin():
    el = _rotated(270)
    svg = svg_exporter._text_to_svg(el)
    a = _attrs(svg, "text")
    (op,) = _ops(el)
    assert (op.rotation, *op.pivot) == _rotate_attr(svg)
    assert (op.x, op.y) == (_num(a, "x"), _num(a, "y"))
    assert _width(op) * op.scale_x == pytest.approx(_num(a, "textLength"))


def test_replaced_rotated_text_turns_about_center():
    el = _rotated(90, text="ab", original_text="Hello World 12345")
    svg = svg_exporter._text_to_svg(el)
    a = _attrs(svg, "text")
    (op,) = _ops(el)
    assert (op.rotation, *op.pivot) == pytest.approx(_rotate_attr(svg))
    assert op.x == pytest.approx(_num(a, "x") - _width(op) / 2)
    assert op.y == pytest.approx(_num(a, "y") + _MID * 12)


def test_mixed_latin_and_japanese_runs():
    (op,) = _ops(_text("ab あい", bbox=Rect(10, 88, 60, 12)))
    assert [t for t, _ in op.runs] == ["ab ", "あい"]
    assert op.runs[1][1].path.endswith("BIZUDPGothic-Regular.ttf")


def test_fullwidth_open_bracket_aligned_to_right_edge():
    el = _text("（", bbox=Rect(10, 88, 12, 12))
    a = _attrs(svg_exporter._text_to_svg(el), "text")
    assert a["text-anchor"] == "end"
    (op,) = _ops(el)
    assert op.scale_x == 1.0
    assert op.x + _width(op) == pytest.approx(_num(a, "x"))


def _hex_rgba(h):
    return tuple(int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)) + (1.0,)


def test_grayscale_uses_gray_colors():
    rect = RectElement(rect=Rect(0, 0, 50, 50), fill="#f15b66", stroke="#3366cc")
    line = LineElement(x0=0, y0=0, x1=9, y1=0, color="#00ff00")
    text = _text("abc", color="#ff0000")
    r, ln, t = _ops(rect, line, text, grayscale=True)
    assert r.fill == _hex_rgba(to_gray_color("#f15b66"))
    assert r.stroke == _hex_rgba(to_gray_color("#3366cc"))
    assert ln.color == _hex_rgba(to_gray_color("#00ff00"))
    assert t.color == _hex_rgba(to_gray_color("#ff0000"))


def test_clip_drops_outside_elements_and_sets_area():
    inside = LineElement(bbox=Rect(20, 20, 10, 0), x0=20, y0=20, x1=30, y1=20)
    outside = LineElement(bbox=Rect(200, 150, 10, 0), x0=200, y0=150, x1=210, y1=150)
    spec = pdf_layout.page_to_pdf_spec(
        _page(inside, outside), clip=Rect(10, 10, 50, 40)
    )
    assert spec.ops == [_ops(inside)[0]]
    margin = svg_exporter.CLIP_MARGIN
    assert spec.origin == (10 - margin, 10 - margin)
    assert (spec.width, spec.height) == (50 + 2 * margin, 40 + 2 * margin)


def test_whole_page_area():
    spec = pdf_layout.page_to_pdf_spec(_page())
    assert (spec.width, spec.height, spec.origin, spec.ops) == (300, 200, (0, 0), [])
