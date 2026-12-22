"""ページを PDF の描画命令にする (`export/pdf_layout.py`)。

命令の座標が、同じ要素を `svg_exporter` で書いた SVG の座標と一致することを確かめる。書体は、
合成の "Foo" (1 字 0.5em、ascender 0.4・descender -0.1) と同梱の和文だけで決まるようにする。
"""

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest
from engine import sys_fonts
from export import pdf_fonts, pdf_layout, svg_exporter
from export.grayscale import to_gray_color
from model import text_wrap
from model.document import Page, RasterBackground
from model.elements import (
    DictMatch,
    ImageElement,
    LineElement,
    ManualStyle,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from model.pdf_ops import ImageOp, LineOp, PathOp, RectOp
from PIL import Image

from .builders import png, text, wrapped
from .test_pdf_fonts import _build_font, _save


@pytest.fixture(autouse=True)
def _fonts(monkeypatch, tmp_path):
    chars = " AabcdefghijklmnopqrstuvwxyzHW0123456789"
    _save(_build_font("Foo", "Regular", chars), tmp_path / "foo.ttf")
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    sys_fonts._reset()
    pdf_fonts._reset()
    yield
    sys_fonts._reset()
    pdf_fonts._reset()


def _page(*elements, background=None) -> Page:
    for z, el in enumerate(elements):
        el.z = z
    return Page(0, 300.0, 200.0, elements=list(elements), background=background)


def _ops(*elements, **kw) -> list:
    return pdf_layout.page_to_pdf_spec(_page(*elements), **kw).ops


def _box(rect) -> tuple:
    return (rect.x, rect.y, rect.w, rect.h)


def _svg_attrs(svg, tag, *keys) -> tuple:
    """`svg` の最初の `<tag>` の数値属性。"""
    found = dict(re.findall(r'([\w:-]+)="([^"]*)"', re.search(f"<{tag} .*?>", svg)[0]))
    return tuple(float(found[k]) for k in keys)


# ---- 線・図形・画像 ----


def test_line_matches_svg():
    el = LineElement(x0=10, y0=20, x1=50, y1=20, width=0.75, color="#ff0000")
    (op,) = _ops(el)
    assert isinstance(op, LineOp)
    assert (op.x0, op.y0, op.x1, op.y1, op.width) == _svg_attrs(
        svg_exporter._element_to_svg(el), "line", "x1", "y1", "x2", "y2", "stroke-width"
    )
    assert op.color == (1.0, 0.0, 0.0, 1.0)


@pytest.mark.parametrize(
    "fill, stroke, want_fill, want_stroke",
    [
        ("#00ff0080", "blue", (0.0, 1.0, 0.0, 128 / 255), (0.0, 0.0, 1.0, 1.0)),
        ("Transparent", "none", None, None),  # 色の名前は大文字小文字を区別しない
    ],
)
def test_rect_fill_and_stroke(fill, stroke, want_fill, want_stroke):
    box = Rect(5, 6, 70, 8)
    (op,) = _ops(RectElement(rect=box, fill=fill, stroke=stroke, stroke_width=2))
    assert isinstance(op, RectOp)
    assert (_box(op.rect), op.stroke_width) == (_box(box), 2)
    assert (op.fill, op.stroke) == (want_fill, want_stroke)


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
    boxes = [Rect(i * 3, 0, 2, 2) for i in range(svg_exporter.MERGE_MIN_RUN)]
    (op,) = _ops(
        *[RectElement(bbox=b, rect=b, fill="#000", stroke=None) for b in boxes]
    )
    assert isinstance(op, PathOp)
    assert op.segments[:5] == [
        ("M", (0.0, 0.0)),
        ("L", (2.0, 0.0)),
        ("L", (2.0, 2.0)),
        ("L", (0.0, 2.0)),
        ("Z", ()),
    ]
    assert len(op.segments) == 5 * len(boxes)


_RED, _BLUE = (255, 0, 0), (0, 0, 255)


def _image(orient=(1, 0, 0, 1), clip_d="") -> ImageElement:
    """左が赤・右が青の 2x1 の画像。"""
    im = Image.new("RGB", (2, 1), _RED)
    im.putpixel((1, 0), _BLUE)
    box = Rect(20, 30, 40, 20)
    return ImageElement(
        bbox=box, rect=box, img_bytes=png(im), ext="png", clip_d=clip_d, orient=orient
    )


def test_image_upright_with_clip():
    el = _image(clip_d="M20,30L60,30L40,50Z")
    (op,) = _ops(el)
    assert isinstance(op, ImageOp)
    assert _box(op.rect) == (20, 30, 40, 20)
    assert op.data == el.img_bytes and op.rotate == 0
    assert op.clip == [
        ("M", (20.0, 30.0)),
        ("L", (60.0, 30.0)),
        ("L", (40.0, 50.0)),
        ("Z", ()),
    ]


@pytest.mark.parametrize(
    "orient, turn", [((0, 1, -1, 0), 90), ((-1, 0, 0, -1), 180), ((0, -1, 1, 0), 270)]
)
def test_image_rotation_uses_rotate(orient, turn):
    el = _image(orient)
    (op,) = _ops(el)
    assert op.rotate == turn and op.data == el.img_bytes
    assert _box(op.rect) == (20, 30, 40, 20)


@pytest.mark.parametrize(
    "orient, size, pixels",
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
    with Image.open(io.BytesIO(op.data)) as im:
        w, h = im.size
        last = im.convert("RGB").getpixel((w - 1, h - 1))
        assert (im.size, [im.convert("RGB").getpixel((0, 0)), last]) == (size, pixels)


def test_scan_background_comes_first():
    data = png(Image.new("RGB", (1, 1), _RED))
    background = RasterBackground(data, Rect(0, 0, 300, 200))
    page = _page(LineElement(x0=0, y0=0, x1=9, y1=9), background=background)
    image, line = pdf_layout.page_to_pdf_spec(page).ops
    assert isinstance(image, ImageOp) and image.data == data
    assert image.rect.w == 300 and image.rotate == 0 and image.clip is None
    assert isinstance(line, LineOp)


# ---- 文字 (SVG と同じ折り方・大きさ・位置) ----


def _foo(s, w=30, **kw) -> TextElement:
    return text(s, 10, 100, w=w, font_family="Foo", **kw)


def _vertical(rotation, s, **kw) -> TextElement:
    """縦長の箱に回して置いた文字。"""
    el = text(s, 113, 200, font_family="Foo", rotation=rotation, **kw)
    el.bbox = Rect(100, 101.3, 16.5, 98.7)
    return el


def _advance(op) -> float:
    return sum(face.advance(t) for t, face in op.runs) * op.size


_NUDGE = 2e-3  # SVG の数値は小数 3 桁に丸めて出る


@pytest.mark.parametrize(
    "el",
    [
        _foo("abc"),  # 元のまま: 元の幅に合わせる
        _foo("ab", original_text="abc"),  # 置換: 収まれば中央
        _foo("abcdefgh", original_text="abc"),  # 収まらなければ縮める
        _foo("（", w=12),  # 箱の右端に寄せる約物
        _vertical(270, "Hello World 12345"),
        _vertical(90, "ab", original_text="Hello World 12345"),
        # 手で直した文字: 文言だけ・小さくして収める
        _foo("ab", original_text="ab", manual_style=ManualStyle()),
        _vertical(90, "ab", original_text="ab", manual_style=ManualStyle()),
        _foo("置換語句", original_text="x", manual_style=ManualStyle(size=6.0)),
        # 折り返した行: 縮めて収める・手で決めた大きさ・縦書きの向き
        wrapped("純資産比率（％）", 29.0),
        wrapped("純資産比率（％）", 29.0, manual_style=ManualStyle(size=7.0)),
        wrapped(
            "純資産比率（％）",
            0,
            bbox=Rect(100, 50, 22, 29.0),
            rotation=90,
            manual_style=ManualStyle(size=7.0),
        ),
    ],
)
def test_text_matches_svg(el):
    svg = ET.fromstring(svg_exporter._text_to_svg(el))
    lines = list(svg) or [svg]
    ops = _ops(el)
    assert ["".join(t for t, _ in op.runs) for op in ops] == [ln.text for ln in lines]
    style = svg.attrib
    align = {"middle": 0.5, "end": 1.0}.get(style.get("text-anchor"), 0.0)
    turn = re.match(r"rotate\((.*)\)$", style.get("transform", ""))
    for op, line in zip(ops, lines):
        width = _advance(op) * op.scale_x
        if "textLength" in style:
            assert width == pytest.approx(float(style["textLength"]), abs=_NUDGE)
        elif len(ops) == 1:
            assert op.scale_x == 1.0
        assert op.size == pytest.approx(float(style["font-size"]), abs=_NUDGE)
        assert op.x + align * width == pytest.approx(float(line.get("x")), abs=_NUDGE)
        face = op.runs[0][1]
        centered = "dominant-baseline" in style
        drop = (face.ascender + face.descender) / 2 * op.size if centered else 0
        assert op.y == pytest.approx(float(line.get("y")) + drop, abs=_NUDGE)
        turned = tuple(map(float, turn[1].split())) if turn else (0, op.x, op.y)
        assert (op.rotation, *op.pivot) == pytest.approx(turned, abs=_NUDGE)


@pytest.mark.parametrize(
    "el, runs",
    [
        (_foo("abc"), [("abc", "foo.ttf")]),
        (
            _foo("ab あい", w=60),
            [("ab ", "foo.ttf"), ("あい", "BIZUDPGothic-Regular.ttf")],
        ),
        # 手で決めた書体を先に使う。太字の無い書体なら、元が太字でも細字にする
        (
            _foo("A置換", manual_style=ManualStyle("BIZ UDPGothic")),
            [("A置換", "BIZUDPGothic-Regular.ttf")],
        ),
        (
            _foo("置換", weight=700, manual_style=ManualStyle("MS Gothic")),
            [("置換", "BIZUDPGothic-Regular.ttf")],
        ),
        (
            _foo("置換", weight=700, manual_style=ManualStyle("Meiryo")),
            [("置換", "BIZUDPGothic-Bold.ttf")],
        ),
    ],
)
def test_fonts_of_text(el, runs):
    (op,) = _ops(el)
    assert [(s, re.split(r"[\\/]", face.path)[-1]) for s, face in op.runs] == runs


def test_manual_cover_draws_rect_then_lines():
    el = text(
        "ab\ncd",
        10,
        110,
        size=12,
        w=30,
        font_family="Foo",
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch("zz", "ab\ncd"),
    )
    el.bbox = Rect(10, 80, 30, 30)
    svg = svg_exporter.page_to_svg(_page(el))
    rect, *lines = _ops(el)
    assert isinstance(rect, RectOp) and rect.stroke is None
    assert _box(rect.rect) == _svg_attrs(svg, "rect", "x", "y", "width", "height")
    assert rect.fill == (1.0, 1.0, 1.0, 1.0)
    ys = [float(y) for y in re.findall(r'<tspan x="[^"]*" y="([^"]*)"', svg)]
    drop = (0.4 - 0.1) / 2 * 12  # 縦の中央に置く分
    assert [op.y for op in lines] == pytest.approx([y + drop for y in ys])
    assert len(lines) == 2
    assert all(op.color == (0.0, 0.0, 0.0, 1.0) for op in lines)


def test_unreadable_image_under_a_cover_is_counted_like_svg():
    el = _foo("ab", invisible=True, dict_match=DictMatch("zz", "ab"))
    area = Rect(0, 60, 80, 60)
    broken = ImageElement(bbox=area, rect=area, img_bytes=b"broken")
    # 下に何も無ければ、紙の白で正しいので数えない
    for els, want in (((broken, el), 1), ((el,), 0)):
        svg_report, report = svg_exporter.ExportReport(), svg_exporter.ExportReport()
        svg_exporter.page_to_svg(_page(*els), report=svg_report)
        pdf_layout.page_to_pdf_spec(_page(*els), report=report)
        assert report.cover_fallback == svg_report.cover_fallback == want


def test_unreplaced_ocr_text_is_not_drawn():
    assert _ops(_foo("abc", invisible=True)) == []


# ---- ページ全体 ----


def test_grayscale_uses_gray_colors():
    def rgba(color):
        gray = to_gray_color(color)
        return tuple(int(gray[i : i + 2], 16) / 255 for i in (1, 3, 5)) + (1.0,)

    rect = RectElement(rect=Rect(0, 0, 50, 50), fill="#f15b66", stroke="#3366cc")
    line = LineElement(x0=0, y0=0, x1=9, y1=0, color="#00ff00")
    word = _foo("abc", color="#ff0000")
    r, ln, t = _ops(rect, line, word, grayscale=True)
    assert (r.fill, r.stroke) == (rgba("#f15b66"), rgba("#3366cc"))
    assert (ln.color, t.color) == (rgba("#00ff00"), rgba("#ff0000"))


def test_clip_drops_outside_elements_and_sets_area():
    inside = LineElement(bbox=Rect(20, 20, 10, 0), x0=20, y0=20, x1=30, y1=20)
    outside = LineElement(bbox=Rect(200, 150, 10, 0), x0=200, y0=150, x1=210, y1=150)
    page = _page(inside, outside)
    spec = pdf_layout.page_to_pdf_spec(page, clip=Rect(10, 10, 50, 40))
    assert spec.ops == _ops(inside)
    margin = svg_exporter.CLIP_MARGIN
    assert spec.origin == (10 - margin, 10 - margin)
    assert (spec.width, spec.height) == (50 + 2 * margin, 40 + 2 * margin)
    spec = pdf_layout.page_to_pdf_spec(_page())
    assert (spec.width, spec.height, spec.origin, spec.ops) == (300, 200, (0, 0), [])


# ---- 横の伸び率を持つ文字 (`stretch_x`) ----
# 幅を伸び率で割った箱で組んでから、左端を動かさずに横だけ伸ばして描く。SVG は transform の
# 行列、PDF は `scale_x` に出る。

_KIND_FIELDS = {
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
        text="外国債券外国債券", original_text="x", manual_cover=True, invisible=True
    ),
}
_KINDS = list(_KIND_FIELDS)


def _el(kind, **kw) -> TextElement:
    base = dict(
        bbox=Rect(40, 60, 80, 12),
        text="Abc",
        font_family="Foo",
        font_size=10.0,
        origin_x=40,
        origin_y=70,
        dict_match=DictMatch("x", "y"),
    )
    return TextElement(**{**base, **_KIND_FIELDS[kind], **kw})


@pytest.mark.parametrize("kind", _KINDS)
def test_stretch_wraps_the_narrow_layout_in_a_matrix(kind):
    el = _el(kind, stretch_x=2.0)
    svg = svg_exporter._text_to_svg(el)
    matrix = ' transform="matrix(2 0 0 1 -40 0)"'  # 左端 40 が動かない
    assert matrix in svg
    b = el.bbox
    narrow = replace(el, bbox=Rect(b.x, b.y, b.w / 2, b.h), stretch_x=1.0)
    assert svg.replace(matrix, "") == svg_exporter._text_to_svg(narrow)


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
    """箱を狭めた伸び率 1 の命令へ、SVG の行列を当てた値と一致する。"""
    k = 1.7
    el = _el(kind, stretch_x=k, rotation=rotation)
    ops = pdf_layout._text_ops(el, lambda c: c)
    svg = svg_exporter._text_to_svg(el)
    matrix = re.search(r"matrix\(([^)]*)\)", svg)[1].split()
    if svg_exporter.is_drawn_edited(el):
        flat = svg_exporter.local_copy(el)
        x0 = flat.bbox.x
    else:
        x0 = el.origin_x
        box = el.bbox
        if rotation:
            box = svg_exporter.turn_box(box, -rotation % 360, el.origin_x, el.origin_y)
        flat = replace(el, bbox=box, rotation=0)
    b = flat.bbox
    narrow = Rect(x0 + (b.x - x0) / k, b.y, b.w / k, b.h)
    base = pdf_layout._text_ops(replace(flat, bbox=narrow, stretch_x=1.0), lambda c: c)
    assert len(ops) == len(base) > 0
    for got, want in zip(ops, base):
        x = want.x * float(matrix[0]) + float(matrix[4])
        assert got.x == pytest.approx(x, abs=0.01)
        assert got.y == pytest.approx(want.y)
        assert got.scale_x == pytest.approx(want.scale_x * k)
        assert got.rotation == rotation
        if not rotation:
            assert got.pivot == (got.x, got.y)


def _scaled(el, sx, sy) -> TextElement:
    b = el.bbox
    return replace(
        el,
        bbox=Rect(b.x * sx, b.y * sy, b.w * sx, b.h * sy),
        font_size=el.font_size * sy,
        line_pitch=None if el.line_pitch is None else el.line_pitch * sy,
        stretch_x=sx / sy,
    )


# 3 字 x 8pt = 24pt がちょうど箱の幅。浮動小数の誤差で折り方が変わりやすい境目
@pytest.mark.parametrize("sx, sy", [(0.7, 0.7), (1.2, 0.9), (3.0, 1.0), (1.0, 1.9)])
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
    scaled_rows, scaled_size = text_wrap.element_layout(_scaled(el, sx, sy))
    assert scaled_rows == rows
    assert scaled_size == pytest.approx(size * sy, abs=1e-5)


@pytest.mark.parametrize("kind", ["short", "long", "wrap"])
@pytest.mark.parametrize("sx, sy", [(1.0, 2.0), (2.0, 1.0)])
def test_overflow_warning_is_the_same_after_scaling(kind, sx, sy):
    el = _el(kind)
    overflow = text_wrap.element_overflow(_scaled(el, sx, sy))
    assert overflow == text_wrap.element_overflow(el)
