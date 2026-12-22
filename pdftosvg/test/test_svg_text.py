"""SVG に文字と画像を置く場所・大きさ・向き (`export/svg_exporter.py`)。

ページ全体の書き出しは `test_svg_exporter.py`、同じ置き方の PDF は `test_pdf_layout.py`。
"""

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import pymupdf
import pytest
from dictionary.store import DictionaryStore
from engine import pdf_engine
from engine.pdf_engine import load_document
from export import cover, svg_exporter
from export.grayscale import to_gray_image
from export.svg_exporter import ExportReport, page_to_svg
from model.document import Page, RasterBackground
from model.elements import (
    DictMatch,
    ImageElement,
    ManualStyle,
    Rect,
    TextElement,
    image_local_rect,
)
from PIL import Image
from web import rpc_edit

from .builders import apply_dict, png, text, wrapped
from .pdfs import build_rotated_clipped_image_pdf, build_rotated_ocr_pdf


def _page(*elements) -> Page:
    return Page(0, 300.0, 200.0, elements=list(elements))


def _attrs(el) -> dict:
    """`el` を描いた `<text>` の属性。"""
    return ET.fromstring(svg_exporter._text_to_svg(el)).attrib


def _line_with(svg: str, needle: str) -> str:
    return next(ln for ln in svg.splitlines() if needle in ln)


# ---- 置換した語 ----


def _replaced_line(tmp_path, lines, target) -> str:
    """`lines` を辞書で `target` に置換して書き出した SVG の、`<text>` の行。"""
    store = DictionaryStore(tmp_path / "d.json")
    source = "".join(el.text for el in lines)
    store.add(source, target, joined=len(lines) > 1)
    page = _page(*lines)
    assert apply_dict(page, store) == 1
    return _line_with(page_to_svg(page), "<text")


def _two_lines(w=20, y=100):
    return [text("商品", 50, y, w=w), text("名称", 50, y + 12, w=w)]


_GOTHIC = """font-family='sans-serif, "BIZ UDPGothic", sans-serif'"""
_SANS = 'font-family="sans-serif, sans-serif"'


@pytest.mark.parametrize(
    "lines, target, expected",
    [
        # 1 行の語: 箱に収まれば中央、収まらなければ左端から箱の幅に縮める
        (
            [text("Qty", 150, 100)],
            "計",
            f'<text x="170" y="94" dominant-baseline="central" text-anchor="middle" '
            f'{_GOTHIC} font-size="12" fill="#000000">計</text>',
        ),
        (
            [text("Qty", 150, 100, w=20)],
            "Quantity Ordered",
            f'<text x="150" y="94" dominant-baseline="central" {_SANS} font-size="12"'
            ' fill="#000000" textLength="20" lengthAdjust="spacingAndGlyphs">'
            "Quantity Ordered</text>",
        ),
        # 折り返した行: 最後の行のベースラインに、元の行揃えで置く
        (
            _two_lines(),
            "品",
            f'<text x="50" y="112" {_GOTHIC} font-size="12" fill="#000000">品</text>',
        ),
        (
            [text("大", 40, 100, w=40), text("計", 50, 112, w=20)],
            "計",
            f'<text x="60" y="112" text-anchor="middle" {_GOTHIC} font-size="12"'
            ' fill="#000000">計</text>',
        ),
        (
            [text("大", 40, 100, w=40), text("計", 60, 112, w=20)],
            "計",
            f'<text x="80" y="112" text-anchor="end" {_GOTHIC} font-size="12"'
            ' fill="#000000">計</text>',
        ),
        (
            _two_lines(w=60),
            "Product Name",
            f'<text x="50" y="100" {_SANS} font-size="12" fill="#000000">'
            '<tspan x="50" y="100">Product</tspan>'
            '<tspan x="50" y="112">Name</tspan></text>',
        ),
    ],
)
def test_replaced_word_output(tmp_path, lines, target, expected):
    assert _replaced_line(tmp_path, lines, target) == expected


def _tspan_ys(line) -> list:
    return [float(y) for y in re.findall(r'<tspan x="[^"]*" y="([^"]*)"', line)]


@pytest.mark.parametrize(
    "lines, target, ys",
    [
        # 元の行数以下なら下揃え、超えたら 1 行目から下へ並べる
        (_two_lines(w=60), "売上\n総利益", [100, 112]),
        (_two_lines(w=60), "A\nB\nC", [100, 112, 124]),
        ([*_two_lines(), text("欄", 50, 124, w=20)], "A\nB", [112, 124]),
        # 1 行の語は、1 行目を箱の縦中央に置く
        ([text("Qty", 150, 100)], "A\nB", [94, 94 + 14.4]),
    ],
)
def test_lines_of_replaced_word(tmp_path, lines, target, ys):
    assert _tspan_ys(_replaced_line(tmp_path, lines, target)) == ys


def test_long_word_wraps_in_the_joined_box(tmp_path):
    line = _replaced_line(tmp_path, _two_lines(), "営業外収益合計")
    assert line.count("<tspan") >= 2


def test_empty_word_has_no_tspan():
    el = text("", 150, 100, dict_match=DictMatch(source="Qty", target=""))
    assert "<tspan" not in page_to_svg(_page(el))


def test_shrunk_word_is_not_stretched():
    attrs = _attrs(wrapped("純資産比率（％）", 29.0))
    assert float(attrs["font-size"]) < 9.0 and "textLength" not in attrs


def _cover(s, **kw) -> TextElement:
    """(50, 88) から幅 20・高さ 12 の、下の字を隠して描く文字。"""
    kw = {"invisible": True, "dict_match": DictMatch("", s), **kw}
    return text(s, 50, 100, w=20, **kw)


def test_two_line_cover_is_centered_on_the_box():
    line = _line_with(page_to_svg(_page(_cover("A\nB", manual_cover=True))), "<text")
    assert _tspan_ys(line) == [94 - 7.2, 94 + 7.2]
    # SVG 1.1 のビューアは tspan へ継承しないので、各 tspan にも付ける
    assert line.count('dominant-baseline="central"') == 3


def _rect_box(svg) -> tuple:
    rect = re.search(
        r'<rect x="([^"]*)" y="([^"]*)" width="([^"]*)" height="([^"]*)"', svg
    )
    return tuple(map(float, rect.groups()))


def test_cover_rect_grows_to_cover_all_lines():
    """行が増えたら、隠す矩形を最後の行の下端まで広げる (元の字を透かさない)。"""
    svg = page_to_svg(_page(_cover("A\nB\nC", original_text="Qty")))
    _x, y, _w, h = _rect_box(svg)
    ys = _tspan_ys(svg)
    assert len(ys) == 3
    assert h > 12 and y <= 88 and y + h >= ys[-1] + 0.25 * 12


# ---- 元のままの文字 ----


@pytest.mark.parametrize(
    "s, w, x, anchor, stretched",
    [
        # 全角の約物 1 字は、字面のある側へ寄せる。引き伸ばすと隣の約物と重なって潰れる
        *[(ch, 11.5, "111.5", "end", False) for ch in "［「（【〔"],
        *[(ch, 11.5, "100", None, False) for ch in "］」）、。"],
        ("・", 11.5, "105.75", "middle", False),
        # 半角の約物・2 字以上・約物でない字は、元の幅に合わせる
        ("(", 5.75, "100", None, True),
        ("［実践", 34.5, "100", None, True),
        ("実", 11.5, "100", None, True),
    ],
)
def test_fullwidth_punctuation(s, w, x, anchor, stretched):
    a = _attrs(text(s, 100, 60, size=11.5, w=w, font_family="BIZ UDPGothic"))
    assert (a["x"], a.get("text-anchor"), "textLength" in a) == (x, anchor, stretched)


@pytest.mark.parametrize("weight, expected", [(300, "300"), (400, None), (700, "700")])
def test_font_weight(weight, expected):
    el = text("字", 10, 20, font_family="Noto Serif JP", weight=weight)
    assert _attrs(el).get("font-weight") == expected


# ---- 向きのある文字 ----


def _vertical(rotation, **kw) -> TextElement:
    """縦長の箱 (幅 16.5・高さ 98.7) に、横書きの文字列を回して置いた文字。"""
    base = dict(
        bbox=Rect(100, 601.3, 16.5, 98.7),
        text="Hello World 12345",
        font_size=12,
        origin_x=113,
        origin_y=700,
        rotation=rotation,
    )
    return TextElement(**{**base, **kw})


def test_rotated_text_turns_about_origin_with_run_length():
    a = _attrs(_vertical(270))
    assert (a["transform"], a["textLength"]) == ("rotate(270 113 700)", "98.7")
    assert "transform" not in _attrs(_vertical(0))


def test_replaced_rotated_text_turns_about_the_box_center():
    a = _attrs(_vertical(90, text="置換語", original_text="x"))
    assert a["transform"] == "rotate(90 108.25 650.65)"


def test_multiline_rotated_text_has_one_transform():
    el = _vertical(90, text="一行目\n二行目", original_text="x", manual_cover=True)
    svg = svg_exporter._text_to_svg(el, edited=True)
    assert svg.startswith("<text transform=")
    assert svg.count("transform") == 1


def test_rotated_cover_rect_widens_across_lines():
    # 90 度の文字の行は、表示上の横へ並ぶ
    s = "一行目\n二行目\n三行目\n四行目"
    el = _vertical(90, text=s, original_text="x", manual_cover=True, invisible=True)
    colors = cover.CoverColors("#ffffff", "#000000", False)
    x, y, w, h = _rect_box(svg_exporter._cover_svg(el, colors, colors.foreground))
    assert (y, h) == (601.3, 98.7)
    assert x < 100 and w > 16.5


_TURN = {
    90: lambda dx, dy: (-dy, dx),
    180: lambda dx, dy: (-dx, -dy),
    270: lambda dx, dy: (dy, -dx),
}


@pytest.mark.parametrize(
    "rotation, origin, end, middle",
    [
        (90, (100, 600), (100, 612), (100, 606)),
        (180, (112, 600), (100, 600), (106, 600)),
        (270, (112, 612), (112, 600), (112, 606)),
    ],
)
def test_rotated_punctuation(rotation, origin, end, middle):
    """12pt 角の箱の約物は、回した後に、字の進む先の端 (「（」) か中央 (「・」) へ来る。"""
    for s, anchor, expected in (("（", "end", end), ("・", "middle", middle)):
        el = TextElement(
            bbox=Rect(100, 600, 12, 12),
            text=s,
            font_size=12,
            origin_x=origin[0],
            origin_y=origin[1],
            rotation=rotation,
        )
        a = _attrs(el)
        assert a["text-anchor"] == anchor
        turned = re.fullmatch(r"rotate\((\S+) (\S+) (\S+)\)", a["transform"]).groups()
        angle, cx, cy = map(float, turned)
        dx, dy = _TURN[int(angle)](float(a["x"]) - cx, float(a["y"]) - cy)
        assert (cx + dx, cy + dy) == pytest.approx(expected)


def _under(size, rotation, at=0, **kw) -> TextElement:
    return TextElement(
        bbox=Rect(at, at, size, size), text="字", rotation=rotation, **kw
    )


@pytest.mark.parametrize(
    "below, expected",
    [
        ([_under(10, 90), _under(50, 270, at=20)], 270),  # 重なりが大きいほう
        ([_under(10, 270), _under(10, 90, at=50)], 270),  # 同じ広さなら先のほう
        # 削除した文字と、利用者が置いた文字は見ない
        (
            [
                _under(100, 90, deleted=True),
                _under(100, 180, manual_cover=True),
                _under(10, 270),
            ],
            270,
        ),
        ([_under(10, 90, at=200), _under(10, 180, deleted=True)], 0),
    ],
)
def test_added_text_takes_the_rotation_below(below, expected):
    assert rpc_edit._cover_rotation(_page(*below), Rect(0, 0, 100, 100)) == expected


# ---- 手で決めた書体・大きさ・太さ ----


def _edited(style, s="置換語", w=200, **kw) -> TextElement:
    kw = {"font_family": "Arial", "dict_match": DictMatch("Qty", s), **kw}
    return text(s, 50, 100, w=w, original_text="Qty", manual_style=style, **kw)


@pytest.mark.parametrize(
    "el, family, size, weight",
    [
        (_edited(None), "Arial", "12", None),
        (_edited(ManualStyle()), "Arial", "12", None),
        (_edited(ManualStyle(family="MS Mincho")), "MS Mincho", "12", None),
        (_edited(ManualStyle(weight=700)), "Arial", "12", "700"),
        (_edited(ManualStyle(size=6.0)), "Arial", "6", None),
        # 太字の無い書体へ替えたら、元が太字でも細字で描く
        (_edited(ManualStyle("MS Mincho"), weight=700), "MS Mincho", "12", None),
        # 文言が元のままでも、手の値があれば編集済みの描き方 (箱の縦中央) にする
        (_edited(ManualStyle("Meiryo"), s="Qty"), "Meiryo", "12", None),
    ],
)
def test_manual_style(el, family, size, weight):
    a = _attrs(el)
    assert a["font-family"].split(",")[0] == f'"{family}"'
    assert (a["font-size"], a.get("font-weight")) == (size, weight)
    assert a["dominant-baseline"] == "central"


def test_manual_bold_font_is_embedded():
    el = _edited(ManualStyle(family="BIZ UDPGothic", weight=700))
    faces = re.findall(r"@font-face\{[^}]*\}", page_to_svg(_page(el)))
    assert any(
        'font-family:"BIZ UDPGothic"' in f and "font-weight:600 1000" in f
        for f in faces
    )


def test_manual_size_that_fits_is_centered():
    # 元の 12pt では幅 30 を超えるので箱の幅に縮める。6pt にすると収まる
    over = _attrs(_edited(None, s="置換語句", w=30))
    assert "textLength" in over and "text-anchor" not in over
    fixed = _attrs(_edited(ManualStyle(size=6.0), s="置換語句", w=30))
    assert "textLength" not in fixed and fixed["text-anchor"] == "middle"


@pytest.mark.parametrize("style, pitch", [(None, 14.4), (ManualStyle(size=6.0), 7.2)])
@pytest.mark.parametrize(
    "kw",
    [
        dict(wrap_align="left", line_pitch=14.4, wrap_line_count=3),
        dict(manual_cover=True),  # 行間の記録が無ければ、字の大きさから決める
    ],
)
def test_line_pitch_follows_the_manual_size(kw, style, pitch):
    ys, _ = svg_exporter.line_ys(_edited(style, **kw), 2)
    assert ys[1] - ys[0] == pytest.approx(pitch)


# ---- 画像の上の OCR 文字 ----


@pytest.fixture
def ocr_page(ocr_layer_pdf) -> Page:
    """上端の帯 (#c8dcf0) と白地の上に、見えない文字を 1 行ずつ持つページ。"""
    return load_document(str(ocr_layer_pdf)).pages[0]


def _replace(page, tmp_path, **words) -> None:
    store = DictionaryStore(tmp_path / "d.json")
    sources = {"header": "Header Text", "body": "Body line one"}
    for key, target in words.items():
        store.add(sources[key], target)
    assert apply_dict(page, store) == len(words)


def test_unreplaced_ocr_text_is_not_exported(ocr_page):
    for e in ocr_page.elements:
        if isinstance(e, TextElement) and e.invisible:
            e.font_family = "BIZ UDPGothic"
    svg = page_to_svg(ocr_page)
    assert "Header Text" not in svg and "Body line one" not in svg
    assert "visible text" in svg
    assert "<style>" not in svg  # 出さない文字の書体は埋め込まない


def test_unreplaced_ocr_text_is_transparent_on_screen(ocr_page):
    svg = page_to_svg(ocr_page, annotate=True)
    line = _line_with(svg, "Header Text")
    assert line.startswith("<text data-el=")
    # fill が無いと当たり判定から外れ、クリックで取り込めない
    assert 'fill-opacity="0"' in line and ' fill="' in line
    assert "fill-opacity" not in _line_with(svg, "visible text")


def test_replaced_ocr_text_is_covered_with_the_image_color(ocr_page, tmp_path):
    _replace(ocr_page, tmp_path, header="見出し", body="本文")
    svg = page_to_svg(ocr_page)
    rect, word = _line_with(svg, "見出し").split("<text")
    assert rect.startswith("<g><rect ") and word.endswith("</text></g>")
    assert 'fill="#c8dcf0"' in rect and 'fill="#000000"' in word
    assert 'dominant-baseline="central"' in word
    assert 'fill="#ffffff"' in _line_with(svg, "本文").split("<text")[0]

    el = next(e for e in ocr_page.elements if getattr(e, "text", "") == "見出し")
    line = _line_with(page_to_svg(ocr_page, annotate=True), "見出し")
    assert line.startswith(f'<g data-el="{el.id}"><rect ')
    assert line.count("data-el=") == 1


def test_grayscale_cover_matches_the_grayscaled_image(ocr_page, tmp_path):
    """矩形の色は、灰色にした画像から採る (元の画像から採ると、矩形だけが暗くなる)。"""
    _replace(ocr_page, tmp_path, header="見出し")
    el = next(e for e in ocr_page.elements if getattr(e, "text", "") == "見出し")
    img = next(e for e in ocr_page.elements if e.kind == "image")
    gray, _ext = to_gray_image(img.img_bytes, img.ext)
    expected = cover.sample_colors(cover.decode_image(gray), img.rect, el.bbox)
    svg = page_to_svg(ocr_page, grayscale=True)
    rect, word = _line_with(svg, "見出し").split("<text")
    assert expected.background == "#dfdfdf"
    assert f'fill="{expected.background}"' in rect
    assert f'fill="{expected.foreground}"' in word


def test_unreadable_image_is_covered_in_white_and_counted(
    ocr_page, tmp_path, monkeypatch
):
    _replace(ocr_page, tmp_path, header="見出し")
    monkeypatch.setattr(cover, "MAX_GRAY_IMAGE_PIXELS", 10)
    report = ExportReport()
    svg = page_to_svg(ocr_page, report=report)
    assert 'fill="#ffffff"' in _line_with(svg, "見出し").split("<text")[0]
    assert report.cover_fallback == 1
    assert page_to_svg(ocr_page) == svg  # 件数を受け取らなくても同じ出力


def test_cover_color_from_the_scanned_background():
    """画像の要素が無いスキャンページでは、ページの背景から色を採る。"""
    box = Rect(0, 0, 10, 10)
    page = Page(0, 10, 10, is_scanned=True)
    background = png(Image.new("RGB", (10, 10), (10, 20, 30)))
    page.background = RasterBackground(png_bytes=background, rect=box)
    page.elements = [
        text(
            "見出し",
            0,
            10,
            size=10,
            w=10,
            invisible=True,
            manual_cover=True,
            dict_match=DictMatch("Header", "見出し"),
        )
    ]
    rect, word = _line_with(page_to_svg(page), "<g><rect").split("<text")
    assert 'fill="#0a141e"' in rect and 'fill="#ffffff"' in word


# ---- 画像の向き ----


def _extract(path) -> Page:
    with pymupdf.open(str(path)) as doc:
        return pdf_engine._extract_page(doc[0], 0)


def _image_of(page) -> ImageElement:
    return next(e for e in page.elements if isinstance(e, ImageElement))


def _image(orient=(1, 0, 0, 1), **kw) -> ImageElement:
    box = Rect(0, 0, 300, 200)
    return ImageElement(bbox=box, rect=box, img_bytes=b"x", orient=orient, **kw)


def test_upright_image_has_no_transform(ocr_page):
    img = _image_of(ocr_page)
    assert img.orient == (1, 0, 0, 1)
    assert "transform=" not in svg_exporter._element_to_svg(img)


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_rotated_scan_is_drawn_upright(tmp_path, rotate):
    """画素を `<image>` の位置と transform で写すと、帯の色だけが上端の 40pt に来る。"""
    page = _extract(build_rotated_ocr_pdf(tmp_path / "t.pdf", rotate))
    img = _image_of(page)
    assert (img.rect.w, img.rect.h) == pytest.approx((300, 200), abs=0.5)
    svg = svg_exporter._element_to_svg(img)
    x, y, w, h = (
        float(re.search(rf' {k}="([-\d.]+)"', svg).group(1))
        for k in ("x", "y", "width", "height")
    )
    matrix = re.search(r"matrix\(([^)]*)\)", svg).group(1).split()
    _a, b, _c, d, _e, f = map(float, matrix)
    im = Image.open(io.BytesIO(img.img_bytes)).convert("RGB")
    for px, py in (
        (im.width // 2, 5),
        (5, im.height // 2),
        (im.width - 5, im.height // 2),
        (im.width // 2, im.height - 5),
    ):
        lx = x + (px + 0.5) / im.width * w
        ly = y + (py + 0.5) / im.height * h
        dy = b * lx + d * ly + f
        assert (im.getpixel((px, py)) == (200, 220, 240)) == (dy < 40)

    # 隠す色も、表示上で文字の下にある帯から採る
    _replace(page, tmp_path, header="置換")
    assert "#c8dcf0" in page_to_svg(page)


def test_image_local_rect_swaps_when_orient_turns():
    assert image_local_rect(_image((0, 1, -1, 0))) == Rect(50, -50, 200, 300)
    assert image_local_rect(_image((-1, 0, 0, -1))) == Rect(0, 0, 300, 200)


def test_clipped_image_on_rotated_page(tmp_path):
    img = _image_of(_extract(build_rotated_clipped_image_pdf(tmp_path / "k.pdf")))
    assert (img.rect.x, img.rect.y, img.rect.x1, img.rect.y1) == pytest.approx(
        (50, 50, 250, 150), abs=0.5
    )
    pts = {
        tuple(map(float, p)) for p in re.findall(r"(-?[\d.]+),(-?[\d.]+)", img.clip_d)
    }
    assert sorted(pts) == pytest.approx([(50, 150), (250, 50), (250, 150)], abs=0.5)
    # 切り抜きは外側の <g> に付ける (<image> に付けると、切り抜く形まで回る)
    svg = svg_exporter._element_to_svg(img)
    assert re.fullmatch(
        r'<g clip-path="url\(#[^"]+\)">'
        r'<image (?:(?!clip-path)[^>])*transform="matrix\((?:(?!clip-path)[^>])*></g>',
        svg,
    )


@pytest.mark.parametrize("orient", [(1, 0, 0, 1), (0, 1, -1, 0)])
def test_only_stretched_image_ignores_aspect_ratio(orient):
    img = _image(orient)
    assert "preserveAspectRatio" not in page_to_svg(_page(img))
    stretched = page_to_svg(_page(replace(img, stretched=True)))
    assert 'preserveAspectRatio="none"' in stretched
