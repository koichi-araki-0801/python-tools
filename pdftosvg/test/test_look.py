"""書き出した SVG と PDF が、元の PDF と同じ見た目になるかを、数点の色で比べるテスト。

`LOOKS` の 1 行が 1 つの PDF である。見た目の不具合を直したら、ここへ行を足す。
"""

import base64
import io
from dataclasses import dataclass
from typing import Callable, Tuple

import pymupdf
import pytest
from engine.pdf_engine import PdfWriter, load_document
from export import pdf_fonts
from export.pdf_layout import page_to_pdf_spec
from export.svg_exporter import page_to_svg
from PIL import Image

from .builders import png

_SIZE = 200  # 紙の幅と高さ (pt)
_TOL = 8  # 色の成分ごとの許容差 (画像の圧縮と丸めの分)
_BOX = pymupdf.Rect(50, 50, 150, 150)
_RED, _GREEN, _BLUE = (255, 0, 0), (0, 128, 0), (0, 0, 255)


def _encoded(image: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format=fmt)
    return buf.getvalue()


def _framed(mode: str, outside, inside) -> Image.Image:
    """100x100 の画像。中央の 50x50 が `inside`、周りが `outside`。"""
    image = Image.new(mode, (100, 100), outside)
    image.paste(inside, (25, 25, 75, 75))
    return image


def _green_page() -> Tuple[pymupdf.Document, pymupdf.Page]:
    doc = pymupdf.open()
    page = doc.new_page(width=_SIZE, height=_SIZE)
    page.draw_rect(page.rect, color=None, fill=(0, 1, 0))
    return doc, page


def _picture(data: bytes, rect=_BOX, **kw) -> pymupdf.Document:
    """緑の地に画像を 1 枚貼った PDF。"""
    doc, page = _green_page()
    page.insert_image(rect, stream=data, keep_proportion=False, **kw)
    return doc


def _raw(
    content: bytes, *objects: Tuple[str, bytes], states: str = ""
) -> pymupdf.Document:
    """内容の命令を直に書いた PDF。`objects` は画像 (辞書, 中身) で、`/Im0` から順に呼べる。

    画像の辞書の `%(prev)d` は、1 つ前の画像の番号に替わる (マスクを指すのに使う)。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=_SIZE, height=_SIZE)
    names, prev = "", 0
    for i, (head, body) in enumerate(objects):
        xref = doc.get_new_xref()
        doc.update_object(xref, head % {"prev": prev})
        doc.update_stream(xref, body, compress=False)
        names += f"/Im{i} {xref} 0 R"
        prev = xref
    resources = f"<</XObject<<{names}>>/ExtGState<<{states}>>>>"
    doc.xref_set_key(page.xref, "Resources", resources)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, content)
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    return doc


def _wide_picture(rotation: int) -> pymupdf.Document:
    """正方形の画像を横長に伸ばして貼り、ページごと回した PDF。"""
    doc = _picture(png(Image.new("RGB", (100, 100), _RED)), (20, 75, 180, 115))
    doc[0].set_rotation(rotation)
    return doc


_IMAGE = "<</Type/XObject/Subtype/Image/Width %d/Height %d/BitsPerComponent %d%s>>"
_DRAW = b"0 1 0 rg 0 0 200 200 re f q 100 0 0 100 50 50 cm /Im%d Do Q"


def _stencil_masked() -> pymupdf.Document:
    """1 ビットのマスクで左半分を抜いた、赤い画像。"""
    mask = _IMAGE % (8, 8, 1, "/ImageMask true")
    image = _IMAGE % (1, 1, 8, "/ColorSpace/DeviceRGB/Mask %(prev)d 0 R")
    return _raw(_DRAW % 1, (mask, b"\xf0" * 8), (image, bytes(_RED)))


_MASK = _IMAGE % (8, 8, 1, "/ImageMask true%s")
_MASK_RIGHT = b"\xf0" * 8  # 右半分が 0 (`Decode [0 1]` なら塗る所)
_ON_GREEN = b"0 1 0 rg 0 0 200 200 re f "
_MASK_AT = b" q 100 0 0 100 50 50 cm /Im%d Do Q"


def _painted_mask(decode: str) -> pymupdf.Document:
    """緑の地の上に、赤で塗る 1 ビットのマスク (`/ImageMask`) を描いた PDF。"""
    return _raw(_ON_GREEN + b"1 0 0 rg" + _MASK_AT % 0, (_MASK % decode, _MASK_RIGHT))


def _two_masks_one_box() -> pymupdf.Document:
    """同じ場所に、右を赤で塗るマスクと、左を青で塗るマスクを重ねた PDF。

    2 枚の面積の和が紙の半分に届くとスキャンとみなされるので、少し小さく置く。
    """
    at = b" q 80 0 0 80 60 60 cm /Im%d Do Q"
    content = _ON_GREEN + b"1 0 0 rg" + at % 0 + b" 0 0 1 rg" + at % 1
    return _raw(content, (_MASK % "", _MASK_RIGHT), (_MASK % "", b"\x0f" * 8))


def _clipped_picture() -> pymupdf.Document:
    """左半分が赤・右半分が青の画像を、緑の地の上に置き、矩形で一部だけを切り抜いた PDF。"""
    # 2 画素だとブラウザが 100pt へ伸ばすときに色を混ぜるので、20 画素にする
    image = _IMAGE % (20, 1, 8, "/ColorSpace/DeviceRGB")
    clip = b"q 20 20 40 40 re W n q 100 0 0 100 0 0 cm /Im0 Do Q Q"
    return _raw(_ON_GREEN + clip, (image, bytes(_RED) * 10 + bytes(_BLUE) * 10))


def _holed_picture() -> pymupdf.Document:
    """偶奇規則で切り抜いて、真ん中に穴を開けた画像。"""
    image = _IMAGE % (1, 1, 8, "/ColorSpace/DeviceRGB")
    hole = b"50 50 100 100 re 75 75 50 50 re W* n q 100 0 0 100 50 50 cm /Im0 Do Q"
    return _raw(hole, (image, bytes(_RED)))


_TRANSLUCENT = "/G<</ca 0.3/CA 0.5>>"


def _translucent_group() -> pymupdf.Document:
    """不透明な四角を、まとまりごと半透明にして置いた PDF。"""
    form = "<</Type/XObject/Subtype/Form/BBox[0 0 200 200]/Group<</S/Transparency>>>>"
    square = b"1 0 0 rg 50 50 100 100 re f"
    return _raw(b"/G gs /Im0 Do", (form, square), states=_TRANSLUCENT)


def _letter(highlight: bool, **kw) -> pymupdf.Document:
    """太い縦棒の字「I」を 1 つ置いた PDF。`highlight` なら蛍光ペンの注釈を重ねる。"""
    doc = pymupdf.open()
    page = doc.new_page(width=_SIZE, height=_SIZE)
    if "cell" in kw:
        page.draw_rect((30, 30, 170, 170), color=None, fill=kw.pop("cell"))
    page.insert_text((50, 150), "I", fontsize=160, fontname="hebo", **kw)
    if highlight:
        page.add_highlight_annot((40, 60, 110, 140))
    return doc


@dataclass(frozen=True)
class _Look:
    name: str
    build: Callable[[], pymupdf.Document]
    points: Tuple[Tuple[int, int], ...]  # 色を比べる点 (紙の左上からの pt)


_STEM = (72, 100)  # `_letter` の縦棒の真ん中
_CORNER_AND_CENTER = ((60, 60), (100, 100), (20, 20))

LOOKS = [
    _Look(
        "transparent background",
        lambda: _picture(png(_framed("RGBA", (0, 0, 0, 0), (*_RED, 255)))),
        _CORNER_AND_CENTER,
    ),
    _Look(
        "half transparent image",
        lambda: _picture(png(_framed("RGBA", (0, 0, 0, 0), (*_RED, 128)))),
        _CORNER_AND_CENTER,
    ),
    _Look(
        "jpeg with a smaller mask",
        lambda: _picture(
            _encoded(Image.new("RGB", (200, 200), _BLUE), "JPEG"),
            mask=png(_framed("L", 0, 255).resize((50, 50))),
        ),
        _CORNER_AND_CENTER,
    ),
    _Look("one bit mask", _stencil_masked, ((75, 100), (125, 100))),
    # 1 ビットのマスクは、そのときの塗りの色で塗る。前に描いた地の上に出る
    _Look("painted mask", lambda: _painted_mask(""), ((75, 100), (125, 100))),
    _Look(
        "painted mask with decode",
        lambda: _painted_mask("/Decode[1 0]"),
        ((75, 100), (125, 100)),
    ),
    _Look("two masks in one box", _two_masks_one_box, ((75, 100), (125, 100))),
    # 左が赤・右が青の画像を矩形で切り抜く。押し縮めると (45, 160) が青になる
    _Look("clipped picture", _clipped_picture, ((45, 160), (55, 160), (70, 160))),
    _Look(
        "jpeg 2000",
        lambda: _picture(_encoded(Image.new("RGB", (100, 100), _GREEN), "JPEG2000")),
        _CORNER_AND_CENTER,
    ),
    _Look(
        "even-odd hole",
        lambda: _raw(b"0 0 1 rg 50 50 100 100 re 75 75 50 50 re f*"),
        ((60, 60), (100, 100)),
    ),
    _Look("even-odd clip", _holed_picture, ((60, 60), (100, 100))),
    _Look(
        "translucent fill and stroke",
        lambda: _raw(
            b"/G gs 1 0 0 rg 0 0 1 RG 20 w 50 50 100 100 re f 20 180 m 180 180 l S",
            states=_TRANSLUCENT,
        ),
        ((100, 100), (100, 20)),
    ),
    _Look("translucent group", _translucent_group, ((100, 100),)),
    _Look("translucent text", lambda: _letter(False, fill_opacity=0.2), (_STEM,)),
    _Look(
        "dashed line",
        lambda: _raw(b"4 w [20 20] 10 d 20 100 m 180 100 l S"),
        ((25, 100), (40, 100), (60, 100)),
    ),
    _Look(
        "dotted line",
        lambda: _raw(b"10 w 1 J [0 20] 0 d 20 100 m 180 100 l S"),
        ((40, 100), (50, 100)),
    ),
    # 蛍光ペンの帯は「乗算」で塗られるので、文字の下へ移して同じ見た目にする。帯の下の字が
    # ページの最初の要素であることが要る (重なり順の境目になる)
    _Look("highlighted text", lambda: _letter(True), (_STEM, (100, 100))),
    # 帯の地の色はセルの色と混ざらないので、字の上だけを比べる
    _Look("highlight on a cell", lambda: _letter(True, cell=(0.6, 0.8, 1)), (_STEM,)),
    _Look("stretched image", lambda: _wide_picture(0), ((30, 95), (170, 95), (95, 30))),
    _Look("turned page", lambda: _wide_picture(90), ((105, 30), (105, 170), (30, 105))),
]

_looks = pytest.mark.parametrize("look", LOOKS, ids=lambda look: look.name)


@pytest.fixture
def loaded(tmp_path):
    """見本を PDF に保存して読み込む関数。(ページ, 比べる点の元の色) を返す。"""

    def load(look: _Look):
        path = tmp_path / "look.pdf"
        with look.build() as doc:
            doc.save(str(path))
        page = load_document(str(path)).pages[0]
        assert (
            not page.is_scanned
        )  # スキャンとみなすと、ページごと画像になり何も確かめない
        return page, _colors(path, look.points)

    return load


def _colors(path, points) -> list:
    with pymupdf.open(str(path)) as doc:
        pixmap = doc[0].get_pixmap()
        return [pixmap.pixel(x, y) for x, y in points]


def _assert_same(points, actual, expected) -> None:
    for point, a, b in zip(points, actual, expected, strict=True):
        diff = max(abs(p - q) for p, q in zip(a, b, strict=True))
        assert diff <= _TOL, f"{point}: 元は {b}、書き出しは {a}"


@_looks
def test_exported_pdf_looks_like_the_original(look, loaded, tmp_path):
    page, expected = loaded(look)
    writer = PdfWriter(pdf_fonts.font_bytes)
    writer.add_pages([page_to_pdf_spec(page)])
    out = tmp_path / "out.pdf"
    writer.finish(out)
    writer.close()
    _assert_same(look.points, _colors(out, look.points), expected)


@pytest.mark.browser
@_looks
def test_exported_svg_looks_like_the_original(look, loaded, edge_page):
    page, expected = loaded(look)
    edge_page.set_viewport_size({"width": _SIZE, "height": _SIZE})
    src = base64.b64encode(page_to_svg(page).encode()).decode()
    edge_page.set_content(
        '<body style="margin:0;background:#fff">'
        f'<img style="display:block" src="data:image/svg+xml;base64,{src}">'
    )
    edge_page.wait_for_function("document.images[0].complete")
    shot = Image.open(io.BytesIO(edge_page.screenshot())).convert("RGB")
    _assert_same(look.points, [shot.getpixel(p) for p in look.points], expected)
