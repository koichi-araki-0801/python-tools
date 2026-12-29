"""`engine.pdf_engine.PdfWriter` (描画命令から PDF を書く) のテスト。

合成 PDF を読み込み、辞書で置き換え、描画命令にして書き出したものを PyMuPDF で読み直して
確かめる (PDF は作成日時などを含むので、バイト列ではなく中身を比べる)。システムのフォントの
場所は空のフォルダに差し替え、書体が同梱の和文フォント (BIZ UDPGothic) だけで決まるようにする。
"""

import dataclasses
import io
import re

import pymupdf
import pytest
from dictionary.store import DictionaryStore
from engine import pdf_engine, sys_fonts
from engine.pdf_engine import PdfWriter, _remap_cmap, load_document
from export import pdf_fonts
from export.pdf_layout import page_to_pdf_spec
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from model.elements import Rect, TextElement
from model.pdf_ops import FontFace, ImageOp, LineOp, PathOp, PdfPageSpec, RectOp, TextOp
from PIL import Image

from .builders import apply_dict, png

_SIZES = [(400.0, 300.0), (300.0, 200.0), (250.0, 350.0)]
_SOURCE = "Net asset ratio (%)"
_TARGET = "純資産比率（％）"
_IMAGE_RECT = (50, 50, 150, 150)
# 画像を切り抜く三角形 (ページ座標)。右上の半分だけが残る。
_TRIANGLE = ((50, 50), (150, 50), (150, 150))
_TOL = 1.0  # 位置の許容差 (pt)
_MAX_TEXT_PAGE_BYTES = 300_000
_RED, _BLUE = (255, 0, 0), (0, 0, 255)
_RED_F, _BLUE_F = (1.0, 0.0, 0.0, 1.0), (0.0, 0.0, 1.0, 1.0)
_BLACK = (0.0, 0.0, 0.0, 1.0)
_RED_PNG = png(Image.new("RGB", (1, 1), _RED))


@pytest.fixture(autouse=True)
def _fonts(monkeypatch, tmp_path):
    empty = tmp_path / "no_fonts"
    empty.mkdir()
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [empty])
    sys_fonts._reset()
    pdf_fonts._reset()
    yield
    sys_fonts._reset()
    pdf_fonts._reset()


def _source_pdf(path):
    """3 ページの合成 PDF。1 ページ目に切り抜いた画像・2 行の見出し・太字・縦の文字を置く。"""
    doc = pymupdf.open()
    w, h = _SIZES[0]
    page = doc.new_page(width=w, height=h)
    page.insert_image(pymupdf.Rect(*_IMAGE_RECT), stream=_RED_PNG)
    page.clean_contents()
    xref = page.get_contents()[0]
    # 内容ストリームの座標は PDF の空間 (y 上向き) なので y を h から引く。
    tri = " ".join(
        f"{x} {h - y} {op}" for (x, y), op in zip(_TRIANGLE, ("m", "l", "l"))
    )
    src = doc.xref_stream(xref)
    doc.update_stream(xref, f"q {tri} h W n\n".encode() + src + b"\nQ\n")
    page.insert_text((220, 60), "Net asset", fontsize=9)
    page.insert_text((220, 69), "ratio (%)", fontsize=9)
    page.insert_text((220, 150), "Bold Title", fontsize=14, fontname="hebo")
    page.insert_text((350, 250), "Vertical", fontsize=12, rotate=90)
    for (pw, ph), label in zip(_SIZES[1:], ("Second page", "Third page")):
        doc.new_page(width=pw, height=ph).insert_text((20, 50), label, fontsize=12)
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture
def written(tmp_path):
    """合成 PDF を辞書で置き換えて 2 回に分けて書き出し、(元の文書, 読み直した PDF) を返す。"""
    doc = load_document(str(_source_pdf(tmp_path / "src.pdf")))
    store = DictionaryStore()
    store.add(_SOURCE, _TARGET, joined=True)
    assert apply_dict(doc.pages[0], store) == 1
    specs = [page_to_pdf_spec(pg) for pg in doc.pages]
    writer = PdfWriter(pdf_fonts.font_bytes)
    try:
        writer.add_pages(specs[:2])
        writer.add_pages(specs[2:])
        out = tmp_path / "out.pdf"
        assert writer.finish(out) == 3
    finally:
        writer.close()
    pdf = pymupdf.open(str(out))
    yield doc, pdf
    pdf.close()


def _lines(page):
    return [
        line
        for block in page.get_text("dict")["blocks"]
        for line in block.get("lines", [])
    ]


def _line_text(line):
    return "".join(s["text"] for s in line["spans"])


def _find_line(page, text):
    hits = [ln for ln in _lines(page) if _line_text(ln).strip() == text]
    assert hits, f"{text!r} が見つかりません: {[_line_text(ln) for ln in _lines(page)]}"
    return hits[0]


def test_page_count_order_and_size(written):
    _doc, pdf = written
    assert pdf.page_count == 3
    for page, (w, h) in zip(pdf, _SIZES):
        assert (page.rect.width, page.rect.height) == pytest.approx((w, h))
    assert "Second page" in pdf[1].get_text()
    assert "Third page" in pdf[2].get_text()


def test_replaced_word_inside_original_box(written):
    doc, pdf = written
    (el,) = [
        e
        for e in doc.pages[0].live_elements()
        if isinstance(e, TextElement) and e.text == _TARGET
    ]
    box = el.bbox
    text = pdf[0].get_text()
    # 折り位置は置換の折り方に任せ、文字が欠けずに読めることだけを見る。
    assert _TARGET in text.replace("\n", "")
    spans = [
        s
        for ln in _lines(pdf[0])
        for s in ln["spans"]
        if s["text"].strip() and s["text"].strip() in _TARGET
    ]
    assert "".join(s["text"].strip() for s in spans) == _TARGET
    for s in spans:
        x0, y0, x1, y1 = s["bbox"]
        assert box.x - _TOL <= x0 and x1 <= box.x1 + _TOL
        assert box.y - _TOL <= y0 and y1 <= box.y1 + _TOL


def _embedded_fonts(pdf):
    return {
        (xref, name)
        for page in pdf
        for xref, _ext, _type, name, *_ in page.get_fonts(full=True)
    }


def test_fonts_subset_once(written):
    _doc, pdf = written
    fonts = _embedded_fonts(pdf)
    names = {name for _xref, name in fonts}
    assert all("+" in name for name in names)
    # 2 回に分けて足しても、同じ書体は 1 つの xref に畳まれる (Regular と Bold の 2 組)。
    assert len({xref for xref, _ in fonts}) == len(names) == 2


def test_bold_line_uses_bold_face(written):
    _doc, pdf = written
    line = _find_line(pdf[0], "Bold Title")
    font_name = line["spans"][0]["font"]
    weights = {}
    for xref, name in _embedded_fonts(pdf):
        data = pdf.extract_font(xref)[3]
        weights[name.split("+", 1)[-1]] = TTFont(io.BytesIO(data))["OS/2"].usWeightClass
    assert weights[font_name] >= 700
    plain = _find_line(pdf[0], "Vertical")["spans"][0]["font"]
    assert weights[plain] < 700


def test_rotated_text_keeps_direction(written):
    _doc, pdf = written
    line = _find_line(pdf[0], "Vertical")
    assert line["dir"] == pytest.approx((0.0, -1.0), abs=1e-3)
    x0, y0, x1, y1 = line["bbox"]
    # 起点 (350, 250) から上へ伸びる
    assert y1 == pytest.approx(250, abs=_TOL + 3)
    assert x0 < 350 < x1


def test_image_clip(written):
    _doc, pdf = written
    pix = pdf[0].get_pixmap()
    assert pix.pixel(140, 60) == _RED  # 三角形の内側
    assert pix.pixel(60, 140) == (255, 255, 255)  # 画像の矩形の中だが三角形の外


def _face(text="abcdefgh"):
    ((_, face),) = pdf_fonts.pick_runs("BIZ UDPGothic", 400, False, text)
    return face


def _write(tmp_path, ops, size=(300.0, 300.0), origin=(0.0, 0.0), **kw):
    out = tmp_path / "ops.pdf"
    writer = PdfWriter(pdf_fonts.font_bytes, **kw)
    try:
        writer.add_pages([PdfPageSpec(size[0], size[1], origin, ops)])
        writer.finish(out)
    finally:
        writer.close()
    return pymupdf.open(str(out))


def _text_op(text, x, y, scale, rotation=0, pivot=None, color=_BLACK):
    face = _face(text)
    return TextOp(
        [(text, face)],
        x,
        y,
        20.0,
        color,
        scale,
        rotation,
        pivot if pivot is not None else (x, y),
    )


@pytest.mark.parametrize("turn,top,bottom", [(90, _RED, _BLUE), (270, _BLUE, _RED)])
def test_image_rotate_is_clockwise(tmp_path, turn, top, bottom):
    # 左が赤・右が青の横長の画像を時計回りに回して縦長の矩形へ貼る。
    image = Image.new("RGB", (2, 1), _RED)
    image.putpixel((1, 0), _BLUE)
    op = ImageOp(Rect(20, 20, 20, 40), png(image), turn, None)
    pdf = _write(tmp_path, [op], size=(100.0, 100.0))
    pix = pdf[0].get_pixmap()
    assert pix.pixel(30, 25) == top
    assert pix.pixel(30, 55) == bottom
    pdf.close()


def test_text_only_page_is_small(written, tmp_path):
    doc, _pdf = written
    out = tmp_path / "one.pdf"
    writer = PdfWriter(pdf_fonts.font_bytes)
    try:
        writer.add_pages([page_to_pdf_spec(doc.pages[1])])
        writer.finish(out)
    finally:
        writer.close()
    assert out.stat().st_size < _MAX_TEXT_PAGE_BYTES


def test_shapes_fill_stroke_and_origin(tmp_path):
    # 2 つの閉じた正方形 (塗り)、枠だけの矩形、線。origin を (100, 100) ずらして置く。
    square = [
        ("M", (110, 110)),
        ("L", (130, 110)),
        ("L", (130, 130)),
        ("L", (110, 130)),
    ]
    other = [(c, (x + 40, y)) for c, (x, y) in square]
    path = PathOp(square + [("Z", ())] + other + [("Z", ())], _RED_F, None, 1.0)
    frame = RectOp(Rect(110, 150, 60, 30), None, _BLUE_F, 2.0)
    line = LineOp(110, 190, 170, 190, 2.0, (0.0, 0.0, 0.0, 0.5))
    hidden = RectOp(Rect(180, 110, 10, 10), None, _BLUE_F, 0.0)
    pdf = _write(
        tmp_path,
        [path, frame, line, hidden],
        size=(100.0, 100.0),
        origin=(100.0, 100.0),
    )
    pix = pdf[0].get_pixmap()
    assert pix.pixel(20, 20) == _RED and pix.pixel(60, 20) == _RED
    assert pix.pixel(40, 20) == (255, 255, 255)  # 2 つの正方形の間は塗らない
    assert pix.pixel(10, 65) == _BLUE  # 枠の左辺
    assert pix.pixel(40, 65) == (255, 255, 255)  # 枠の中は塗らない
    assert 100 < pix.pixel(40, 90)[0] < 200  # 半透明の黒い線
    assert pix.pixel(85, 15) == (255, 255, 255)  # 幅 0 の線は描かない
    pdf.close()


def _dark_pixels(pix, rect):
    x0, y0, x1, y1 = (int(v) for v in rect)
    return sum(
        1
        for x in range(x0, x1)
        for y in range(y0, y1)
        if pix.pixel(x, y)[0] < 128  # 赤・白は R が高く、黒い字だけが低い
    )


def test_later_ops_cover_earlier_ones(tmp_path):
    # 文字の後の塗り矩形は文字を隠し、矩形の後の文字は見える。画像と図形も同じ。
    hidden = _text_op("abcdefgh", 10, 30, 1.0)
    cover = RectOp(Rect(5, 5, 120, 35), _RED_F, None, 0.0)
    under = RectOp(Rect(5, 45, 120, 35), _RED_F, None, 0.0)
    shown = _text_op("abcdefgh", 10, 70, 1.0)
    image_then_rect = [
        ImageOp(Rect(10, 100, 40, 40), _RED_PNG, 0, None),
        RectOp(Rect(10, 100, 20, 40), _BLUE_F, None, 0.0),
    ]
    rect_then_image = [
        RectOp(Rect(60, 100, 40, 40), _BLUE_F, None, 0.0),
        ImageOp(Rect(60, 100, 20, 40), _RED_PNG, 0, None),
    ]
    ops = [hidden, cover, under, shown, *image_then_rect, *rect_then_image]
    pdf = _write(tmp_path, ops, size=(200.0, 200.0))
    pix = pdf[0].get_pixmap()
    assert _dark_pixels(pix, (5, 5, 125, 40)) == 0
    assert _dark_pixels(pix, (5, 45, 125, 80)) > 0
    assert pix.pixel(20, 120) == _BLUE and pix.pixel(40, 120) == _RED
    assert pix.pixel(70, 120) == _RED and pix.pixel(90, 120) == _BLUE
    pdf.close()


# 上が丸いドーム形 (ページ座標)。(50, 40) は内側、(12, 12) は外側。
_DOME = [("M", (10, 50)), ("C", (10, 10, 90, 10, 90, 50)), ("Z", ())]


def test_bezier_path_and_clip(tmp_path):
    fill = PathOp(_DOME, _BLUE_F, None, 1.0)
    shifted = [
        (c, tuple(v + (100 if k % 2 == 0 else 0) for k, v in enumerate(p)))
        for c, p in _DOME
    ]
    image = ImageOp(Rect(110, 10, 80, 40), _RED_PNG, 0, shifted)
    pdf = _write(tmp_path, [fill, image], size=(200.0, 100.0))
    pix = pdf[0].get_pixmap()
    assert pix.pixel(50, 40) == _BLUE and pix.pixel(12, 12) == (255, 255, 255)
    assert pix.pixel(150, 40) == _RED and pix.pixel(112, 12) == (255, 255, 255)
    pdf.close()


# 時計回りの回転 (y 下向き) の単位ベクトル。
_DIRS = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}


def test_mixed_scale_and_rotation_lines(tmp_path):
    # 縮め率・回転・支点の違う行を続けて並べる。同じ縮め率と回転の行が隣り合う組も含む。
    texts = ["abcdefgh", "bcdefgha", "cdefghab", "defghabc", "efghabcd", "fghabcde"]
    ops = [
        _text_op(texts[0], 20, 30, 0.5),
        _text_op(texts[1], 80, 50, 0.5),
        _text_op(texts[2], 60, 150, 0.8, rotation=90, pivot=(100, 150)),
        _text_op(texts[3], 150, 120, 0.8, rotation=90, pivot=(180, 140)),
        _text_op(texts[4], 200, 250, 0.6, rotation=270, pivot=(230, 230)),
        _text_op(texts[5], 30, 280, 1.0),
    ]
    pdf = _write(tmp_path, ops, size=(300.0, 300.0), origin=(10.0, 5.0))
    for op in ops:
        text = op.runs[0][0]
        width = pdf_fonts.advance(op.runs[0][1], text) * op.size * op.scale_x
        dx, dy = _DIRS[op.rotation]
        px, py = op.pivot
        # 起点 (x, y) を支点の周りに回し、ページの原点を引いた位置から、向き (dx, dy) へ幅だけ伸びる。
        ox, oy = op.x - px, op.y - py
        sx, sy = px + ox * dx - oy * dy - 10, py + ox * dy + oy * dx - 5
        line = _find_line(pdf[0], text)
        assert line["dir"] == pytest.approx((dx, dy), abs=1e-3)
        x0, y0, x1, y1 = line["bbox"]
        if dy == 0:
            assert x0 == pytest.approx(sx, abs=_TOL)
            assert x1 == pytest.approx(sx + width, abs=_TOL)
        else:
            lo, hi = sorted((sy, sy + dy * width))
            assert (y0, y1) == pytest.approx((lo, hi), abs=_TOL)
    pdf.close()


_ALTERNATING_OPS = 200
_SAME_KEY_LINES = 50


def _no_wrap(_page):
    raise AssertionError("wrap_contents が呼ばれた")


def test_alternating_page_never_rescans_contents(tmp_path, monkeypatch):
    # 末尾へ足す (overlay=True) と、足すたびに wrap_contents がページの内容全体を走査し、
    # 密なページで時間が命令数の二乗で伸びる。先頭へ差し込む書き方ではこれが呼ばれない。
    monkeypatch.setattr(pymupdf.Page, "wrap_contents", _no_wrap)
    face = _face("0123456789,")
    ops = []
    for i in range(_ALTERNATING_OPS // 4):
        x, y = 10 + (i % 10) * 50, 10 + (i // 10) * 5
        ops.append(TextOp([("12,345", face)], x, y, 4.0, _BLACK, 1.0, 0, (x, y)))
        ops.append(LineOp(0, i * 0.5, 500, i * 0.5, 0.5, _BLACK))
        ops.append(ImageOp(Rect(x, y, 4, 4), _RED_PNG, 0, None))
        ops.append(RectOp(Rect(x, y, 2, 2), _BLUE_F, None, 0.0))
    _write(tmp_path, ops, size=(600.0, 800.0)).close()


def test_same_scale_lines_share_one_write(tmp_path, monkeypatch):
    # 縮め率・回転・色の同じ続く行は TextWriter 1 個・write_text 1 回にまとめる
    # (1 回ごとにページの /Font 辞書を全走査するため、行ごとに書くと二乗で伸びる)。
    calls = []
    original = pymupdf.TextWriter.write_text

    def counting(self, *args, **kwargs):
        calls.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pymupdf.TextWriter, "write_text", counting)
    ops = [
        _text_op("abcdefgh", 10 + (i % 5) * 50, 20 + (i // 5) * 25, 0.7)
        for i in range(_SAME_KEY_LINES)
    ]
    _write(tmp_path, ops, size=(300.0, 300.0)).close()
    assert len(calls) == 1


_SPACED = "Page 1 a b"
_NBSP = 0xA0


def _spaced_font(path, *, shared_nbsp):
    """`_SPACED` の字と NBSP を持つ合成フォント。`shared_nbsp` なら NBSP は空白と同じ字形。"""
    chars = sorted(set(_SPACED))
    names = [".notdef"] + [f"g{ord(c):04X}" for c in chars] + ["nbsp"]
    cmap = {ord(c): f"g{ord(c):04X}" for c in chars}
    cmap[_NBSP] = "g0020" if shared_nbsp else "nbsp"
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap(cmap)
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 100))
    pen.lineTo((100, 100))
    pen.closePath()
    glyph = pen.glyph()
    fb.setupGlyf({n: glyph for n in names})
    fb.setupHorizontalMetrics({n: (500, 0) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Spaced", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.font.save(str(path))
    return FontFace(str(path), 0, 400, False, False, 0.8, -0.2)


def _written_text(tmp_path, text, face):
    op = TextOp([(text, face)], 20, 50, 12.0, _BLACK, 1.0, 0, (20, 50))
    pdf = _write(tmp_path, [op], size=(200.0, 100.0))
    got = pdf[0].get_text().strip()
    pdf.close()
    return got


def test_space_shared_with_nbsp_reads_as_space(tmp_path):
    # 空白と NBSP が同じ字形を指す書体でも、読み直した空白は U+0020 になる。
    face = _spaced_font(tmp_path / "shared.ttf", shared_nbsp=True)
    assert _written_text(tmp_path, _SPACED, face) == _SPACED


def test_distinct_nbsp_glyph_is_kept(tmp_path):
    # NBSP が別の字形の書体では、空白は空白、NBSP は NBSP のまま読める。
    face = _spaced_font(tmp_path / "distinct.ttf", shared_nbsp=False)
    text = "Page\xa01 a b"
    assert _written_text(tmp_path, text, face) == text


_CMAP = (
    "1 beginbfchar\n<0005> <0041>\nendbfchar\n"
    "1 beginbfrange\n<0002> <0004> <009f>\nendbfrange\n"
)


def test_remap_inside_range_opens_array():
    fixed = _remap_cmap(_CMAP, {3: "0020", 5: "002d"})
    assert "<0002> <0004> [<009f> <0020> <00a1>]" in fixed
    assert "1 beginbfrange" in fixed and "<0005> <002d>" in fixed


def test_cmap_already_written_is_unchanged():
    assert _remap_cmap(_CMAP, {3: "00a0", 5: "0041", 9: "0042"}) == _CMAP


_MONO_TEXT = "現金a現"


def _char_xs(page):
    return [
        c["origin"][0]
        for block in page.get_text("rawdict")["blocks"]
        for line in block.get("lines", [])
        for span in line["spans"]
        for c in span["chars"]
    ]


def test_mono_flagged_font_keeps_advances(tmp_path):
    # 等幅フラグ (post.isFixedPitch) の立った書体でも、字送りは書体の送り幅どおりになる。
    base = _face(_MONO_TEXT)
    font = TTFont(base.path)
    font["post"].isFixedPitch = 1
    path = tmp_path / "mono.ttf"
    font.save(str(path))
    face = dataclasses.replace(base, path=str(path))
    size = 20.0
    op = TextOp([(_MONO_TEXT, face)], 20, 50, size, _BLACK, 1.0, 0, (20, 50))
    pdf = _write(tmp_path, [op], size=(200.0, 100.0))
    xs = _char_xs(pdf[0])
    pdf.close()
    assert len(xs) == len(_MONO_TEXT)
    for ch, x0, x1 in zip(_MONO_TEXT, xs, xs[1:]):
        assert x1 - x0 == pytest.approx(pdf_fonts.advance(face, ch) * size, abs=0.1)


_SHARED_GLYPHS = "現金 -1,234"


def test_written_chars_read_back_as_written(tmp_path):
    # 同梱の明朝で字形を共有する文字 (金と互換漢字、- と U+2011、空白と NBSP) でも、
    # 読み直すと書いた文字になる。
    ((_, face),) = pdf_fonts.pick_runs("Noto Serif JP", 400, False, _SHARED_GLYPHS)
    assert face.path.endswith("NotoSerifJP-VF.ttf")
    assert _written_text(tmp_path, _SHARED_GLYPHS, face) == _SHARED_GLYPHS


# --- ink="k": グレーを墨 (K) だけの CMYK で書く ---------------------------------------------

_NUM = rb"(-?(?:\d+\.?\d*|\.\d+))"
_CMYK_OP = re.compile(rb"(?<![\w.])" + rb" ".join([_NUM] * 4) + rb" ([kK])\b")
_RGB_OP = re.compile(rb"(?<![\w/])(rg|RG)\b")
_FILL_ALPHA = re.compile(r"/ca\s+(-?(?:\d+\.?\d*|\.\d+))")
_K100 = (0x23 / 255, 0x1F / 255, 0x20 / 255, 1.0)  # #231f20 (K100 を RGB にした色)
_K50 = (0x93 / 255, 0x95 / 255, 0x98 / 255, 1.0)  # #939598 (K50 を RGB にした色)
_GRAY_LEVEL = 100
_HALF_ALPHA = 128
_COLOR_TOL = 3
_WHITE = (255, 255, 255)


def _cmyk_ops(pdf):
    """内容ストリームの k / K 命令を (C, M, Y, K, 命令) の列で返す。"""
    found = _CMYK_OP.findall(pdf[0].read_contents())
    return [(*(float(v) for v in m[:4]), m[4].decode()) for m in found]


def test_k_ink_writes_k_only(tmp_path):
    ops = [
        LineOp(10, 10, 100, 10, 2.0, _K100),
        _text_op("abcdefgh", 10, 60, 1.0, color=_K100),
        RectOp(Rect(10, 100, 50, 50), _K50, None, 0.0),
    ]
    pdf = _write(tmp_path, ops, ink="k")
    cmyk = _cmyk_ops(pdf)
    assert cmyk and all(c == m == y == 0 for c, m, y, _k, _op in cmyk)
    assert {k for *_cmy, k, _op in cmyk} == {1.0, 0.5}
    assert {op for *_v, op in cmyk} == {"k", "K"}
    assert not _RGB_OP.search(pdf[0].read_contents())
    pdf.close()


def test_k_ink_keeps_opacity(tmp_path):
    fill = (_K50[0], _K50[1], _K50[2], 0.5)
    pdf = _write(tmp_path, [RectOp(Rect(10, 10, 50, 50), fill, None, 0.0)], ink="k")
    assert (0.0, 0.0, 0.0, 0.5, "k") in _cmyk_ops(pdf)
    alphas = {
        float(v)
        for x in range(1, pdf.xref_length())
        for v in _FILL_ALPHA.findall(pdf.xref_object(x))
    }
    assert 0.5 in alphas
    pdf.close()


def _only_image(pdf):
    ((xref, *_rest),) = pdf[0].get_images()
    return xref


@pytest.mark.parametrize("pack_over,packing", [(4, "raw"), (3, "tiff_lzw")])
def test_k_ink_image_k_only(tmp_path, monkeypatch, pack_over, packing):
    monkeypatch.setattr(pdf_engine, "_K_PACK_OVER_PIXELS", pack_over)
    image = Image.new("L", (2, 2), _GRAY_LEVEL)
    image.putpixel((1, 1), 0)
    tiff, _mask = pdf_engine._k_image_streams(png(image))
    with Image.open(io.BytesIO(tiff)) as im:
        assert im.info["compression"] == packing
    op = ImageOp(Rect(20, 20, 40, 40), png(image), 0, None)
    pdf = _write(tmp_path, [op], size=(100.0, 100.0), ink="k")
    xref = _only_image(pdf)
    assert pdf.xref_get_key(xref, "ColorSpace") == ("name", "/DeviceCMYK")
    pix = pymupdf.Pixmap(pdf, xref)
    assert pix.n == 4
    data = bytes(pix.samples)
    assert all(data[i : i + 3] == b"\0\0\0" for i in range(0, len(data), 4))
    pdf.close()


def test_k_ink_image_half_alpha(tmp_path):
    # 左は灰 100 を半分の不透明度で、右は透明。白の上に重ねた色になる。
    image = Image.new("LA", (2, 1), (0, 0))
    image.putpixel((0, 0), (_GRAY_LEVEL, _HALF_ALPHA))
    op = ImageOp(Rect(20, 20, 40, 20), png(image), 0, None)
    pdf = _write(tmp_path, [op], size=(100.0, 100.0), ink="k")
    pix = pdf[0].get_pixmap()
    a = _HALF_ALPHA / 255
    want = 255 * (1 - a) + _GRAY_LEVEL * a
    assert all(abs(v - want) <= _COLOR_TOL for v in pix.pixel(30, 30))
    assert pix.pixel(50, 30) == _WHITE
    pdf.close()


def test_k_ink_broken_image_falls_back(tmp_path):
    # Pillow が開けない画像 (PAM。PyMuPDF は読める) は、その 1 枚だけ元の色のまま貼る。
    pm = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 2, 2), False)
    pm.set_rect(pm.irect, _RED)
    op = ImageOp(Rect(20, 20, 40, 40), pm.tobytes("pam"), 0, None)
    pdf = _write(tmp_path, [op], size=(100.0, 100.0), ink="k")
    assert pdf[0].get_pixmap().pixel(40, 40) == _RED
    pdf.close()


def test_k_ink_huge_image_falls_back(tmp_path, monkeypatch):
    # 画素数が上限を超える画像はデコードせず、元の画像のまま貼る。
    monkeypatch.setattr(pdf_engine, "_MAX_K_IMAGE_PIXELS", 3)
    op = ImageOp(Rect(20, 20, 40, 40), png(Image.new("RGB", (2, 2), _RED)), 0, None)
    pdf = _write(tmp_path, [op], size=(100.0, 100.0), ink="k")
    assert pymupdf.Pixmap(pdf, _only_image(pdf)).colorspace.n == 3
    assert pdf[0].get_pixmap().pixel(40, 40) == _RED
    pdf.close()


def test_default_ink_is_rgb(tmp_path):
    """`ink` を渡さない書き出しは ink="rgb" と同じで、RGB のまま書く (墨の命令が無い)。"""
    ops = [
        LineOp(10, 10, 100, 10, 2.0, _BLUE_F),
        _text_op("abcdefgh", 10, 60, 1.0),
        RectOp(Rect(10, 100, 50, 50), _RED_F, None, 0.0),
        ImageOp(Rect(10, 160, 20, 20), _RED_PNG, 0, None),
    ]
    default = _write(tmp_path, ops)
    body = default[0].read_contents()
    default.close()
    rgb = _write(tmp_path, ops, ink="rgb")
    assert rgb[0].read_contents() == body
    assert b"0 0 1 RG" in body and b"1 0 0 rg" in body and b"0 0 0 rg" in body
    assert not _CMYK_OP.search(body)
    assert pymupdf.Pixmap(rgb, _only_image(rgb)).colorspace.n == 3
    rgb.close()
