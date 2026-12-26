"""テスト用の合成 PDF を作る関数 (`/Rotate` 付きのページと、ToUnicode の無いフォント)。

テストから import するので、fixture だけを置く conftest.py とは分けてある。
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf
from fontTools.ttLib import TTFont
from PIL import Image

from .builders import png

# ---- `/Rotate` 付きのページ ----
# 内容はすべて回転前の空間へ置いてから最後に `set_rotation` する。PyMuPDF が返す文字・描画の
# 座標は回転前の空間のままで、`page.rect` だけが回転後になる。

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
    return png(img)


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
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=300)
    page.insert_image(pymupdf.Rect(50, 50, 150, 250), stream=png(img))
    page.clean_contents()
    xref = page.get_contents()[0]
    src = doc.xref_stream(xref)
    # 生のコンテンツストリームは左下原点なので raw y = 300 - page_y で書く。
    doc.update_stream(xref, b"q 50 250 m 150 250 l 150 50 l h W n\n" + src + b"\nQ\n")
    page.set_rotation(90)
    doc.save(str(path))
    doc.close()
    return path


# ---- ToUnicode を持たない Type0 / Identity フォント ----
# `insert_text` でフォントを埋め込んでから `/ToUnicode` を外すと、MuPDF は文字を引けず
# グリフ番号 (GID) をそのまま文字として返す。Word が書き出す壊れた PDF と同じ形に寄せるため、
# `/W` は既定で使った GID だけに絞り直す。

SAMPLE_TEXT = "The Portfolio was managed in-line with 2025 objectives"
_BROKEN_FONT_SIZE = 11
_BROKEN_TEXT_AT = (50.0, 100.0)
_TJ = re.compile(rb"\[<([0-9a-fA-F]+)>\]\s*TJ")
_GID_HEX = 4  # Identity-H の 1 文字 (2 バイト) の 16 進の桁数
_REF = re.compile(r"(\d+)\s+\d+\s+R")
# 形の崩れた `/W` は `xref_set_key` が受け付けないので、別のオブジェクトに置いた仮の配列を
# 保存後のバイト列で同じ長さのまま書き換える (相互参照表の位置がずれないように)。
_W_PLACEHOLDER_LEN = 64


def _descendant(doc: pymupdf.Document, xref: int) -> int:
    return int(_REF.search(doc.xref_get_key(xref, "DescendantFonts")[1]).group(1))


def _used_gids(doc: pymupdf.Document, page: pymupdf.Page) -> list:
    gids: set = set()
    for xref in page.get_contents():
        for hexes in _TJ.findall(doc.xref_stream(xref)):
            gids.update(
                int(hexes[i : i + _GID_HEX], 16) for i in range(0, len(hexes), _GID_HEX)
            )
    return sorted(gids)


def _used_widths(font: Path, gids: list) -> str:
    """使った GID だけの `/W` (Word と同じ形)。幅はフォントの送り幅を 1000 単位に丸めたもの。"""
    tt = TTFont(str(font), lazy=True)
    scale = 1000.0 / tt["head"].unitsPerEm
    metrics = tt["hmtx"].metrics
    order = tt.getGlyphOrder()
    return (
        "["
        + " ".join(f"{g} [{round(metrics[order[g]][0] * scale)}]" for g in gids)
        + "]"
    )


def _spread_tj(doc: pymupdf.Document, page: pymupdf.Page, gap: int) -> None:
    """`[<...>] TJ` を、1 文字ごとに `-gap` の字間を挟んだ `[<..> -gap <..>] TJ` に差し替える。"""

    def spread(m: re.Match) -> bytes:
        hexes = m.group(1)
        parts = [hexes[i : i + _GID_HEX] for i in range(0, len(hexes), _GID_HEX)]
        return (
            b"[" + f" -{gap} ".encode().join(b"<" + p + b">" for p in parts) + b"] TJ"
        )

    for xref in page.get_contents():
        doc.update_stream(xref, _TJ.sub(spread, doc.xref_stream(xref)))


def _force_gid(doc: pymupdf.Document, page: pymupdf.Page, gid: int) -> None:
    """`[<...>] TJ` の全文字を GID `gid` に差し替える (記号フォントは cmap (3,0) しか無く、
    `insert_text` では目的の字形を選べないため)。"""
    hexes = b"%04x" % gid

    def replace(m: re.Match) -> bytes:
        count = len(m.group(1)) // _GID_HEX
        return b"[<" + hexes * count + b">] TJ"

    for xref in page.get_contents():
        doc.update_stream(xref, _TJ.sub(replace, doc.xref_stream(xref)))


def _identity_cid_map(doc: pymupdf.Document, desc: int, gids: list) -> None:
    """CID と GID が同じ値の `/CIDToGIDMap` をストリームで持たせる (中身は恒等でも形がストリーム)。"""
    count = max(gids) + 1
    data = b"".join(g.to_bytes(2, "big") for g in range(count))
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, data)
    doc.xref_set_key(desc, "CIDToGIDMap", f"{xref} 0 R")


def _rename(
    doc: pymupdf.Document, xref: int, desc: int, name: str, subset: bool
) -> None:
    prefix = doc.xref_get_key(xref, "BaseFont")[1].lstrip("/").split("+", 1)[0]
    full = f"/{prefix}+{name}" if subset else f"/{name}"
    descriptor = int(_REF.search(doc.xref_get_key(desc, "FontDescriptor")[1]).group(1))
    for obj, key in ((xref, "BaseFont"), (desc, "BaseFont"), (descriptor, "FontName")):
        doc.xref_set_key(obj, key, full)


def _write_raw_w(doc: pymupdf.Document, desc: int, w: str) -> bytes:
    if len(w) > _W_PLACEHOLDER_LEN:
        raise ValueError("w_override が長すぎる")
    xref = doc.get_new_xref()
    doc.update_object(xref, "[0 [" + " ".join(["0"] * (_W_PLACEHOLDER_LEN // 2)) + "]]")
    doc.xref_set_key(desc, "W", f"{xref} 0 R")
    data = doc.tobytes(garbage=0, deflate=False)
    m = re.search(rb"\n%d 0 obj\s*(.*?)\s*endobj" % xref, data, re.S)
    body = m.group(1)
    return data[: m.start(1)] + w.encode().ljust(len(body)) + data[m.end(1) :]


def broken_pdf(
    text: str,
    *,
    font: Path,
    subset: bool,
    vertical: bool = False,
    cid_map_stream: bool = False,
    ordering: str = "Identity",
    tj_gap: int = 0,
    base_name: str | None = None,
    w_override: str | None = None,
    gid: int | None = None,
) -> bytes:
    """`font` で `text` を 1 行書き、`/ToUnicode` を外した PDF のバイト列を返す。

    `subset=True` は `subset_fonts()` で埋め込みを縮める (このとき埋め込みフォントの cmap は
    消える)。`vertical` は `Encoding` を `/Identity-V` に、`ordering` は子孫フォントの
    `CIDSystemInfo` の `Ordering` を書き換える。`tj_gap > 0` は文字の間に字間を空ける。
    `base_name` は Type0・子孫・FontDescriptor の名前を置き換える (サブセットなら接頭辞は残す)。
    `w_override` は子孫の `/W` をその文字列 (形が崩れていてもよい) にする。
    `gid` は書いた文字をすべてその GID の字形に差し替える (`/W` もその GID だけになる)。
    """
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        _BROKEN_TEXT_AT,
        text,
        fontname="bf",
        fontfile=str(font),
        fontsize=_BROKEN_FONT_SIZE,
    )
    if gid is not None:
        _force_gid(doc, page, gid)
    if subset:
        doc.subset_fonts()
    xref = next(f[0] for f in page.get_fonts(full=True) if f[2] == "Type0")
    desc = _descendant(doc, xref)
    gids = _used_gids(doc, page)
    doc.xref_set_key(xref, "ToUnicode", "null")
    doc.xref_set_key(desc, "W", _used_widths(font, gids))
    if vertical:
        doc.xref_set_key(xref, "Encoding", "/Identity-V")
    if ordering != "Identity":
        doc.xref_set_key(desc, "CIDSystemInfo/Ordering", f"({ordering})")
    if cid_map_stream:
        _identity_cid_map(doc, desc, gids)
    if tj_gap:
        _spread_tj(doc, page, tj_gap)
    if base_name:
        _rename(doc, xref, desc, base_name, subset)
    if w_override is not None:
        data = _write_raw_w(doc, desc, w_override)
    else:
        data = doc.tobytes()
    doc.close()
    return data


# ---- 画面写真の撮影 (`docs/pdftosvg/_build/capture_screens.py`) も使うもの ----


def build_vector_pdf(path: Path, n_pages: int) -> Path:
    """文字 2 行・線・塗り矩形を持つページを `n_pages` 枚並べた PDF。"""
    doc = pymupdf.open()
    for _ in range(n_pages):
        page = doc.new_page(width=300, height=200)
        page.insert_text((50, 50), "Header A", fontsize=14, color=(0, 0, 0))
        page.insert_text((50, 80), "Value 123", fontsize=11, color=(0.2, 0.2, 0.8))
        page.draw_line((40, 100), (260, 100), color=(0, 0, 0), width=1.5)
        page.draw_rect(
            pymupdf.Rect(40, 120, 260, 170),
            color=(0, 0, 0),
            fill=(0.9, 0.9, 0.9),
            width=1,
        )
    doc.save(str(path))
    doc.close()
    return path


def build_stewardship_pdf(path):
    """実 PDF を模した合成 2 ページ。1 ページ目は図の無い見出し・本文のみ、2 ページ目に
    図 (見出し・本文・帯・曲線・ラベル・QR 枠) を置く。全ページ検出→自動移動を検証するため、
    図が「最初のページではない」構成にする。外部著作物は使わない。"""
    doc = pymupdf.open()

    page1 = doc.new_page(width=595, height=842)
    page1.insert_text((43, 150), "（2）運用経過", fontname="japan", fontsize=11)
    page1.insert_text(
        (43, 175),
        "当期のファンドは国内外の株式市場の上昇を背景に、基準価額は堅調に推移しました。",
        fontname="japan",
        fontsize=8,
    )

    page2 = doc.new_page(width=595, height=842)
    page2.insert_text(
        (43, 150), "（3）当社のスチュワードシップ活動", fontname="japan", fontsize=11
    )
    page2.insert_text(
        (43, 175),
        "当社は「責任ある機関投資家」として、エンゲージメント、議決権行使、投資の意思決定におけるESGの考慮を3つの柱として",
        fontname="japan",
        fontsize=8,
    )
    page2.draw_rect(pymupdf.Rect(113, 249, 483, 284), color=None, fill=(0, 0.62, 0.71))
    page2.insert_text(
        (224, 275),
        "投資リターンの最大化",
        fontname="japan",
        fontsize=13,
        color=(1, 1, 1),
    )
    shape = page2.new_shape()
    shape.draw_bezier((220, 330), (300, 300), (330, 480), (400, 490))
    shape.finish(color=(0.8, 0.2, 0.3), width=6)
    shape.commit()
    page2.insert_text(
        (85, 478),
        "エンゲージメント",
        fontname="japan",
        fontsize=9,
        color=(0.85, 0.55, 0.1),
    )
    page2.insert_text(
        (430, 354), "議決権行使", fontname="japan", fontsize=9, color=(0.2, 0.6, 0.3)
    )
    page2.insert_text(
        (104, 366),
        "におけるESGの考慮",
        fontname="japan",
        fontsize=9,
        color=(0.8, 0.2, 0.3),
    )
    page2.draw_rect(pymupdf.Rect(113, 526, 483, 596), color=None, fill=(0, 0.62, 0.71))
    page2.insert_text(
        (162, 574),
        "［フィデューシャリー・デューティーの実践］",
        fontname="japan",
        fontsize=9,
        color=(1, 1, 1),
    )
    page2.draw_rect(pymupdf.Rect(113, 600, 483, 650), color=(0, 0, 0), width=0.8)
    page2.insert_text(
        (190, 640),
        "https://www.smtam.jp/institutional/stewardship_initiatives/",
        fontsize=8,
    )
    page2.insert_text(
        (43, 700), "（4）自社ESGスコアについて", fontname="japan", fontsize=11
    )

    doc.save(str(path))
    doc.close()
    return path
