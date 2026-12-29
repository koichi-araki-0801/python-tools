"""PDF からページの要素を取り出す (`engine/pdf_engine.py`) と、読み込みの上限。

上限のテストは、かかった時間ではなく、上限で必ず止まることを見る (時間は端末で変わるため)。
"""

import io
import re
import time

import pymupdf
import pytest
from engine import classify, pdf_engine
from engine.pdf_engine import (
    MAX_RASTER_PIXELS,
    ElementBudget,
    PdfOpenError,
    RasterBudget,
    _PageElements,
    _render_background,
    _SeqnoIndex,
    load_document,
    open_lazy,
)
from export.grayscale import MAX_GRAY_IMAGE_PIXELS, luma
from export.svg_exporter import page_to_svg
from model.document import Page
from model.elements import (
    Dash,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    local_box,
)
from model.geometry_ops import rect_d
from PIL import Image

from .builders import png, text
from .pdfs import FILL_RECT, LINE_FROM, LINE_TO, PAGE_H, build_rotated_pdf
from .test_look import _IMAGE, _MASK, _MASK_RIGHT, _ON_GREEN, _painted_mask, _raw


def _extract(path) -> Page:
    with pymupdf.open(str(path)) as doc:
        return pdf_engine._extract_page(doc[0], 0, RasterBudget(), ElementBudget())


def _of(page, kind) -> list:
    return [e for e in page.elements if isinstance(e, kind)]


def _texts(page) -> dict:
    return {e.text: e for e in _of(page, TextElement)}


# ---- PDF を開く ----


def test_open_lazy_parses_one_page_at_a_time(vector_two_page_pdf):
    lazy = open_lazy(vector_two_page_pdf.read_bytes())
    assert lazy.page_count == 2
    page = lazy.parse(1, RasterBudget(), ElementBudget())
    assert (page.index, page.parsed) == (1, True)
    assert set(_texts(page)) == {"Header A", "Value 123"}
    lazy.close()
    lazy.close()  # 2 回閉じてもよい


def _page_bytes(words: str, image: bool) -> bytes:
    """文字 `words` と、ページの 1 割ほどの画像 (`image`) を置いた 1 ページの PDF。"""
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        if words:
            page.insert_text((20, 30), words)
        if image:
            page.insert_image((20, 50, 80, 110), stream=png(Image.new("RGB", (4, 4))))
        return doc.tobytes()


_READS = (
    "get_textpage",
    "get_bboxlog",
    "get_image_info",
    "get_drawings",
    "get_cdrawings",
)


@pytest.mark.parametrize(
    "words, image, counts",
    [
        # 文字数 (スキャンの判定) と rawdict は同じ textpage から取る。図形は、PyMuPDF の Point などに
        # 包み直す `get_drawings` (重い) でなく、包む前の `get_cdrawings` で取る
        ("Header and value", False, (1, 0, 0, 0, 1)),
        # 描いた順番 (`get_bboxlog`) は、画像の塊のあるページでだけ取る
        ("Header and value", True, (1, 1, 0, 0, 1)),
        # 画像の面積 (`get_image_info`) は、文字が少なくスキャンかもしれないページでだけ取る。
        # `get_image_info` は中で textpage を作る (画像の箱をページで切らないフラグなので、まとめない)
        ("Header", True, (2, 1, 1, 0, 1)),
    ],
)
def test_page_reads_only_what_it_needs(monkeypatch, words, image, counts):
    """MuPDF の取り出しは、どれも描画命令をはじめから読み直すので、要るページでだけ呼ぶ。"""
    made = dict.fromkeys(_READS, 0)
    for name in _READS:
        original = getattr(pymupdf.Page, name)

        def counting(self, *args, _name=name, _original=original, **kwargs):
            made[_name] += 1
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(pymupdf.Page, name, counting)
    lazy = open_lazy(_page_bytes(words, image))
    page = lazy.parse(0, RasterBudget(), ElementBudget())
    lazy.close()
    assert not page.is_scanned
    assert tuple(made[name] for name in _READS) == counts


def test_lazy_parse_empties_mupdf_cache_every_50_pages(monkeypatch):
    """MuPDF は読んだページのフォントや画像をキャッシュに溜め続ける (大きな PDF で数百 MB)。
    解析しながら、50 ページごとに空ける。数えるのは開いた PDF ごと。"""
    calls = []
    monkeypatch.setattr(pymupdf.TOOLS, "store_shrink", calls.append)
    with pymupdf.open() as doc:
        for _ in range(120):
            doc.new_page()
        data = doc.tobytes()
    lazy = open_lazy(data)
    for i in range(lazy.page_count):
        lazy.parse(i, RasterBudget(), ElementBudget())
    lazy.close()
    assert calls == [100, 100]


def test_too_many_pages_is_refused(monkeypatch, vector_two_page_pdf):
    assert pdf_engine.MAX_PAGES == 2_500  # 操作手順書に書いてある数
    monkeypatch.setattr(pdf_engine, "MAX_PAGES", 1)
    with pytest.raises(ValueError) as e:
        open_lazy(vector_two_page_pdf.read_bytes())
    assert str(e.value) == (
        "PDF のページ数（2 ページ）が、読み込める上限（1 ページ）を超えています。"
        "必要なページだけを別の PDF に保存してから読み込んでください。"
    )


@pytest.mark.parametrize("data", [b"%PDF-1.4 broken", b"not a pdf"])
def test_broken_pdf_is_refused(data):
    with pytest.raises(PdfOpenError) as e:
        open_lazy(data)
    assert str(e.value) == (
        "PDF を開けませんでした。ファイルが壊れているか、PDF ではない可能性があります。"
    )


def _encrypted(source, path, user_pw) -> str:
    with pymupdf.open(str(source)) as doc:
        doc.save(
            str(path),
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=user_pw,
            owner_pw="owner",
            permissions=0,
        )
    return str(path)


def test_only_a_pdf_that_needs_a_password_is_refused(vector_pdf, tmp_path):
    with pytest.raises(ValueError, match="パスワード"):
        load_document(_encrypted(vector_pdf, tmp_path / "locked.pdf", "secret"))
    # 印刷などの制限だけなら、制限の無い PDF と同じに読む
    limited = load_document(_encrypted(vector_pdf, tmp_path / "limited.pdf", ""))
    plain = load_document(str(vector_pdf))
    assert page_to_svg(limited.pages[0]) == page_to_svg(plain.pages[0])


# ---- 要素の抽出 ----


def test_vector_page(vector_pdf):
    page = _extract(vector_pdf)
    assert {"text", "line", "rect"} <= {e.kind for e in page.elements}
    assert not page.is_scanned


def test_scanned_page_has_a_background(scanned_pdf):
    page = _extract(scanned_pdf)
    assert page.is_scanned and page.background.png_bytes
    assert "data:image/png;base64," in page_to_svg(page)


@pytest.mark.parametrize(
    "chars, page_area, image_area, expected",
    [
        (9, 100.0, 50.0, True),  # 9 文字は「ほぼ無い」、画像の割合はちょうど 0.5
        (10, 100.0, 100.0, False),
        (0, 100.0, 49.9, False),
        (0, 0.0, 10.0, False),
        (0, -1.0, 10.0, False),
    ],
)
def test_is_scanned(chars, page_area, image_area, expected):
    assert classify.is_scanned(chars, page_area, image_area) is expected
    # 画像の面積は、文字が 10 字に届かないときだけ判定に使う
    assert classify.needs_image_area(chars) is (chars < 10)


def test_paint_order(banner_pdf):
    page = _extract(banner_pdf)
    assert _of(page, TextElement)[0].z > _of(page, RectElement)[0].z


def test_ocr_text_is_marked_invisible(ocr_layer_pdf):
    page = _extract(ocr_layer_pdf)
    assert not page.is_scanned  # 文字が 10 字以上ある
    assert {s: (e.invisible, e.manual_cover) for s, e in _texts(page).items()} == {
        "Header Text": (True, False),
        "Body line one": (True, False),
        "visible text": (False, False),
    }


def test_text_stays_visible_when_matching_is_given_up(ocr_layer_pdf, monkeypatch):
    """照合を諦めたページで見えない側へ倒すと、文字が全部消えて白紙になる。描かない文字だけは、
    文字そのものの透明度で分かる。"""
    monkeypatch.setattr(pdf_engine, "_SEQNO_MAX_CANDIDATES", 1)
    texts = _texts(_extract(ocr_layer_pdf))
    shown = {s: not e.invisible for s, e in texts.items()}
    assert shown == {"Header Text": False, "Body line one": False, "visible text": True}


@pytest.mark.parametrize(
    "paint, color, invisible",
    [
        (b"/Pattern cs /P scn", "#000000", False),  # グラデーションで塗った文字
        (b"/G gs", "#00000000", True),  # 透明にして隠した文字
    ],
    ids=["pattern", "transparent"],
)
def test_text_with_zero_alpha(tmp_path, paint, color, invisible):
    shading = (
        "/ShadingType 2/ColorSpace/DeviceRGB/Coords[0 0 200 0]"
        "/Function<</FunctionType 2/Domain[0 1]/C0[1 0 0]/C1[0 0 1]/N 1>>"
    )
    resources = (
        "<</Font<</F<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>>>"
        f"/Pattern<</P<</PatternType 2/Shading<<{shading}>>>>>>"
        "/ExtGState<</G<</ca 0>>>>>>"
    )
    path = tmp_path / "zero_alpha.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        doc.xref_set_key(page.xref, "Resources", resources)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, paint + b" BT /F 20 Tf 50 100 Td (Title) Tj ET")
        doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
        doc.save(str(path))
    (el,) = _of(_extract(path), TextElement)
    assert (el.text, el.color, el.invisible) == ("Title", color, invisible)


# ---- 空白を詰めた文字 ----
# 財務諸表には、金額を空白で右寄せにした文字や、列の間を空白で埋めた行がある。SVG は空白を
# 詰めて描くので、空白を含む幅のまま渡すと字が横へ引き伸ばされる。

_SIZE = 8.21


@pytest.fixture
def spaced_pdf(tmp_path):
    path = tmp_path / "spaced.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    for x, y, s in (
        (450.63, 174, "         360,165 "),
        (60, 174, "Interest income"),
        (300, 200, "5,624,978          -          -          5,624,978"),
        (60, 200, "Income from investments"),
    ):
        page.insert_text((x, y), s, fontsize=_SIZE)
    doc.save(str(path))
    doc.close()
    return path


def _char_lefts(path, char) -> list:
    """PyMuPDF が返す、`char` の左端の位置。"""
    with pymupdf.open(str(path)) as doc:
        return [
            c["bbox"][0]
            for block in doc[0].get_text("rawdict")["blocks"]
            for line in block.get("lines", [])
            for span in line["spans"]
            for c in span["chars"]
            if c["c"] == char
        ]


def test_padding_spaces_are_trimmed(spaced_pdf):
    page = _extract(spaced_pdf)
    texts = _texts(page)
    number, label = texts["360,165"], texts["Interest income"]
    left = _char_lefts(spaced_pdf, "3")[0]
    assert (number.bbox.x, number.origin_x) == pytest.approx((left, left), abs=0.01)
    assert (label.bbox.x, label.origin_x) == pytest.approx((60, 60), abs=0.01)
    line = next(ln for ln in page_to_svg(page).splitlines() if ">360,165</text>" in ln)
    width = float(re.search(r'textLength="([^"]*)"', line).group(1))
    assert width == pytest.approx(number.bbox.w, abs=0.01)
    assert width < _SIZE * 0.6 * 7  # 数字 7 字分 (空白を含む幅は約 52pt)


def test_text_is_split_at_runs_of_spaces(spaced_pdf):
    page = _extract(spaced_pdf)
    assert "Income from investments" in _texts(page)  # 空白 1 つでは分けない
    row = [e for e in _of(page, TextElement) if e.origin_y > 190 and e.origin_x >= 300]
    row.sort(key=lambda e: e.origin_x)
    assert [e.text for e in row] == ["5,624,978", "-", "-", "5,624,978"]
    dashes = _char_lefts(spaced_pdf, "-")
    assert [e.origin_x for e in row[1:3]] == pytest.approx(dashes, abs=0.01)
    assert all(e.bbox.w < _SIZE * 0.6 * 9 for e in row)


# ---- `/Rotate` 付きのページ ----
# PyMuPDF は座標を回転前の空間で返す。取り出した要素は、表示上の空間に写っている。


def _in_box(x, y, box, tol=0.5) -> bool:
    return box.x - tol <= x <= box.x1 + tol and box.y - tol <= y <= box.y1 + tol


def _corners(box) -> list:
    return [(box.x, box.y), (box.x1, box.y1)]


def _drawing_points(el) -> list:
    if isinstance(el, LineElement):
        return [(el.x0, el.y0), (el.x1, el.y1)]
    if isinstance(el, RectElement):
        return _corners(el.rect)
    return [(float(x), float(y)) for x, y in re.findall(r"(-?[\d.]+),(-?[\d.]+)", el.d)]


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_rotated_page_is_extracted_as_shown(tmp_path, rotate):
    path = build_rotated_pdf(
        tmp_path / "r.pdf", rotate, counter_rotated=True, with_path=True
    )
    page = _extract(path)
    whole = Rect(0, 0, page.width_pt, page.height_pt)
    (label,) = [e for e in _of(page, TextElement) if not e.invisible]
    assert label.rotation == 0 and label.bbox.w > label.bbox.h
    points = [*_corners(label.bbox), (label.origin_x, label.origin_y)]
    assert all(_in_box(x, y, whole) for x, y in points)

    drawings = [e for e in page.elements if not isinstance(e, TextElement)]
    assert {type(e) for e in drawings} == {LineElement, RectElement, PathElement}
    for el in drawings:
        points = _drawing_points(el)
        assert len(points) >= 2
        assert all(_in_box(x, y, el.bbox) for x, y in points)
        assert all(_in_box(x, y, whole) for x, y in [*points, *_corners(el.bbox)])


@pytest.mark.parametrize("rotate, expected", [(0, 270), (90, 0), (180, 90), (270, 180)])
def test_text_rotation_as_shown(tmp_path, rotate, expected):
    # 回転前の空間で、下から上へ書いた文字
    path = build_rotated_pdf(tmp_path / "u.pdf", rotate, counter_rotated=False)
    (label,) = [e for e in _of(_extract(path), TextElement) if not e.invisible]
    assert label.rotation == expected


def test_page_rotation_does_not_change_the_paint_order(tmp_path):
    def order(rotate):
        path = build_rotated_pdf(tmp_path / f"{rotate}.pdf", rotate, True)
        return [
            (type(e), e.z, getattr(e, "invisible", None))
            for e in _extract(path).elements
        ]

    assert order(0) == order(90)


def test_rotated_page_with_cropbox(tmp_path):
    # CropBox の左上を (off, off) へずらすと、回転前の点 (x, y) は (x - off, y - off) になり、
    # 時計回りの 90 度は、回転前の高さ h を使って (x, y) を (h - y, x) へ写す。
    off = 30.0
    path = build_rotated_pdf(tmp_path / "c.pdf", 90, True, cropbox_offset=off)
    page = _extract(path)

    def shown(x, y):
        return (PAGE_H - off - (y - off), x - off)

    whole = Rect(0, 0, page.width_pt, page.height_pt)
    assert all(_in_box(x, y, whole) for e in page.elements for x, y in _corners(e.bbox))
    (line,), (rect,) = _of(page, LineElement), _of(page, RectElement)
    assert (line.x0, line.y0, line.x1, line.y1) == pytest.approx(
        (*shown(*LINE_FROM), *shown(*LINE_TO)), abs=0.01
    )
    x0, y0, x1, y1 = FILL_RECT
    (right, top), (left, bottom) = shown(x0, y0), shown(x1, y1)
    box = rect.rect
    assert (box.x, box.y, box.x1, box.y1) == pytest.approx(
        (left, top, right, bottom), abs=0.01
    )


def test_local_box_swaps_for_quarter_turns():
    box = Rect(10, 20, 4, 30)
    assert local_box(box, 0) == local_box(box, 180) == box
    assert local_box(box, 90) == Rect(-3, 33, 30, 4)


# ---- 画像の切り抜き ----


def test_image_clip_is_extracted(clipped_image_pdf, scanned_pdf):
    page = _extract(clipped_image_pdf)
    (img,) = _of(page, ImageElement)
    assert "M50,50" in img.clip_d and "L150,50" in img.clip_d
    svg = page_to_svg(page)
    assert '<clipPath id="imgclip-' in svg and 'clip-path="url(#imgclip-' in svg
    assert all(img.clip_d == "" for img in _of(_extract(scanned_pdf), ImageElement))


# `get_cdrawings` と同じ形 (点はタプル、矩形は 4 つ組)
_CLIP_BOX = (0.0, 0.0, 10.0, 10.0)


def _lines(*points) -> list:
    pts = [tuple(float(v) for v in p) for p in points]
    return [("l", a, b) for a, b in zip(pts, pts[1:])]


_OUTER = _lines((0, 0), (10, 0), (10, 10))
_INNER = _lines((1, 1), (9, 1), (9, 9))
_TOO_MANY = _lines((0, 0), (0, 0)) * (pdf_engine.MAX_CLIP_ITEMS + 1)


@pytest.mark.parametrize(
    "clips, start",
    [
        ([(1, _OUTER)], "M0,0"),
        ([(1, _OUTER), (3, _INNER)], "M1,1"),  # 最も内側 (level が大きい) を採る
        ([(3, _TOO_MANY), (1, _INNER)], "M1,1"),  # 使えなければ外側へ
        ([(1, _TOO_MANY)], ""),
        # 画像と同じ矩形だけの形はページ全体に付くので、拾わない
        ([(1, [("re", _CLIP_BOX)])], ""),
        ([(1, [])], ""),
        # 逆向きに書かれた矩形も、向きをそろえて書く
        (
            [(1, [("re", (10.0, 10.0, 0.0, 0.0), 1), ("re", (1.0, 1.0, 2.0, 2.0), 1)])],
            "M0,0H10",
        ),
    ],
)
def test_which_clip_is_used(clips, start):
    drawings = [
        {"type": "clip", "scissor": _CLIP_BOX, "items": items, "level": level}
        for level, items in clips
    ]
    d, _even_odd = pdf_engine._clip_path_for(
        pdf_engine._clip_index(drawings), Rect(0, 0, 10, 10)
    )
    assert d.startswith(start) and bool(d) == bool(start)


# 1 画素の赤い画像を、紙 (200pt 四方) の上の 100pt 四方に置く。表示上 (y 下向き) で
# x 0〜100・y 100〜200 の箱になる。
_RED_PICTURE = (_IMAGE % (1, 1, 8, "/ColorSpace/DeviceRGB"), b"\xff\x00\x00")
_AT_CORNER = b" q 100 0 0 100 0 0 cm /Im0 Do Q"
_TURNED = (
    b" q 0 100 -100 0 100 0 cm /Im0 Do Q"  # 画像そのものを 90 度回して同じ箱に置く
)
_CLIP_20_140 = b"q 20 20 40 40 re W n"  # 表示上で x 20〜60・y 140〜180 だけを見せる
_CORNER_BOX = Rect(0, 100, 100, 100)
_CLIPPED = "M20,140H60V180H20Z"


@pytest.mark.parametrize(
    "content, boxes",
    [
        (_AT_CORNER, [(_CORNER_BOX, _CORNER_BOX, "")]),
        # 切り抜いた画像は元の大きさで置き、見える所で切る (押し縮めない)
        (
            _CLIP_20_140 + _AT_CORNER + b" Q",
            [(_CORNER_BOX, Rect(20, 140, 40, 40), _CLIPPED)],
        ),
        (
            _CLIP_20_140 + _TURNED + b" Q",
            [(_CORNER_BOX, Rect(20, 140, 40, 40), _CLIPPED)],
        ),
        # 一部が紙の外の画像も同じ
        (
            b" q 100 0 0 100 150 50 cm /Im0 Do Q",
            [(Rect(150, 50, 100, 100), Rect(150, 50, 50, 100), "M150,50H200V150H150Z")],
        ),
        # 外が小さい矩形・内が大きい三角の入れ子は、三角でなく見える箱で切る
        (
            _CLIP_20_140 + b" 0 0 m 200 0 l 100 200 l h W n" + _AT_CORNER + b" Q",
            [(_CORNER_BOX, Rect(20, 140, 40, 40), _CLIPPED)],
        ),
        # 見えない画像 (紙の外、空の切り抜きの中) は要素にしない
        (b" q 50 0 0 50 300 300 cm /Im0 Do Q", []),
        (b"q 0 0 0 0 re W n" + _AT_CORNER + b" Q", []),
    ],
    ids=[
        "whole",
        "rect clip",
        "turned image",
        "off the edge",
        "nested",
        "off page",
        "empty clip",
    ],
)
def test_image_box_and_clip(tmp_path, content, boxes):
    """画像を置いた箱 (`rect`) と見える箱 (`bbox`) と切り抜き (`clip_d`)。"""
    path = tmp_path / "image.pdf"
    with _raw(_ON_GREEN + content, _RED_PICTURE) as doc:
        doc.save(str(path))
    images = _of(_extract(path), ImageElement)
    assert [(e.rect, e.bbox, e.clip_d) for e in images] == boxes


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_clipped_image_on_turned_page(tmp_path, rotation):
    """回したページでも、置いた箱は元の大きさで、切り抜きは見える箱の矩形になる。"""
    path = tmp_path / "image.pdf"
    with _raw(_ON_GREEN + _CLIP_20_140 + _AT_CORNER + b" Q", _RED_PICTURE) as doc:
        doc[0].set_rotation(rotation)
        doc.save(str(path))
    (image,) = _of(_extract(path), ImageElement)
    box, placed = image.bbox, image.rect
    assert (placed.w, placed.h) == pytest.approx((100, 100))
    # 置いた箱も回して写す (写し忘れると、見える箱を囲まない)
    assert placed.x <= box.x and placed.y <= box.y
    assert box.x1 <= placed.x1 and box.y1 <= placed.y1
    assert (box.w, box.h) == pytest.approx((40, 40))
    assert image.clip_d == rect_d(box.x, box.y, box.x1, box.y1)


def test_hidden_mask_does_not_shift_colors(tmp_path):
    """見える・見えない・見えるの順のマスクで、見える 2 つに 1 番目と 3 番目の色が付く。"""
    at = b" q 40 0 0 40 %d 20 cm /Im0 Do Q"
    content = b"1 0 0 rg" + at % 20 + b" 0 1 0 rg" + at % 300 + b" 0 0 1 rg" + at % 120
    path = tmp_path / "masks.pdf"
    with _raw(content, (_MASK % "", _MASK_RIGHT)) as doc:
        doc.save(str(path))
    colors = []
    for image in sorted(_of(_extract(path), ImageElement), key=lambda e: e.rect.x):
        with Image.open(io.BytesIO(image.img_bytes)) as im:
            colors.append(im.convert("RGBA").getpixel((7, 0)))
    assert colors == [(255, 0, 0, 255), (0, 0, 255, 255)]


# ---- 描画順の照合 ----

_BIG = 2_147_483_648.0
_INFINITE = Rect(-_BIG, -_BIG, _BIG * 2, _BIG * 2)  # 影の塗りなどが持つ、果ての無い箱


@pytest.mark.parametrize(
    "query, candidates, expected",
    [
        # 軸ラベル全体の大きな箱より、ぴったり合う凡例の箱を選ぶ (凡例が背景に隠れない)
        (
            Rect(105, 238, 66, 14),
            [(12, Rect(62, 214, 413, 60)), (26, Rect(105, 243, 90, 8))],
            26,
        ),
        (Rect(105, 243, 66, 8), [(7, Rect(100, 240, 100, 15))], 7),
        (Rect(0, 0, 10, 10), [(3, Rect(100, 100, 100, 100))], -1),
        (Rect(100, 100, 20, 10), [(0, _INFINITE), (5, Rect(99, 99, 22, 12))], 5),
        # 同じくらい合うときは、見る順ではなく元の並びで先のほう
        (Rect(0, 0, 10, 10), [(9, Rect(0, 0, 10, 10)), (4, Rect(0, 0, 10, 10))], 9),
        (Rect(0, 0, 10, 32), [(9, Rect(0, 20, 10, 4)), (4, Rect(0, 2, 10, 4))], 9),
        (Rect(0, 0, 10, 10), [(9, Rect(0, 0, 10, 1000)), (4, Rect(1, 1, 1, 1))], 9),
    ],
)
def test_seqno_match(query, candidates, expected):
    assert _SeqnoIndex(candidates).match(query, -1) == expected


@pytest.mark.parametrize(
    "count, step, query_y, expected, limit",
    [
        (5_000, 20.0, 4_000.0, 200, 8),  # 見るのは同じ高さの候補だけ
        (pdf_engine._SEQNO_MAX_SCAN * 3, 0, 0, 0, pdf_engine._SEQNO_MAX_SCAN),
    ],
)
def test_seqno_scan_is_bounded(monkeypatch, count, step, query_y, expected, limit):
    index = _SeqnoIndex([(i, Rect(10, i * step, 30, 9)) for i in range(count)])
    calls = []
    original = pdf_engine._overlap_area

    def counting(a, b):
        calls.append(1)
        return original(a, b)

    monkeypatch.setattr(pdf_engine, "_overlap_area", counting)
    assert index.match(Rect(10, query_y, 30, 9), -1) == expected
    assert len(calls) <= limit


def test_seqno_index_gives_up_on_too_many_candidates(monkeypatch):
    """諦めたときは既定値を返す。多すぎるときは、索引も組まない。"""
    tall = _SeqnoIndex([(i, _INFINITE) for i in range(pdf_engine._SEQNO_MAX_TALL + 1)])
    assert tall.degraded and tall.match(Rect(0, 0, 10, 10), 7) == 7
    monkeypatch.setattr(pdf_engine, "_SEQNO_MAX_CANDIDATES", 10)
    many = _SeqnoIndex([(i, Rect(0, i * 20.0, 10, 10)) for i in range(11)])
    assert many.degraded and many.bands == {}
    assert many.match(Rect(0, 0, 10, 10), 3) == 3


def _fail(*_args):
    raise RuntimeError("色を読めない")


@pytest.mark.parametrize(
    "break_colors",
    [
        # 色を受け取る途中で失敗した (MuPDF の描画ごと止まる)
        lambda mp: mp.setattr(pdf_engine._MaskColors, "fill_image_mask", _fail),
        # 色の数が、マスクの数と合わない
        lambda mp: mp.setattr(pdf_engine, "_mask_colors", lambda _page: []),
    ],
    ids=["device fails", "counts differ"],
)
def test_mask_without_color_is_black_on_top(monkeypatch, tmp_path, break_colors):
    """マスクの色が取れなくても、ページは出し、マスクは既定の黒で地の上に描く。"""
    break_colors(monkeypatch)
    path = tmp_path / "mask.pdf"
    with _painted_mask("") as doc:
        doc.save(str(path))
    page = _extract(path)
    (image,) = _of(page, ImageElement)
    (ground,) = _of(page, RectElement)
    assert image.z > ground.z
    with Image.open(io.BytesIO(image.img_bytes)) as im:
        rgba = im.convert("RGBA")
        assert rgba.getpixel((7, 0)) == (0, 0, 0, 255)  # 右半分が塗る所
        assert rgba.getpixel((0, 0))[3] == 0


# ---- 画素数と要素数の上限 ----


def test_gray_pixel_limits_are_the_same():
    # `grayscale.py` は PyMuPDF を読み込めず、`pdf_engine.py` は `export/` を読まないので、
    # 同じ値を 2 か所に書いてある
    assert MAX_GRAY_IMAGE_PIXELS == pdf_engine._MAX_K_IMAGE_PIXELS
    # A4 を 600dpi でスキャンした画像 (4,961 x 7,016)。スキャナは少し大きめに出すことがある
    assert MAX_GRAY_IMAGE_PIXELS >= 5100 * 7200


def test_luma_is_the_same_as_grayscale():
    """PDF の K の画像と SVG のグレーが同じ明るさになるよう、複製した式を同じに保つ。"""
    for rgb in [(0, 0, 0), (255, 255, 255), (0, 255, 0), (241, 91, 102), (35, 31, 32)]:
        assert pdf_engine._luma(*rgb) == luma(*rgb), rgb


def _backgrounds(width, height, budget, count=1) -> list:
    with pymupdf.open() as doc:
        page = doc.new_page(width=width, height=height)
        return [_render_background(page, budget) for _ in range(count)]


@pytest.mark.parametrize(
    "size, drawn",
    [
        (595, True),
        (5_000, True),  # 解像度を下げれば収まる
        (20_000, False),  # 下限まで下げても収まらない。背景は諦める
    ],
)
def test_background_of_a_huge_page(size, drawn):
    started = time.perf_counter()
    (background,) = _backgrounds(size, size, RasterBudget())
    assert time.perf_counter() - started < 5.0
    assert (background is not None) == drawn
    if drawn:
        assert background.rect.w == pytest.approx(size)


def test_pixel_budget_covers_all_pages():
    # 2000x2000 のページは、1 枚でちょうど 1 ページ分の上限になる
    first, second = _backgrounds(2_000, 2_000, RasterBudget(MAX_RASTER_PIXELS), 2)
    assert first is not None and second is None


@pytest.mark.parametrize("budget_type", [RasterBudget, ElementBudget])
def test_budget_is_given_back_up_to_the_total(budget_type):
    budget = budget_type(total=5)
    assert budget.take(3) and not budget.take(3)
    budget.give_back(3)
    assert budget.remaining == 5
    budget.give_back(10)
    assert budget.remaining == 5


def test_page_is_truncated_at_the_element_limit(monkeypatch, vector_pdf):
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", 3)
    page = Page(0, 100, 100)
    sink = _PageElements(page, ElementBudget())
    added = [sink.add(text("字", 0, 10)) for _ in range(5)]
    assert added == [True, True, True, False, False]
    assert (len(page.elements), page.truncated, sink.full) == (3, True, True)
    for limit in (1, 2):  # 文字の途中と、図形の途中で当たる
        monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", limit)
        extracted = _extract(vector_pdf)
        assert (len(extracted.elements), extracted.truncated) == (limit, True)


def test_element_budget_covers_all_pages():
    budget = ElementBudget(total=2)
    first, second = Page(0, 1, 1), Page(1, 1, 1)
    a, b = _PageElements(first, budget), _PageElements(second, budget)
    assert [a.add(text("x", 0, 10)), b.add(text("y", 0, 10))] == [True, True]
    assert b.add(text("z", 0, 10)) is False
    assert (first.truncated, second.truncated) == (False, True)


@pytest.mark.parametrize("limit", ["MAX_RASTER_PIXELS", "_MAX_CONVERTED_PIXELS"])
def test_too_large_image_is_kept_and_reported(monkeypatch, limit):
    """上限を超える画像は、変換せずに元のまま置いて知らせる。"""
    monkeypatch.setattr(pdf_engine, limit, 99)
    block = {"image": b"x", "ext": "jpx", "width": 10, "height": 10}
    page = Page(0, 100, 100)
    reader = pdf_engine._ImageReader(page, {})
    img = reader.element({**block, "bbox": (0, 0, 10, 10)}, 0)
    assert (img.img_bytes, img.ext, page.unshown_images) == (b"x", "jpx", True)


# ---- 図形の描き方 ----


@pytest.mark.parametrize(
    "dashes, dash",
    [
        ("[ 6 2 ] 2", Dash((6, 2), 2, 1)),
        ("[] 0", None),
        (None, None),
        ("[ 0 0 ] 0", None),
        ("[ 3 -1 ] 0", None),
        ("[ x ] 0", None),
        (f"[ {'1 ' * 33}] 0", None),
    ],
)
def test_dash_pattern(dashes, dash):
    assert pdf_engine._dash_of({"dashes": dashes, "lineCap": (0, 1, 0)}) == dash


def test_band_stays_above_the_fill_of_its_own_row(tmp_path):
    """行ごとに「地の色、文字」の順で描いた詰まった表。帯の端が上の行の文字の箱に触れても、
    上の行まで下げない (自分の行の地の色に隠れて、帯が消える)。"""
    path = tmp_path / "rows.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        for i in range(2):
            top = 50 + i * 12
            page.draw_rect((20, top, 180, top + 12), color=None, fill=(0.8, 0.9, 1))
            page.insert_text((30, top + 9), f"Row {i}", fontsize=10)
        page.add_highlight_annot(page.search_for("Row 1"))
        doc.save(str(path))
    order = [type(e) for e in _extract(path).live_elements()]
    assert order == [RectElement, TextElement, RectElement, PathElement, TextElement]


@pytest.mark.parametrize("limit, behind", [(1, True), (0, False)])
def test_multiplied_band_goes_under_the_text(tmp_path, monkeypatch, limit, behind):
    """掛け合わせて塗る図形が多すぎるページでは、下げるのを諦める。"""
    monkeypatch.setattr(pdf_engine, "_MAX_MULTIPLY", limit)
    path = tmp_path / "band.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.insert_text((50, 100), "Title", fontsize=20)
        page.add_highlight_annot((40, 80, 110, 105))
        doc.save(str(path))
    order = [type(e) for e in _extract(path).live_elements()]
    expected = [PathElement, TextElement]
    assert order == (expected if behind else expected[::-1])
