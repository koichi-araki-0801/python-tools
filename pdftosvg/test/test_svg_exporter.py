"""ページを SVG に書き出す (`export/svg_exporter.py`)。

要素の取捨・グレー・範囲の切り出し・属性の書き方・小さな塗り矩形のまとめを見る。文字と画像の
置き方は `test_svg_text.py`。
"""

import base64
import io
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from dictionary.store import DictionaryStore
from engine.pdf_engine import load_document
from export import cover, font_embed, svg_exporter
from export.svg_exporter import _mime, page_to_svg
from model.document import Page, RasterBackground
from model.elements import (
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    sanitize_color,
)
from PIL import Image

from .builders import apply_dict, png, text

_RED_PNG = png(Image.new("RGB", (2, 2), (255, 0, 0)))


def _page(*elements) -> Page:
    """300x200 のページ。要素は渡した順に重なる。"""
    for z, el in enumerate(elements):
        el.z = z
    return Page(0, 300, 200, elements=list(elements))


def _rect(x, y, w, h, fill="#231f20", stroke=None, **kw) -> RectElement:
    box = Rect(x, y, w, h)
    return RectElement(bbox=box, rect=box, fill=fill, stroke=stroke, **kw)


def _line(x0, y0, x1, y1, color) -> LineElement:
    box = Rect(x0, y0, x1 - x0, y1 - y0)
    return LineElement(bbox=box, x0=x0, y0=y0, x1=x1, y1=y1, color=color)


def _image(clip_d="") -> ImageElement:
    box = Rect(20, 100, 40, 40)
    return ImageElement(
        bbox=box, rect=box, img_bytes=_RED_PNG, ext="png", clip_d=clip_d
    )


def _mixed_page() -> Page:
    """文字・線・矩形・曲線・画像を 1 つずつ置いたページ。"""
    curve = PathElement(
        bbox=Rect(120, 120, 40, 40),
        d="M120 120 C 130 100 150 160 160 160",
        stroke="#ff8800",
        fill=None,
    )
    return _page(
        text("Hello", 10, 20, color="#3333cc"),
        _line(10, 30, 110, 30, "#ff0000"),
        _rect(200, 150, 50, 30, fill="#00ff00", stroke="#0000ff"),
        curve,
        _image(),
    )


# ---- PDF から書き出すまで ----


@pytest.fixture
def vector_page(vector_pdf) -> Page:
    return load_document(str(vector_pdf)).pages[0]


def _texts(page) -> dict:
    return {e.text: e for e in page.elements if isinstance(e, TextElement)}


def test_vector_page(vector_page):
    svg = page_to_svg(vector_page)
    assert 'viewBox="0 0 300 200"' in svg
    assert "<line" in svg and "<rect" in svg and "Header A" in svg
    # PDF の Helvetica は Windows の Arial で描き、書体は埋め込まない
    assert "Arial" in svg and "Helvetica" not in svg and "@font-face" not in svg
    # 元のままの文字は、ベースラインに置いて元の幅に合わせる
    line = next(ln for ln in svg.splitlines() if "Value 123" in ln)
    assert "dominant-baseline" not in line
    assert f'y="{_texts(vector_page)["Value 123"].origin_y:g}"' in line
    assert 'textLength="' in line and 'lengthAdjust="spacingAndGlyphs"' in line


def test_text_is_painted_above_the_banner(banner_pdf):
    svg = page_to_svg(load_document(str(banner_pdf)).pages[0])
    assert svg.index("<rect") < svg.index("WHITE TITLE")


def test_deleted_element_is_not_exported(vector_page):
    _texts(vector_page)["Value 123"].deleted = True
    svg = page_to_svg(vector_page)
    assert "Value 123" not in svg and "Header A" in svg


def test_control_chars_do_not_break_the_xml(vector_page):
    _texts(vector_page)["Header A"].text = "\x01以下本書\x08において"
    svg = page_to_svg(vector_page)
    assert "以下本書において" in svg
    ET.fromstring(svg)


def test_replaced_word_embeds_only_the_used_glyphs(vector_page):
    store = DictionaryStore()
    store.add("Header A", "見出し A")
    assert apply_dict(vector_page, store) == 1
    svg = page_to_svg(vector_page)
    assert "見出し A" in svg and "Header A" not in svg
    assert "@font-face" in svg and "BIZ UDPGothic" in svg
    assert "data:font/woff2;base64," in svg
    assert len(svg) < 200_000  # 書体の全体は約 5MB
    assert page_to_svg(vector_page) == svg  # 書体を埋め込んでも同じ出力


def _replaced(page):
    store = DictionaryStore()
    store.add("Header A", "見出し A")
    assert apply_dict(page, store) == 1
    return page


def test_page_svg_url_fonts_skip_subset(vector_page, monkeypatch):
    # 画面の表示は同梱書体を切り出さず、サーバの `/fonts/` から丸ごと読ませる (切り出しが遅いため)
    def refuse(*_args):
        raise AssertionError("画面の表示で書体を切り出した")

    monkeypatch.setattr(font_embed, "_subset_woff2", refuse)
    svg = page_to_svg(_replaced(vector_page), annotate=True, font_source="url")
    assert 'font-family:"BIZ UDPGothic"' in svg
    assert 'src:url(/fonts/BIZUDPGothic-Regular.ttf) format("truetype")' in svg
    assert "data:font/woff2" not in svg


def test_page_svg_default_still_embeds(vector_page):
    svg = page_to_svg(_replaced(vector_page), annotate=True)
    assert "data:font/woff2;base64," in svg and "/fonts/" not in svg


def test_symbol_outside_the_bmp_is_exported():
    assert "\U0001f78e" in page_to_svg(_page(text("\U0001f78e", 10, 20)))


@pytest.mark.parametrize("grayscale", [False, True])
def test_same_page_gives_the_same_output(grayscale):
    page = _page(*_mixed_page().elements, *_cells(16), _image(_SHAPE))
    svg = page_to_svg(page, grayscale=grayscale)
    assert page_to_svg(page, grayscale=grayscale) == svg


# ---- グレー ----


def test_grayscale_converts_colors_and_images():
    page = _mixed_page()
    blue = png(Image.new("RGB", (2, 2), (0, 0, 255)))
    page.background = RasterBackground(png_bytes=blue, rect=Rect(0, 0, 300, 200))
    assert 'fill="#3333cc"' in page_to_svg(page)
    svg = page_to_svg(page, grayscale=True)
    assert 'fill="#444444"' in svg  # #3333cc の輝度
    colors = re.findall(r'"#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})', svg)
    assert colors and all(r == g == b for r, g, b in colors)
    images = re.findall(r'xlink:href="data:image/png;base64,([^"]+)"', svg)
    assert len(images) == 2
    for data in images:
        with Image.open(io.BytesIO(base64.b64decode(data))) as im:
            assert im.mode == "L"


# ---- 範囲の切り出し ----


@pytest.mark.parametrize(
    "clip, box, shown, hidden",
    [
        # 範囲の四辺に 6pt の余白を足す。ページの外へは出さない
        (Rect(0, 0, 100, 100), (0, 0, 106, 106), "Hello", 'x="200"'),
        (Rect(100, 100, 100, 100), (94, 94, 112, 106), 'd="M120 120', "Hello"),
        (Rect(50, 50, 100, 100), (44, 44, 112, 112), 'd="M120 120', "Hello"),
        (Rect(10, 20, 30, 40), (4, 14, 42, 52), 'x1="10"', 'x="200"'),
    ],
)
def test_clip(clip, box, shown, hidden):
    svg = page_to_svg(_mixed_page(), clip=clip)
    x, y, w, h = box
    size = f'width="{w}" height="{h}"'
    assert f'viewBox="{x} {y} {w} {h}"' in svg
    assert size in svg.split("<defs>")[0]
    # id は範囲ごとに変わる (複数のページを 1 つの文書に並べてもぶつからない)
    clip_id = f"clip-{x}-{y}-{w}-{h}"
    assert f'<clipPath id="{clip_id}"><rect x="{x}" y="{y}" {size}/>' in svg
    assert f'<g clip-path="url(#{clip_id})">' in svg
    assert svg.rstrip().endswith("</g>\n</svg>")
    assert shown in svg and hidden not in svg


def test_clip_takes_elements_on_its_edge_but_not_in_the_margin():
    page = _page(
        text("inside", 10, 20, w=20),
        text("margin", 52, 20, w=20),
        _line(10, 50, 50, 50, "#111111"),  # 範囲の下辺に乗る高さ 0 の線
        _line(50, 10, 50, 40, "#222222"),  # 右辺に乗る幅 0 の線
        _line(10, 60, 50, 60, "#333333"),  # 範囲の外の線
    )
    svg = page_to_svg(page, clip=Rect(0, 0, 50, 50))
    assert ">inside<" in svg and ">margin<" not in svg
    assert re.findall(r'stroke="(#\d+)"', svg) == ["#111111", "#222222"]


def test_clip_with_zero_size_is_rejected():
    with pytest.raises(ValueError):
        page_to_svg(_mixed_page(), clip=Rect(0, 0, 0, 10))


# ---- 画像の切り抜き ----

_SHAPE = "M20,100 L60,100 L60,140 Z"


def test_same_image_clip_is_defined_once():
    svg = page_to_svg(_page(_image(_SHAPE), _image(_SHAPE)))
    ((clip_id, shape),) = re.findall(
        r'<clipPath id="(imgclip-[0-9a-f]+)"><path d="([^"]*)"/></clipPath>', svg
    )
    assert shape == _SHAPE
    assert svg.count(f'clip-path="url(#{clip_id})"') == svg.count("<image ") == 2


def test_image_clip_survives_annotate():
    assert "clip" not in page_to_svg(_page(_image()))
    svg = page_to_svg(_page(_image(_SHAPE)), annotate=True)
    assert re.search(r'<image data-el="\d+" ', svg)
    assert 'clip-path="url(#imgclip-' in svg


def test_page_clip_and_image_clip_combine():
    svg = page_to_svg(_page(_image(_SHAPE), _image()), clip=Rect(0, 80, 100, 100))
    assert svg.count("<defs>") == 2
    assert '<g clip-path="url(#clip-0-74-106-112)">' in svg
    image, plain = re.findall(r"<image [^>]*>", svg)
    clip_id = re.search(r'<clipPath id="(imgclip-[0-9a-f]+)">', svg).group(1)
    assert f'clip-path="url(#{clip_id})"' in image
    assert "clip-path" not in plain


# ---- 半透明 ----


@pytest.mark.parametrize("gray", [False, True])
def test_opacity_is_written_apart_from_the_color(gray):
    """8 桁の色を Office は黒とみなすので、色と不透明度を別の属性で書く。"""
    svg = page_to_svg(
        _page(
            _rect(10, 10, 50, 50, fill="#ff000080", stroke="#00f8"),
            _line(10, 80, 60, 80, "#ff000080"),
            text("薄い字", 10, 120, color="#ff000080"),
        ),
        grayscale=gray,
    )
    assert not re.search(r'"#(?:[0-9a-f]{4}|[0-9a-f]{8})"', svg)
    assert svg.count('fill-opacity="0.502"') == 2
    assert svg.count('stroke-opacity="0.502"') == 1
    assert svg.count('stroke-opacity="0.533"') == 1


def test_invisible_translucent_text_is_valid_xml():
    el = text("OCR", 10, 20, color="#00000080", invisible=True)
    (node,) = ET.fromstring(page_to_svg(_page(el), annotate=True))
    assert (node.get("fill"), node.get("fill-opacity")) == ("#000000", "0")


# ---- 属性の書き方 (書き出した SVG に、別の要素を差し込ませない) ----

# 属性を閉じて要素を差し込む形
_BREAKOUT = '#000"/><script>alert(document.domain)</script><rect stroke="#000'


@pytest.mark.parametrize(
    "color",
    [
        None,
        "#fff",
        "#ffff",
        "#112233",
        "#11223344",
        "rebeccapurple",
        "none",
        "currentColor",
    ],
)
def test_sanitize_color_accepts(color):
    assert sanitize_color(color) == color


# rgb()/hsl() は CSS で宣言を増やせ、url() は外部参照と javascript: の入口になる
@pytest.mark.parametrize(
    "color",
    [
        _BREAKOUT,
        "rgb(0,0,0)",
        "hsl(0,0%,0%)",
        "url(#x)",
        "javascript:alert(1)",
        1,
    ],
)
def test_sanitize_color_rejects(color):
    with pytest.raises(ValueError):
        sanitize_color(color)


@pytest.mark.parametrize(
    "el",
    [
        _rect(10, 10, 50, 20, fill=None, stroke=_BREAKOUT),
        _rect(10, 10, 50, 20, fill=_BREAKOUT),
        _line(0, 0, 10, 0, _BREAKOUT),
        text("x", 0, 10, color=_BREAKOUT),
    ],
    ids=["stroke", "fill", "line", "text"],
)
def test_bad_color_in_the_model_is_not_written(el):
    """RPC の検査を通らずに入った色も、書き出しで止める。"""
    with pytest.raises(ValueError):
        page_to_svg(_page(el))


def test_text_is_escaped_not_dropped():
    svg = page_to_svg(_page(text('a"><script>alert(1)</script>', 0, 10)))
    assert "<script" not in svg and "&lt;script&gt;" in svg


@pytest.mark.parametrize(
    "ext, expected",
    [
        ("png", "image/png"),
        ("JPG", "image/jpeg"),
        # 表に無い拡張子は、PDF の値をそのまま MIME にしない
        ("svg+xml", "application/octet-stream"),
        ("html", "application/octet-stream"),
    ],
)
def test_mime(ext, expected):
    assert _mime(ext) == expected


def test_no_attribute_is_built_with_a_raw_f_string():
    """属性は `_attr` か `quoteattr` で書く。f-string で `name="{値}"` と書いた行を見つける。

    見つけるのは、`="` の直後に式が来る 1 行の形だけ (`.format()` や `+` でつなぐ形は見ない)。
    """
    export_dir = Path(__file__).resolve().parents[1] / "src" / "export"
    files = sorted(export_dir.glob("**/*.py"))
    assert len(files) >= 3, f"調べるファイルが見つからない: {export_dir}"
    found = [
        f"{path.name}:{n}: {line.strip()}"
        for path in files
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r'=\\?"\{[^}]*\}', line)
    ]
    assert found == []


# ---- 小さな塗り矩形を 1 本のパスにまとめる ----
# QR のように 1 セルずつ塗った図は、<rect> のままだとセルの境目が白く透ける。各辺 5pt 以下で
# 同じ色の矩形が 16 個以上続く並びだけをまとめ、帯・棒グラフ・罫線は個別に残す。


def _cells(n: int, y: float = 10, *, step=2.0, w=2.0, h=2.0, **kw) -> list:
    """y の行に、小さな矩形を x=10 から n 個並べる。"""
    return [_rect(10 + step * i, y, w, h, **kw) for i in range(n)]


@pytest.mark.parametrize(
    "elements, paths, rects",
    [
        (_cells(16), 1, 0),
        (_cells(15), 0, 15),
        (_cells(16, step=5.5, w=5.0, h=5.0), 1, 0),
        (_cells(16, step=5.5, w=5.01, h=5.01), 0, 16),
        (_cells(16, h=6.0), 0, 16),  # 高さだけが上限を超える
        (_cells(16, stroke="#000000"), 0, 16),
        # 半透明の色は、重なりの濃さが変わる。前後の空白は落としてから見る
        (_cells(16, fill="#231f2080"), 0, 16),
        (_cells(16, fill="#0008"), 0, 16),
        (_cells(16, fill=" #231f2080 "), 0, 16),
        # 負の幅は <rect> なら描かれないが、パスにすると逆向きに描かれて穴が開く
        (_cells(16, w=-2.0), 0, 16),
        # 途中に別のものが挟まれば、並びは途切れる
        (_cells(10) + _cells(10, fill="#ff0000"), 0, 20),
        (_cells(10) + [_rect(0, 0, 40, 40)] + _cells(10, y=20), 0, 21),
        (_cells(10) + [text("字", 30, 38)] + _cells(10, y=20), 0, 20),
        (
            _cells(10) + [text("字", 30, 38, invisible=True)] + _cells(10, y=20),
            0,
            20,
        ),
    ],
)
def test_which_cells_are_merged(elements, paths, rects):
    svg = page_to_svg(_page(*elements))
    assert (svg.count("<path"), svg.count("<rect")) == (paths, rects)


def _d(cells) -> str:
    return " ".join(
        f"M{c.rect.x:g},{c.rect.y:g}H{c.rect.x1:g}V{c.rect.y1:g}H{c.rect.x:g}Z"
        for c in cells
    )


def test_merged_path_and_single_rect_output():
    cells = _cells(16)
    (path,) = re.findall(r"<path [^>]*/>", page_to_svg(_page(*cells)))
    assert f'd="{_d(cells)}"' in path
    assert 'fill="#231f20"' in path and 'stroke="none"' in path
    assert (
        '<rect x="10" y="10" width="2" height="2" fill="#231f20" stroke="none"'
        ' stroke-width="1"/>'
    ) in page_to_svg(_page(*_cells(1)))
    gray = page_to_svg(_page(*_cells(16, fill="#ff0000")), grayscale=True)
    assert re.search(r'<path [^>]*fill="#4c4c4c"', gray)


def test_deleted_cell_is_skipped_and_neighbors_merge():
    cells = _cells(17)
    cells[8].deleted = True
    svg = page_to_svg(_page(*cells))
    assert f'd="{_d(cells[:8] + cells[9:])}"' in svg


def test_only_cells_inside_the_clip_are_counted():
    clip = Rect(5, 5, 40, 20)
    head, far, tail = _cells(8), _rect(90, 90, 2, 2, fill="#ff0000"), _cells(8, y=12)
    svg = page_to_svg(_page(*head, far, *tail), clip=clip)
    assert f'd="{_d(head + tail)}"' in svg  # 範囲外の要素が挟まっても途切れない
    # 範囲内は 15 個なのでまとめない (<rect> の残り 1 つは範囲の clipPath)
    svg = page_to_svg(_page(*_cells(15), _rect(90, 90, 2, 2)), clip=clip)
    assert (svg.count("<path"), svg.count("<rect")) == (0, 15 + 1)


def test_merged_cells_keep_the_paint_order():
    black, red = _cells(16), _cells(16, y=20, fill="#ff0000")
    svg = page_to_svg(_page(*black, *red, text("AFTER", 60, 68)))
    order = [f'd="{_d(black)}"', f'd="{_d(red)}"', "AFTER"]
    assert [svg.index(s) for s in order] == sorted(svg.index(s) for s in order)


def test_screen_keeps_one_rect_per_cell():
    cells = _cells(16)
    svg = page_to_svg(_page(*cells), annotate=True)
    assert svg.count("<rect") == 16
    assert all(f'data-el="{c.id}"' in svg for c in cells)


def test_qr_cells_pdf_exports_as_one_path(qr_cells_pdf):
    page = load_document(str(qr_cells_pdf)).pages[0]
    assert [e.kind for e in page.elements] == ["rect"] * 25
    svg = page_to_svg(page)
    assert "<rect" not in svg
    (d,) = re.findall(r'<path d="([^"]+)"', svg)
    assert d.count("M") == 25


def test_text_color_is_taken_only_from_the_visible_image():
    """切り抜かれた画像の上の文字は、見える所 (`bbox`) の画素だけから色を採る。

    画像の右半分 (赤) は切り抜かれて見えないので、端をまたぐ文字の色に使わない。
    """
    picture = Image.new("RGB", (20, 20), (255, 255, 255))
    picture.paste((255, 0, 0), (10, 0, 20, 20))
    image = ImageElement(
        z=1,
        bbox=Rect(0, 0, 10, 20),
        rect=Rect(0, 0, 20, 20),
        img_bytes=png(picture),
        clip_d="M0,0H10V20H0Z",
    )
    word = text("word", 2, 8, size=4, w=10, z=2)
    sampler = svg_exporter.cover_sampler([image, word], lambda d, e: (d, e), None)
    decoded = cover.decode_image(image.img_bytes)
    visible = cover.sample_colors(decoded, image.rect, Rect(2, 4, 8, 4))
    assert sampler(word) == visible
