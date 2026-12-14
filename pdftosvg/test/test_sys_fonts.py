"""`engine.sys_fonts` (システムのフォントと GID の表) のテスト。フォントは fontTools で作る。"""
import io
import time
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from engine import sys_fonts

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
    assert not sys_fonts.outlines_match(_to_bytes(font), "BombFont", [font.getGlyphID("c0")])
    assert time.perf_counter() - started < 1.0
