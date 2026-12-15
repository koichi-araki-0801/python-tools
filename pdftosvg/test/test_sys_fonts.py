"""`engine.sys_fonts` (システムのフォントと GID の表) のテスト。フォントは fontTools で作る。"""

import io
import struct
import time
from pathlib import Path

import pytest
from engine import sys_fonts
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection
from fontTools.ttLib.tables import _c_m_a_p
from fontTools.ttLib.tables.DefaultTable import DefaultTable

_BUNDLED = Path(__file__).resolve().parent.parent / "fonts"
_UPEM = 2000


@pytest.fixture(autouse=True)
def _clean_cache():
    sys_fonts._reset()
    yield
    sys_fonts._reset()


def _build_font(cmap, advances=None, ps_name="TestFont"):
    """glyph 名 `.notdef` / `g1`.. を持つ最小の TrueType。`cmap` は {コード: glyph 名}。"""
    names = [".notdef"] + sorted(set(cmap.values()))
    fb = FontBuilder(_UPEM, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({c: n for c, n in cmap.items()})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 100))
    pen.lineTo((100, 100))
    pen.closePath()
    glyph = pen.glyph()
    fb.setupGlyf({n: glyph for n in names})
    adv = advances or {}
    fb.setupHorizontalMetrics({n: (adv.get(n, 1000), 0) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular", "psName": ps_name})
    fb.setupOS2()
    fb.setupPost()
    return fb.font


def _to_bytes(font):
    buf = io.BytesIO()
    font.save(buf)
    return buf.getvalue()


def test_find_system_by_postscript_name(monkeypatch):
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [_BUNDLED])
    table = sys_fonts.find_system("ABCDEF+BIZUDPGothic")
    assert table is not None
    assert ord("A") in table.to_unicode.values()


def test_missing_dirs_give_empty_index(monkeypatch):
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [])
    assert sys_fonts.find_system("Arial") is None


def test_reverse_prefers_ascii():
    font = _build_font({0x20: "space", 0xA0: "space"})
    table = sys_fonts.table_from_bytes(_to_bytes(font))
    gid = font.getGlyphID("space")
    assert table.to_unicode[gid] == 0x20


def test_reverse_skips_unusable_chars():
    font = _build_font({0xA0: "nbsp", 0xE000: "pua", 0x3042: "a"})
    table = sys_fonts.table_from_bytes(_to_bytes(font))
    assert font.getGlyphID("nbsp") not in table.to_unicode
    assert font.getGlyphID("pua") not in table.to_unicode
    assert table.to_unicode[font.getGlyphID("a")] == 0x3042


def test_table_from_bytes_without_cmap():
    font = _build_font({0x41: "A"})
    del font["cmap"]
    table = sys_fonts.table_from_bytes(_to_bytes(font))
    assert table is not None
    assert table.to_unicode == {}
    assert table.widths


def test_widths_in_1000_units():
    font = _build_font({0x41: "A"}, advances={"A": 700})
    table = sys_fonts.table_from_bytes(_to_bytes(font))
    assert table.widths[font.getGlyphID("A")] == pytest.approx(700 * 1000 / _UPEM)


def test_garbage_font_bytes_give_none(monkeypatch):
    assert sys_fonts.table_from_bytes(b"\x00\x01\x02garbage" * 50) is None
    monkeypatch.setattr(sys_fonts, "_MAX_FONT_BYTES", 10)
    assert sys_fonts.table_from_bytes(b"x" * 11) is None


def test_cmap_entry_cap(monkeypatch):
    cmap = {0x4E00 + i: f"g{i}" for i in range(20)}
    font = _build_font(cmap)
    monkeypatch.setattr(sys_fonts, "_MAX_CMAP_ENTRIES", 5)
    table = sys_fonts.table_from_bytes(_to_bytes(font))
    assert table is not None
    assert len(table.to_unicode) <= 5


def test_symbol_codes_kept():
    font = _build_font({0x41: "A"})
    # (3,0) だけの cmap にする
    from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

    sub = CmapSubtable.newSubtable(4)
    sub.platformID, sub.platEncID, sub.language = 3, 0, 0
    sub.cmap = {0xF0B7: "A"}
    font["cmap"].tables = [sub]
    table = sys_fonts.table_from_bytes(_to_bytes(font))
    assert table.symbol_codes == {font.getGlyphID("A"): 0xB7}
    assert table.to_unicode == {}


def test_ps_name_and_keys():
    font = _build_font({0x41: "A"}, ps_name="TestFont-Regular")
    assert sys_fonts.table_from_bytes(_to_bytes(font)).ps_name == "TestFont-Regular"
    keys = sys_fonts._font_keys("ABCDEF+TimesNewRomanPS-BoldItalicMT")
    assert "timesnewromanps-bolditalicmt".replace("-", "") in keys
    assert "timesnewromanpsbolditalic" in keys  # 末尾 mt を落とした形


def _write_font(directory, file_name, ps_name):
    font = _build_font({0x41: "A"}, ps_name=ps_name)
    font.save(str(directory / file_name))


def test_find_system_truncated_name(tmp_path, monkeypatch):
    _write_font(tmp_path, "a.ttf", "TimesNewRomanPS-BoldItalicMT")
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    truncated = "ABCDEF+TimesNewRomanPS-BoldItalicMT"[:31]
    assert len(truncated) == 31
    assert sys_fonts.find_system(truncated) is not None


def test_truncated_name_ambiguous_gives_none(tmp_path, monkeypatch):
    _write_font(tmp_path, "a.ttf", "TimesNewRomanPS-BoldItalicMT")
    _write_font(tmp_path, "b.ttf", "TimesNewRomanPS-BoldItalicXX")
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    truncated = "ABCDEF+TimesNewRomanPS-BoldItalicMT"[:31]
    assert sys_fonts.find_system(truncated) is None


_CHAIN_DEPTH = 20  # 部品の上限 (8 段) を大きく超える深さ


def _chain_font(ps_name):
    """`c0` が `c1` を 2 回、`c1` が `c2` を 2 回、... と部品を深く参照するフォント。

    上限なしに展開すると 2 の 20 乗個の部品を辿ることになる。
    """
    names = [".notdef"] + [f"c{i}" for i in range(_CHAIN_DEPTH + 1)]
    fb = FontBuilder(_UPEM, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({0x41: "c0"})
    glyphs = {}
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 100))
    pen.lineTo((100, 100))
    pen.closePath()
    # `glyph()` はペンを空に戻すので、1 回で受けた字形を両方に使う (末端が空だと比べる字形が
    # 無くなり、上限が無くても偽になってしまう)。
    leaf = pen.glyph()
    glyphs[".notdef"] = leaf
    glyphs[f"c{_CHAIN_DEPTH}"] = leaf
    for i in range(_CHAIN_DEPTH):
        pen = TTGlyphPen(set(names))  # 部品の名前が在るかだけを見る
        pen.addComponent(f"c{i + 1}", (1, 0, 0, 1, 0, 0))
        pen.addComponent(f"c{i + 1}", (1, 0, 0, 1, 10, 0))
        glyphs[f"c{i}"] = pen.glyph()
    # 外接矩形の計算も部品を全部辿るので、固定の値を置いて計算させない。
    for glyph in glyphs.values():
        glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax = 0, 0, 100, 100
    fb.setupGlyf(glyphs, calcGlyphBounds=False)
    fb.setupHorizontalMetrics({n: (1000, 0) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular", "psName": ps_name})
    fb.setupOS2()
    fb.setupPost()
    fb.font.recalcBBoxes = False
    return fb.font


def test_outlines_match_same_font(tmp_path, monkeypatch):
    font = _build_font({0x41: "A"}, ps_name="OutlineFont")
    font.save(str(tmp_path / "a.ttf"))
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    data = _to_bytes(font)
    gid = font.getGlyphID("A")
    assert sys_fonts.outlines_match(data, "OutlineFont", [gid])
    assert not sys_fonts.outlines_match(data, "OutlineFont", [999])  # 比べる字形が無い
    assert not sys_fonts.outlines_match(data, "NoSuchFont", [gid])
    monkeypatch.setattr(sys_fonts, "_MAX_GLYPH_POINTS", 2)  # 3 点の字形が上限を超える
    assert not sys_fonts.outlines_match(data, "OutlineFont", [gid])


def test_outline_bomb_is_rejected(tmp_path, monkeypatch):
    font = _chain_font("BombFont")
    font.save(str(tmp_path / "bomb.ttf"))
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    started = time.perf_counter()
    assert not sys_fonts.outlines_match(
        _to_bytes(font), "BombFont", [font.getGlyphID("c0")]
    )
    assert time.perf_counter() - started < 1.0


def test_pick_char_skips_noncharacters():
    # サロゲート・U+FDD0 から U+FDEF・各面の末尾 2 字は文字ではないので選ばない。
    for code in (0xD800, 0xDFFF, 0xFDD0, 0xFDEF, 0xFFFE, 0xFFFF, 0x1FFFE, 0x10FFFF):
        assert sys_fonts._pick_char([code]) is None
    assert sys_fonts._pick_char([0xD800, 0x3042]) == 0x3042


def test_find_system_in_collection(tmp_path, monkeypatch):
    first = _build_font({0x41: "A"}, ps_name="FirstFont")
    second = _build_font({0x42: "B"}, ps_name="SecondFont")
    collection = TTCollection()
    collection.fonts = [first, second]
    collection.save(str(tmp_path / "pair.ttc"))
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    table = sys_fonts.find_system("SecondFont")
    assert table is not None
    assert table.ps_name == "SecondFont"
    assert list(table.to_unicode.values()) == [0x42]


# ── cmap を展開させる前に件数を数える ──
_CMAP_RECORD = (3, 10)  # Windows / Unicode 全面


def _cmap_header(records: int) -> bytes:
    return struct.pack(">HH", 0, records)


def _group_subtable(fmt: int, groups: list) -> bytes:
    """format 12 / 13 の副表。`groups` は (先頭, 末尾, GID) の並び。"""
    body = b"".join(struct.pack(">LLL", *g) for g in groups)
    return struct.pack(">HHLLL", fmt, 0, 16 + len(body), 0, len(groups)) + body


def _format4_subtable(segments: list) -> bytes:
    """format 4 の副表。`segments` は (先頭, 末尾) の並び (末尾に 0xFFFF の区切りを足す)。"""
    segments = list(segments) + [(0xFFFF, 0xFFFF)]
    count = len(segments)
    ends = b"".join(struct.pack(">H", e) for _, e in segments)
    starts = b"".join(struct.pack(">H", s) for s, _ in segments)
    deltas = b"".join(struct.pack(">h", 1) for _ in segments)
    offsets = b"\x00\x00" * count
    body = ends + b"\x00\x00" + starts + deltas + offsets
    head = struct.pack(">HHHHHHH", 4, 14 + len(body), 0, count * 2, 0, 0, 0)
    return head + body


def _raw_cmap(subtable: bytes, records: int = 1) -> bytes:
    """`records` 個の項目が同じ 1 つの副表を指す cmap。"""
    offset = 4 + 8 * records
    directory = b"".join(
        struct.pack(">HHL", *_CMAP_RECORD, offset) for _ in range(records)
    )
    return _cmap_header(records) + directory + subtable


def _font_with_raw_cmap(raw: bytes) -> bytes:
    font = _build_font({0x41: "A"})
    table = DefaultTable("cmap")
    table.data = raw
    font["cmap"] = table
    return _to_bytes(font)


@pytest.mark.parametrize(
    "raw",
    [
        _raw_cmap(_group_subtable(12, [(0x20, 0x10FFFF, 1)])),
        _raw_cmap(_group_subtable(12, [(0x20, 0x10FFFF, 1)]), records=2),
        _raw_cmap(_group_subtable(13, [(0x20, 0xFFFFFFFF, 1)])),
        _raw_cmap(_format4_subtable([(0x0000, 0xFFFE), (0x0000, 0xFFFE)])),
    ],
    ids=["format12", "shared", "format13", "format4"],
)
def test_huge_cmap_not_expanded(monkeypatch, raw):
    calls = []

    def _refuse(self, data, ttFont):
        calls.append(self.format)
        raise AssertionError("cmap を展開した")

    for cls in (_c_m_a_p.cmap_format_4, _c_m_a_p.cmap_format_12_or_13):
        monkeypatch.setattr(cls, "decompile", _refuse)
    table = sys_fonts.table_from_bytes(_font_with_raw_cmap(raw))
    assert calls == []
    assert table is not None
    assert table.to_unicode == {} and table.symbol_codes == {}
    assert table.widths


def _stacked_cmap(subtable: bytes, count: int) -> bytes:
    """同じ中身の副表を、別々の位置に `count` 個並べた cmap。"""
    offset = 4 + 8 * count
    directory = b"".join(
        struct.pack(">HHL", *_CMAP_RECORD, offset + i * len(subtable))
        for i in range(count)
    )
    return _cmap_header(count) + directory + subtable * count


_ONE_CHAR_GROUPS = [
    (0x4E00 + i, 0x4E00 + i, 1) for i in range(sys_fonts._MAX_CMAP_ENTRIES)
]


@pytest.mark.parametrize(
    "raw",
    [
        # 副表の数が上限を超える (1 つずつは小さい)。
        _stacked_cmap(
            _group_subtable(12, [(0x41, 0x41, 1)]), sys_fonts._MAX_CMAP_SUBTABLES + 1
        ),
        # 1 つずつは上限ちょうどで、数えた字数の合計が予算を超える。
        _stacked_cmap(_group_subtable(12, _ONE_CHAR_GROUPS), 5),
    ],
    ids=["subtables", "scan_budget"],
)
def test_stacked_cmap_rejected_fast(monkeypatch, raw):
    calls = []

    def _refuse(self, data, ttFont):
        calls.append(self.format)
        raise AssertionError("cmap を展開した")

    for cls in (_c_m_a_p.cmap_format_4, _c_m_a_p.cmap_format_12_or_13):
        monkeypatch.setattr(cls, "decompile", _refuse)
    data = _font_with_raw_cmap(raw)
    started = time.perf_counter()
    table = sys_fonts.table_from_bytes(data)
    assert time.perf_counter() - started < 1.0
    assert calls == []
    assert table is not None and table.to_unicode == {}
