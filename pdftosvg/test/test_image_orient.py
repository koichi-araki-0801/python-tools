"""回転して置かれた画像 (`ImageElement.orient`) の抽出・書き出し・覆い隠しの採色を確かめる。

`/Rotate` 付きページや 90° 単位で回した画像では、画像の画素の向きと表示上の向きが食い違う。
`orient` がその向きを持ち、SVG では `<image>` に `transform` を付けて回し、覆い隠しの色は
表示上の箱を画像の画素空間へ戻してから採ることを、合成 PDF (`rotation_pdfs.py`) で見る。
"""

from __future__ import annotations

import io
import re

import pymupdf
import pytest
from engine import pdf_engine
from engine.pdf_engine import ElementBudget, RasterBudget
from export import cover, svg_exporter
from model.elements import DictMatch, ImageElement, Rect, TextElement, image_local_rect
from PIL import Image

from .rotation_pdfs import build_rotated_clipped_image_pdf, build_rotated_ocr_pdf


def _png(size=(2, 2), color=(0, 0, 0)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


_PNG = _png()


def _extract(path):
    doc = pymupdf.open(str(path))
    try:
        return pdf_engine._extract_page(doc[0], 0, RasterBudget(), ElementBudget())
    finally:
        doc.close()


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_rotated_scan_image_orient(tmp_path, rotate):
    pg = _extract(build_rotated_ocr_pdf(tmp_path / "o.pdf", rotate))
    img = next(e for e in pg.elements if isinstance(e, ImageElement))
    assert img.orient != (1, 0, 0, 1)
    assert (img.rect.w, img.rect.h) == pytest.approx((300, 200), abs=0.5)
    svg = svg_exporter._element_to_svg(img)
    assert "transform=" in svg


def test_upright_image_svg_unchanged(ocr_layer_pdf):
    img = next(
        e for e in _extract(ocr_layer_pdf).elements if isinstance(e, ImageElement)
    )
    assert img.orient == (1, 0, 0, 1)
    assert "transform=" not in svg_exporter._element_to_svg(img)


def test_clip_wraps_rotated_image():
    img = ImageElement(
        bbox=Rect(0, 0, 300, 200),
        rect=Rect(0, 0, 300, 200),
        img_bytes=_PNG,
        ext="png",
        clip_d="M0,0H100V100H0Z",
        orient=(0, 1, -1, 0),
    )
    svg = svg_exporter._element_to_svg(img)
    assert svg.startswith("<g clip-path=") and "<image " in svg and "transform=" in svg


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_cover_color_on_rotated_scan(tmp_path, rotate):
    # 帯 (200,220,240) の上の不可視文字を置換したとき、覆い隠しの背景色が帯の色になる
    pg = _extract(build_rotated_ocr_pdf(tmp_path / "c.pdf", rotate))
    header = next(
        e for e in pg.elements if isinstance(e, TextElement) and e.text == "Header Text"
    )
    header.text = "置換"
    header.dict_match = DictMatch(source="Header Text", target="置換")
    svg = svg_exporter.page_to_svg(pg, annotate=False)
    assert "#c8dcf0" in svg.lower()


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_rotated_ocr_pdf_looks_upright(tmp_path, rotate):
    # 合成 PDF そのものの確認: 表示上 300x200 で、上端の帯が帯色・下が白に描かれる。
    doc = pymupdf.open(str(build_rotated_ocr_pdf(tmp_path / "u.pdf", rotate)))
    try:
        page = doc[0]
        assert (page.rect.width, page.rect.height) == pytest.approx((300, 200))
        pix = page.get_pixmap()
        assert pix.pixel(150, 10) == (200, 220, 240)
        assert pix.pixel(150, 190) == (255, 255, 255)
    finally:
        doc.close()


def test_image_local_rect_swaps_when_orient_turns():
    img = ImageElement(
        bbox=Rect(0, 0, 300, 200), rect=Rect(0, 0, 300, 200), orient=(0, 1, -1, 0)
    )
    assert image_local_rect(img) == Rect(50, -50, 200, 300)
    img.orient = (-1, 0, 0, -1)
    assert image_local_rect(img) == Rect(0, 0, 300, 200)


def test_sample_colors_follows_orient():
    # 上半分が赤・下半分が青の 20x20 画像を、時計回りに 90° 回して (0,0)-(20,20) へ貼る。
    # 画素の上 (v 小) は表示上の右 (x 大) へ来るので、表示上の右半分は赤になる。
    im = Image.new("RGB", (20, 20), (0, 0, 255))
    im.paste((255, 0, 0), (0, 0, 20, 10))
    orient = (0, 1, -1, 0)  # u (右) -> +y (下)、v (下) -> -x (左)
    right = cover.sample_colors(im, Rect(0, 0, 20, 20), Rect(12, 2, 6, 16), orient)
    left = cover.sample_colors(im, Rect(0, 0, 20, 20), Rect(2, 2, 6, 16), orient)
    assert right.background == "#ff0000"
    assert left.background == "#0000ff"


def test_clipped_image_on_rotated_page(tmp_path):
    pg = _extract(build_rotated_clipped_image_pdf(tmp_path / "k.pdf"))
    img = next(e for e in pg.elements if isinstance(e, ImageElement))
    assert (img.rect.x, img.rect.y, img.rect.x1, img.rect.y1) == pytest.approx(
        (50, 50, 250, 150), abs=0.5
    )
    # 閉じる点 (始点の繰り返し) を落として頂点だけを比べる。
    pts = {
        tuple(map(float, p)) for p in re.findall(r"(-?[\d.]+),(-?[\d.]+)", img.clip_d)
    }
    assert sorted(pts) == pytest.approx(
        sorted([(250, 50), (250, 150), (50, 150)]), abs=0.5
    )
    assert img.orient != (1, 0, 0, 1)
    svg = svg_exporter._element_to_svg(img)
    assert re.match(
        r"<g clip-path=\"url\(#[^\"]+\)\"><image [^>]*transform=\"matrix\(", svg
    )
    assert svg.endswith("</g>")
    inner = svg[svg.index("<image ") :]
    assert "clip-path" not in inner


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_svg_transform_puts_band_on_top(tmp_path, rotate):
    # 書き出した <image> の x/y/width/height と transform で画素を表示上へ写すと、帯色の画素は
    # 表示上の上端 40pt に、白の画素はその下に来る (SVG の回す向きが画素の向きと合っている)。
    pg = _extract(build_rotated_ocr_pdf(tmp_path / "t.pdf", rotate))
    img = next(e for e in pg.elements if isinstance(e, ImageElement))
    svg = svg_exporter._element_to_svg(img)
    x, y, w, h = (
        float(re.search(rf' {k}="([-\d.]+)"', svg).group(1))
        for k in ("x", "y", "width", "height")
    )
    a, b, c, d, e, f = map(float, re.search(r"matrix\(([^)]*)\)", svg).group(1).split())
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
