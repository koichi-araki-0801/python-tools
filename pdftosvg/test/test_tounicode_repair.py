"""ToUnicode の無い Type0 / Identity フォントを見分け、文字の戻し方 (GID → Unicode の表) を
決める `pdf_engine._page_repairs` のテスト。

PDF は `tounicode_pdfs.broken_pdf` で作り、システムのフォントの置き場は同梱フォントか一時
フォルダへ差し替える (Windows のフォントに頼らない)。
"""

from __future__ import annotations

import time
from pathlib import Path

import pymupdf
import pytest
from engine import pdf_engine, symbol_maps, sys_fonts
from export.svg_exporter import page_to_svg
from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from model import fonts as font_map
from model.document import Page
from model.elements import Rect, TextElement

from .tounicode_pdfs import SAMPLE_TEXT, broken_pdf

_FONTS = Path(__file__).resolve().parent.parent / "fonts"
_BIZ = _FONTS / "BIZUDPGothic-Regular.ttf"
_LONG_NAME = "TimesNewRomanPS-BoldItalicMT"
_WIN_NAME = (3, 1, 0x409)  # name 表の Windows / Unicode BMP / 英語


@pytest.fixture(autouse=True)
def _clean_cache():
    sys_fonts._reset()
    yield
    sys_fonts._reset()


def _use_dirs(monkeypatch, *dirs: Path) -> None:
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: list(dirs))


def _open(data: bytes):
    doc = pymupdf.open("pdf", data)
    return doc, doc[0]


def _repairs(page):
    """フォント名 → GID の表 (戻せないフォントは `None`)。書体の差し替えは別のテストで見る。"""
    found = pdf_engine._page_repairs(page, page.get_texttrace())
    return {name: (None if r is None else r.table) for name, r in found.items()}


def _span(page) -> dict:
    return page.get_text("rawdict")["blocks"][0]["lines"][0]["spans"][0]


def _restored(span: dict, table: dict) -> str:
    return "".join(chr(table.get(ord(c["c"]), ord(c["c"]))) for c in span["chars"])


def _temp_font(
    path: Path,
    text: str,
    *,
    scale: float = 1.0,
    ps_name: str | None = None,
    nudge: bool = False,
) -> Path:
    """同梱の BIZ UDPゴシックから `text` の字形だけを GID を保ったまま抜き出した一時フォント。

    `scale` は送り幅を何倍にするか、`ps_name` は名前表を置き換える PostScript 名。`nudge` は
    輪郭を持つ字形の先頭の点を 1 単位ずらす (送り幅はそのまま)。
    """
    font = TTFont(str(_BIZ))
    options = subset.Options()
    options.retain_gids = True
    options.name_IDs = ["*"]
    subsetter = subset.Subsetter(options)
    subsetter.populate(text=text)
    subsetter.subset(font)
    if scale != 1.0:
        metrics = font["hmtx"].metrics
        for name, (advance, lsb) in list(metrics.items()):
            metrics[name] = (round(advance * scale), lsb)
    if nudge:
        glyf = font["glyf"]
        for name in font.getGlyphOrder():
            glyph = glyf[name]
            if glyph.numberOfContours > 0:
                x, y = glyph.coordinates[0]
                glyph.coordinates[0] = (x + 1, y)
    if ps_name:
        names = font["name"]
        names.names = []
        for name_id, value in (
            (1, "Times New Roman"),
            (2, "Bold Italic"),
            (4, "Times New Roman Bold Italic"),
            (6, ps_name),
        ):
            names.setName(value, name_id, *_WIN_NAME)
    font.save(str(path))
    return path


def test_embedded_cmap_restores():
    _, page = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False))
    span = _span(page)
    assert span["chars"][0]["c"] != "T"  # 壊れている (GID がそのまま文字になる)
    table = _repairs(page)[span["font"]]
    assert table is not None
    assert _restored(span, table) == SAMPLE_TEXT


def test_system_font_restores(monkeypatch):
    _use_dirs(monkeypatch, _FONTS)
    _, page = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True))
    span = _span(page)
    table = _repairs(page)[span["font"]]
    assert table is not None
    assert _restored(span, table) == SAMPLE_TEXT


def test_width_mismatch_is_rejected(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    _temp_font(fonts / "wide.ttf", SAMPLE_TEXT, scale=1.1)
    _use_dirs(monkeypatch, fonts)
    _, page = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True))
    assert _repairs(page) == {_span(page)["font"]: None}


def test_few_distinct_widths_rejected(tmp_path, monkeypatch):
    # 幅の種類が少ないフォントは、幅が全部そろっても輪郭が違えば戻さない。
    text = "0123456789,."
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    _temp_font(fonts / "nudged.ttf", text, nudge=True)
    _use_dirs(monkeypatch, fonts)
    _, page = _open(broken_pdf(text, font=_BIZ, subset=True))
    assert _repairs(page) == {_span(page)["font"]: None}


def test_outline_match_accepts_one_glyph_font(monkeypatch):
    _use_dirs(monkeypatch, _FONTS)
    _, page = _open(broken_pdf("A", font=_BIZ, subset=True))
    span = _span(page)
    table = _repairs(page)[span["font"]]
    assert table is not None
    assert _restored(span, table) == "A"


def test_outline_mismatch_rejected(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    _temp_font(fonts / "nudged.ttf", "A", nudge=True)
    _use_dirs(monkeypatch, fonts)
    _, page = _open(broken_pdf("A", font=_BIZ, subset=True))
    assert _repairs(page) == {_span(page)["font"]: None}


_PRIVATE_BULLET = (
    0xF0B7  # 記号フォントの cmap (3,0) での Symbol の 0xB7 (箇条書きの黒丸)
)


_SYMBOL_NAMES = ("Symbol", "SymbolMT")  # (ファミリ名, PostScript 名)
_WINGDINGS_NAMES = ("Wingdings", "Wingdings-Regular")
_WINGDINGS_BULLET = 0xF09F  # Wingdings の 0x9F (U+2022)


def _symbol_font(
    path: Path, code: int = _PRIVATE_BULLET, naming: tuple = _SYMBOL_NAMES
) -> int:
    """BIZ の黒丸の字形を、cmap (3,0) の `code` にだけ置いた記号フォントの一時ファイル。GID を返す。

    `naming` は (ファミリ名, PostScript 名)。
    """
    font = TTFont(str(_BIZ))
    options = subset.Options()
    options.retain_gids = True
    options.name_IDs = ["*"]
    subsetter = subset.Subsetter(options)
    subsetter.populate(text="\N{BULLET}")
    subsetter.subset(font)
    glyph_name = font.getBestCmap()[0x2022]
    table = CmapSubtable.newSubtable(4)
    table.platformID, table.platEncID, table.language = 3, 0, 0
    table.cmap = {code: glyph_name}
    font["cmap"].tables = [table]
    names = font["name"]
    names.names = []
    family, ps_name = naming
    for name_id, value in ((1, family), (2, "Regular"), (4, family), (6, ps_name)):
        names.setName(value, name_id, *_WIN_NAME)
    font.save(str(path))
    return font.getGlyphID(glyph_name)


def test_symbol_bullet_restored(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    gid = _symbol_font(fonts / "symbol.ttf")
    _use_dirs(monkeypatch, fonts)
    data = broken_pdf(
        "x", font=fonts / "symbol.ttf", subset=False, gid=gid, base_name="SymbolMT"
    )
    _, page = _open(data)
    span = _span(page)
    table = _repairs(page)[span["font"]]
    assert table is not None
    assert _restored(span, table) == "\N{BULLET}"
    result = _extract(data)
    assert _texts(result) == ["\N{BULLET}"]
    assert result.unreadable_text is False


def test_symbol_code_not_in_chart_flagged(tmp_path, monkeypatch):
    # Symbol の 0x60 は値が私用領域なので対応表から外してある。戻さずに印を立てる。
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    gid = _symbol_font(fonts / "symbol.ttf", code=0xF060)
    _use_dirs(monkeypatch, fonts)
    data = broken_pdf(
        "x", font=fonts / "symbol.ttf", subset=False, gid=gid, base_name="SymbolMT"
    )
    result = _extract(data)
    assert _texts(result) == [chr(gid)]
    assert result.unreadable_text is True


def test_symbol_maps_have_no_pua():
    for chart in (symbol_maps.SYMBOL, symbol_maps.WINGDINGS):
        assert not [v for v in chart.values() if 0xE000 <= v <= 0xF8FF]
    assert len(symbol_maps.SYMBOL) == 160
    assert len(symbol_maps.WINGDINGS) == 222
    assert 0xFF not in symbol_maps.WINGDINGS  # Windows のロゴは Unicode に無い
    assert symbol_maps.SYMBOL[0xB7] == 0x2022
    assert symbol_maps.SYMBOL[0x6D] == 0x03BC
    assert symbol_maps.WINGDINGS[0x9F] == 0x2022


_SYMBOL_FAMILY = "Segoe UI Symbol"


@pytest.mark.parametrize("name", ["Wingdings", "Wingdings-Regular", "CambriaMath"])
def test_symbol_names_keep_default_family(name):
    # 名前だけでは書体を替えない (ToUnicode を持つ普通の PDF の出力を変えない)。
    default = font_map.map_font("NoSuchFont", "\N{BULLET}").family
    assert font_map.map_font(name, "\N{BULLET}").family == default


def _with_tounicode(base_name: str) -> bytes:
    """BIZ で書いた ToUnicode を持つ PDF の、フォントの名前だけを `base_name` に替えたもの。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 100), "x", fontname="bf", fontfile=str(_BIZ), fontsize=11)
    for xref in range(
        1, doc.xref_length()
    ):  # Type0・子孫・FontDescriptor の名前を替える
        for key in ("BaseFont", "FontName"):
            if doc.xref_get_key(xref, key)[0] == "name":
                doc.xref_set_key(xref, key, f"/{base_name}")
    return doc.tobytes()


@pytest.mark.parametrize("name", ["Wingdings-Regular", "CambriaMath"])
def test_plain_pdf_symbol_name_untouched(name):
    result = _extract(_with_tounicode(name))
    assert [e.font_family for e in _elements(result)] == [
        font_map.map_font("NoSuchFont", "x").family
    ]


def test_restored_wingdings_uses_symbol_family(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    path = fonts / "wingding.ttf"
    gid = _symbol_font(path, code=_WINGDINGS_BULLET, naming=_WINGDINGS_NAMES)
    _use_dirs(monkeypatch, fonts)
    data = broken_pdf(
        "x", font=path, subset=False, gid=gid, base_name="Wingdings-Regular"
    )
    result = _extract(data)
    assert [(e.text, e.font_family) for e in _elements(result)] == [
        ("\N{BULLET}", _SYMBOL_FAMILY)
    ]


def test_restored_symbol_uses_symbol_family(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    gid = _symbol_font(fonts / "symbol.ttf")
    _use_dirs(monkeypatch, fonts)
    data = broken_pdf(
        "x", font=fonts / "symbol.ttf", subset=False, gid=gid, base_name="SymbolMT"
    )
    assert [e.font_family for e in _elements(_extract(data))] == [_SYMBOL_FAMILY]


@pytest.mark.parametrize(
    "name, weight", [("CambriaMath", 400), ("CambriaMath,Bold", 700)]
)
def test_restored_math_uses_symbol_family(name, weight):
    # 埋め込みフォントの cmap で戻した場合も、名前が CambriaMath なら書体を替える。
    # 列の間の空白で 2 つに分けた span のどちらにも効かせる。
    text = "x          y"
    result = _extract(broken_pdf(text, font=_BIZ, subset=False, base_name=name))
    assert [(e.text, e.font_family, e.weight) for e in _elements(result)] == [
        ("x", _SYMBOL_FAMILY, weight),
        ("y", _SYMBOL_FAMILY, weight),
    ]


def test_export_non_bmp_symbol():
    page = Page(index=0, width_pt=200, height_pt=100)
    page.elements = [
        TextElement(
            bbox=Rect(10, 10, 20, 12),
            text="\U0001f78e",
            font_family="Segoe UI Symbol",
            origin_x=10,
            origin_y=20,
            z=0,
        ),
    ]
    assert "\U0001f78e" in page_to_svg(page)


@pytest.mark.parametrize("w", ["[3 [500 600", "[3 12 0 R]"])
def test_w_malformed_is_rejected(monkeypatch, w):
    _use_dirs(monkeypatch, _FONTS)
    _, page = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True, w_override=w))
    assert _repairs(page) == {_span(page)["font"]: None}


def test_adobe_japan1_untouched():
    _, page = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False, ordering="Japan1"))
    assert _repairs(page) == {}


def test_long_font_name_truncated(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    _temp_font(fonts / "times.ttf", SAMPLE_TEXT, ps_name=_LONG_NAME)
    _use_dirs(monkeypatch, fonts)
    _, page = _open(
        broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True, base_name=_LONG_NAME)
    )
    span = _span(page)
    assert (
        _LONG_NAME.startswith(span["font"]) and span["font"] != _LONG_NAME
    )  # 切られている
    table = _repairs(page)[span["font"]]
    assert table is not None
    assert _restored(span, table) == SAMPLE_TEXT

    # どのフォントにも結び付けられない名前は、戻さずに `None` (印を立てる側) にする。
    traces = [dict(t, font="NoSuchFont-Regular") for t in page.get_texttrace()]
    assert pdf_engine._page_repairs(page, traces) == {"NoSuchFont-Regular": None}


def test_w_huge_range_is_rejected(monkeypatch):
    _use_dirs(monkeypatch, _FONTS)
    _, page = _open(
        broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True, w_override="[0 2147483647 500]")
    )
    started = time.perf_counter()
    result = _repairs(page)
    assert time.perf_counter() - started < 1.0
    assert result == {_span(page)["font"]: None}


@pytest.mark.parametrize(
    "item, count, rejected",
    [
        (
            " 0 []",
            pdf_engine._MAX_W_ENTRIES + 1,
            True,
        ),  # 空の配列も 1 件と数えて上限で止まる
        (" 0 [1]", 40_000, False),  # 上限の内側の大きい明示配列は読み切る
    ],
)
def test_large_w_arrays_are_fast(item, count, rejected):
    text = "[" + item * count + "]"
    started = time.perf_counter()
    result = pdf_engine._parse_w(text)
    assert time.perf_counter() - started < 1.0
    assert (result is None) == rejected


def test_cid_to_gid_stream_rejected():
    _, page = _open(
        broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False, cid_map_stream=True)
    )
    assert _repairs(page) == {_span(page)["font"]: None}


def test_font_with_tounicode_untouched():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (50, 100), SAMPLE_TEXT, fontname="bf", fontfile=str(_BIZ), fontsize=11
    )
    _, page = _open(doc.tobytes())
    assert _repairs(page) == {}


def _extract(data: bytes):
    _, page = _open(data)
    return pdf_engine._extract_page(page, 0)


def _elements(page) -> list:
    return [e for e in page.elements if isinstance(e, TextElement)]


def _texts(page) -> list:
    return [e.text for e in _elements(page)]


def test_extract_restores_text(monkeypatch):
    _use_dirs(monkeypatch, _FONTS)
    page = _extract(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True))
    assert "".join(_texts(page)) == SAMPLE_TEXT
    assert page.unreadable_text is False
    # 記号のフォントでないので、書体は名前どおり (戻さない場合と同じ) にする。
    family = font_map.map_font("BIZUDPGothic", SAMPLE_TEXT).family
    assert {e.font_family for e in _elements(page)} == {family}


@pytest.mark.parametrize("target", ["_page_font_names", "_broken_gids"])
def test_repair_failure_keeps_text(monkeypatch, target):
    # 復元の途中で落ちても、ページは白紙にせず文字を元のまま出し、印を立てる。
    def _fail(*args):
        raise RuntimeError("復元の失敗")

    data = broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False)
    raw = "".join(c["c"] for c in _span(_open(data)[1])["chars"])
    monkeypatch.setattr(pdf_engine, target, _fail)
    page = _extract(data)
    assert "".join(_texts(page)) == "".join(
        ch for ch in raw if not _dropped_by_sanitize(ch)
    )
    assert page.unreadable_text is True


def test_restored_spaces_split_columns():
    text = "5,624,978          -          5,624,978"
    page = _extract(broken_pdf(text, font=_BIZ, subset=False))
    assert _texts(page) == ["5,624,978", "-", "5,624,978"]


def test_mixed_fonts_only_broken_restored(monkeypatch):
    _use_dirs(monkeypatch, _FONTS)
    doc, page = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True))
    page.insert_text((50, 200), "Plain Helvetica line", fontname="helv", fontsize=11)
    result = pdf_engine._extract_page(_open(doc.tobytes())[1], 0)
    assert sorted(_texts(result)) == sorted([SAMPLE_TEXT, "Plain Helvetica line"])
    assert result.unreadable_text is False


def test_unrestorable_sets_flag(monkeypatch):
    _use_dirs(monkeypatch)
    data = broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=True)
    raw = "".join(c["c"] for c in _span(_open(data)[1])["chars"])
    page = _extract(data)
    assert "".join(_texts(page)) == "".join(
        ch for ch in raw if not _dropped_by_sanitize(ch)
    )
    assert page.unreadable_text is True


def _dropped_by_sanitize(ch: str) -> bool:
    return not ch.isprintable() and not ch.isspace()


def test_identity_v_is_handled():
    page = _extract(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False, vertical=True))
    assert "".join(_texts(page)).replace(" ", "") == SAMPLE_TEXT.replace(" ", "")
    assert page.unreadable_text is False


def test_synthetic_space_kept():
    page = _extract(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False, tj_gap=300))
    joined = "".join(_texts(page))
    assert "=" not in joined
    assert joined.replace(" ", "") == SAMPLE_TEXT.replace(" ", "")
    assert page.unreadable_text is False


def test_unknown_gid_left_as_is(monkeypatch):
    _, probe = _open(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False))
    font = _span(probe)["font"]
    table = dict(_repairs(probe)[font])
    first_gid = ord(_span(probe)["chars"][0]["c"])
    del table[first_gid]
    repair = pdf_engine._Repair(table, None)
    monkeypatch.setattr(
        pdf_engine, "_page_repairs", lambda page, traces: {font: repair}
    )
    page = _extract(broken_pdf(SAMPLE_TEXT, font=_BIZ, subset=False))
    assert "".join(_texts(page)).endswith(SAMPLE_TEXT[1:])
    assert page.unreadable_text is True
