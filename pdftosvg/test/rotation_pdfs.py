"""`/Rotate` 付きページの合成 PDF を作るテスト用ヘルパ。

conftest.py に置かない理由は `pdftosvg_js_harness.py` と同じ (テストから import するため)。
内容はすべて回転前の空間へ置いてから最後に `set_rotation` するので、PyMuPDF が返す
文字・描画の座標は回転前の空間のまま、`page.rect` だけが回転後になる。
"""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from PIL import Image

PAGE_W = 595.22
PAGE_H = 842.0
VISIBLE_TEXT = "Hello World 12345"
INVISIBLE_TEXT = "Hidden layer text"
_FONT_SIZE = 12
# 文字の起点。文字列の長さ (約 100pt) をどの向きへ伸ばしてもページ内に収まる位置に置く。
_VISIBLE_AT = (300.0, 421.0)
_INVISIBLE_AT = (250.0, 300.0)
_UPRIGHT_ROTATE = 90  # 回転前の空間で下から上へ書く向き (`insert_text` の rotate)
# 線の端点と塗り矩形 (x0, y0, x1, y1)。回転前の空間の座標で、テストが表示上の期待値を出す元。
LINE_FROM = (50.0, 50.0)
LINE_TO = (150.0, 80.0)
FILL_RECT = (60.0, 700.0, 160.0, 760.0)
# `with_path=True` で足す折れ線 (閉じた三角形)。線分が 2 本以上なので `PathElement` になる。
POLYLINE = ((400.0, 100.0), (500.0, 150.0), (450.0, 220.0))


def build_rotated_pdf(
    path: Path,
    rotate: int,
    counter_rotated: bool,
    cropbox_offset: float = 0.0,
    *,
    with_path: bool = False,
) -> Path:
    """595.22x842 のページ 1 枚に文字・線・塗り矩形・不可視文字を置き、`rotate` で回す。

    `counter_rotated=True` は文字を `-rotate` 方向に回して置き、表示上で横書きに見せる。
    `False` は `rotate` に関係なく回転前の空間で下から上へ書く。`cropbox_offset > 0` なら
    CropBox の原点をその分ずらす。`with_path=True` なら `POLYLINE` の折れ線も置く。
    """
    text_rotate = rotate if counter_rotated else _UPRIGHT_ROTATE
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.insert_text(_VISIBLE_AT, VISIBLE_TEXT, fontsize=_FONT_SIZE, rotate=text_rotate)
    page.draw_line(LINE_FROM, LINE_TO, color=(0, 0, 0), width=1)
    page.draw_rect(pymupdf.Rect(*FILL_RECT), color=None, fill=(0.8, 0.2, 0.2))
    if with_path:
        page.draw_polyline(POLYLINE, color=(0, 0, 1), width=1, closePath=True)
    page.insert_text(
        _INVISIBLE_AT,
        INVISIBLE_TEXT,
        fontsize=_FONT_SIZE,
        rotate=text_rotate,
        render_mode=3,
    )
    if cropbox_offset > 0:
        # 右下は MediaBox の値をそのまま使う (`PAGE_W` は保存時に float32 へ丸まり、
        # 定数で書くと MediaBox をわずかにはみ出して拒否される)。
        box = page.mediabox
        page.set_cropbox(pymupdf.Rect(cropbox_offset, cropbox_offset, box.x1, box.y1))
    page.set_rotation(rotate)
    doc.save(str(path))
    doc.close()
    return path


VERTICAL_LABEL = "Axis Label"
# 縦の軸ラベルの起点。下から上へ書くので、文字列は起点から上へ伸びる。
_VERTICAL_LABEL_AT = (100.0, 500.0)


def build_rotated_and_label_pdf(path: Path) -> Path:
    """2 ページの PDF。1 ページ目は `build_rotated_pdf(rotate=90, counter_rotated=True)` と
    同じ中身、2 ページ目は回転なしのページに縦の軸ラベル (下から上へ読む) を 1 つ置く。"""
    rotated = build_rotated_pdf(path.with_suffix(".p1.pdf"), 90, counter_rotated=True)
    doc = pymupdf.open(str(rotated))
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.insert_text(
        _VERTICAL_LABEL_AT, VERTICAL_LABEL, fontsize=_FONT_SIZE, rotate=_UPRIGHT_ROTATE
    )
    doc.save(str(path))
    doc.close()
    rotated.unlink()
    return path


def _derotated(page: pymupdf.Page, rotate: int) -> pymupdf.Matrix:
    """表示上 (`rotate` を掛けたあと) の点を回転前の空間へ戻す行列。"""
    page.set_rotation(rotate)
    m = page.derotation_matrix
    page.set_rotation(0)
    return m


def _ocr_band_png(rotate: int) -> bytes:
    """`conftest._build_ocr_layer_pdf` と同じ画像 (600x400、上 80px が帯色 (200,220,240)・下が白)
    を、反時計回りに `rotate` 度回したもの (ページの `/Rotate` は時計回りなので、貼ると戻る)。"""
    img = Image.new("RGB", (600, 400), (255, 255, 255))
    img.paste((200, 220, 240), (0, 0, 600, 80))
    img = img.rotate(rotate, expand=True)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_rotated_ocr_pdf(path: Path, rotate: int) -> Path:
    """`ocr_layer_pdf` と同じ中身を、表示上で同じ 300x200 に見えるよう回して置いた PDF。

    回転前のページは 90/270 なら 200x300、180 なら 300x200。画像と文字は回転前の空間で
    `-rotate` 方向に回して置き、最後に `set_rotation(rotate)` する。画像は画素そのものを回して
    (スキャナが縦長のまま保存した形) 回転なしで貼るので、画素の向きと表示上の向きが食い違う。
    """
    w, h = (200, 300) if rotate in (90, 270) else (300, 200)
    doc = pymupdf.open()
    page = doc.new_page(width=w, height=h)
    back = _derotated(page, rotate)
    page.insert_image(page.rect, stream=_ocr_band_png(rotate))
    for at, text, mode in (
        ((20, 30), "Header Text", 3),
        ((20, 120), "Body line one", 3),
        ((20, 150), "visible text", 0),
    ):
        page.insert_text(
            pymupdf.Point(at) * back,
            text,
            fontsize=_FONT_SIZE,
            rotate=rotate,
            render_mode=mode,
        )
    page.set_rotation(rotate)
    doc.save(str(path))
    doc.close()
    return path


def build_rotated_clipped_image_pdf(path: Path) -> Path:
    """三角形で切り抜いた画像を 1 枚持つ 200x300 のページを `/Rotate 90` で回した PDF。

    画像は回転前の (50,50)-(150,250)、クリップは三角形 (50,50)-(150,50)-(150,250)。表示上
    (x, y) -> (300 - y, x) に写るので、画像は (50,50)-(250,150)、三角形は
    (250,50)-(250,150)-(50,150) になる。作り方は `conftest.clipped_image_pdf` と同じ。
    """
    img = Image.new("RGB", (40, 80), (255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=300)
    page.insert_image(pymupdf.Rect(50, 50, 150, 250), stream=buf.getvalue())
    page.clean_contents()
    xref = page.get_contents()[0]
    src = doc.xref_stream(xref)
    # 生のコンテンツストリームは左下原点なので raw y = 300 - page_y で書く。
    doc.update_stream(xref, b"q 50 250 m 150 250 l 150 50 l h W n\n" + src + b"\nQ\n")
    page.set_rotation(90)
    doc.save(str(path))
    doc.close()
    return path
