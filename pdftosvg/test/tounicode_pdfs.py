"""ToUnicode を持たない Type0 / Identity フォントの合成 PDF を作るテスト用ヘルパ。

conftest.py に置かない理由は `rotation_pdfs.py` と同じ (テストから import するため)。
`insert_text` でフォントを埋め込んでから `/ToUnicode` を外すと、MuPDF は文字を引けず
グリフ番号 (GID) をそのまま文字として返す。Word が書き出す壊れた PDF と同じ形に寄せるため、
`/W` は既定で使った GID だけに絞り直す。
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf
from fontTools.ttLib import TTFont

SAMPLE_TEXT = "The Portfolio was managed in-line with 2025 objectives"
_FONT_SIZE = 11
_TEXT_AT = (50.0, 100.0)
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
        _TEXT_AT, text, fontname="bf", fontfile=str(font), fontsize=_FONT_SIZE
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
