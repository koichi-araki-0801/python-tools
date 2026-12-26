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


@dataclass(frozen=True)
class _Look:
    name: str
    build: Callable[[], pymupdf.Document]
    points: Tuple[Tuple[int, int], ...]  # 色を比べる点 (紙の左上からの pt)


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
    _Look(
        "jpeg 2000",
        lambda: _picture(_encoded(Image.new("RGB", (100, 100), _GREEN), "JPEG2000")),
        _CORNER_AND_CENTER,
    ),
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
@pytest.mark.e2e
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
