"""`export.pdf_fonts` (PDF 書き出しの書体の選び方と埋め込むバイト列) のテスト。

システムのフォントは fontTools で作った合成フォントを `tmp_path` に置いて差し替える。
同梱の可変フォントのインスタンス化は 1 回 10 秒ほどかかるので、太さ 700 を 1 回だけ作る。
"""

import io

import pytest
from engine import sys_fonts
from export import pdf_fonts
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from model.pdf_ops import FontFace

_UPEM = 2000
_FS_TYPE_RESTRICTED = 0x0002
_LATIN = " abcdefghijklmnopqrstuvwxyz"


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    sys_fonts._reset()
    pdf_fonts._reset()
    yield
    sys_fonts._reset()
    pdf_fonts._reset()


def _build_font(family, style, chars, *, fs_type=0, weight=400, advance=1000):
    """`chars` の字を持つ最小の TrueType。名前は「family style」で引ける形にする。"""
    names = [".notdef"] + [f"g{ord(c):04X}" for c in chars]
    fb = FontBuilder(_UPEM, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord(c): f"g{ord(c):04X}" for c in chars})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 100))
    pen.lineTo((100, 100))
    pen.closePath()
    glyph = pen.glyph()
    fb.setupGlyf({n: glyph for n in names})
    fb.setupHorizontalMetrics({n: (advance, 0) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable(
        {
            "familyName": family,
            "styleName": style,
            "fullName": f"{family} {style}",
            "psName": f"{family.replace(' ', '')}-{style.replace(' ', '')}",
        }
    )
    fb.setupOS2(fsType=fs_type, usWeightClass=weight)
    fb.setupPost()
    return fb.font


def _save(font, path):
    font.save(str(path))
    return str(path)


def _runs(family, text, weight=400, italic=False):
    return [
        (s, face.path) for s, face in pdf_fonts.pick_runs(family, weight, italic, text)
    ]


def test_mixed_line_splits_into_runs(tmp_path):
    foo = _save(_build_font("Foo", "Regular", _LATIN), tmp_path / "foo.ttf")
    runs = pdf_fonts.pick_runs("Foo", 400, False, "ab あい c")
    assert [s for s, _ in runs] == ["ab ", "あい", " c"]
    assert runs[0][1].path == foo
    assert runs[2][1] == runs[0][1]
    assert runs[1][1].path.endswith("BIZUDPGothic-Regular.ttf")


def test_bold_and_italic_names(tmp_path):
    reg = _save(_build_font("Foo", "Regular", _LATIN), tmp_path / "foo.ttf")
    bold = _save(_build_font("Foo", "Bold", _LATIN, weight=700), tmp_path / "foob.ttf")
    ital = _save(_build_font("Foo", "Italic", _LATIN), tmp_path / "fooi.ttf")
    both = _save(
        _build_font("Foo", "Bold Italic", _LATIN, weight=700), tmp_path / "foobi.ttf"
    )
    assert _runs("Foo", "ab") == [("ab", reg)]
    assert _runs("Foo", "ab", weight=700) == [("ab", bold)]
    assert _runs("Foo", "ab", italic=True) == [("ab", ital)]
    assert _runs("Foo", "ab", weight=700, italic=True) == [("ab", both)]
    face = pdf_fonts.pick_runs("Foo", 700, True, "a")[0][1]
    assert (face.weight, face.italic) == (700, True)


def test_demibold_name_and_regular_fallback(tmp_path):
    demi = _save(
        _build_font("Baz", "Demibold", _LATIN, weight=600), tmp_path / "bazdb.ttf"
    )
    reg = _save(_build_font("Bar", "Regular", _LATIN), tmp_path / "bar.ttf")
    assert _runs("Baz", "ab", weight=600) == [("ab", demi)]
    assert _runs("Bar", "ab", weight=700) == [("ab", reg)]


def test_bundled_static_weight_bucket():
    runs = pdf_fonts.pick_runs("BIZ UDPGothic", 600, False, "あ")
    assert runs[0][1].path.endswith("BIZUDPGothic-Bold.ttf")
    assert runs[0][1].weight == 700
    assert not runs[0][1].variable


def test_skips_font_without_char(tmp_path):
    _save(_build_font("Foo", "Regular", "ab"), tmp_path / "foo.ttf")
    runs = pdf_fonts.pick_runs("Foo", 400, False, "az")
    assert [s for s, _ in runs] == ["a", "z"]
    assert runs[1][1].path.endswith("BIZUDPGothic-Regular.ttf")


def test_skips_restricted_embedding(tmp_path, monkeypatch):
    path = _save(
        _build_font("Locked", "Regular", _LATIN, fs_type=_FS_TYPE_RESTRICTED),
        tmp_path / "locked.ttf",
    )
    monkeypatch.setattr(sys_fonts, "find_font_file", lambda name: (path, 0))
    runs = pdf_fonts.pick_runs("Locked", 400, False, "ab")
    assert runs[0][1].path.endswith("BIZUDPGothic-Regular.ttf")


def test_symbols_only_do_not_raise():
    text = "★☆→\U0001f600"
    runs = pdf_fonts.pick_runs("Arial", 400, False, text)
    assert "".join(s for s, _ in runs) == text
    assert pdf_fonts.pick_runs("Arial", 400, False, "") == []


def test_serif_generic_falls_back_to_noto_serif():
    runs = pdf_fonts.pick_runs("Times New Roman", 400, False, "\U0001f600")
    assert runs[0][1].path.endswith("NotoSerifJP-VF.ttf")
    assert runs[0][1].variable


def test_find_font_file_returns_path_and_index(tmp_path):
    path = _save(_build_font("Foo", "Regular", _LATIN), tmp_path / "foo.ttf")
    assert sys_fonts.find_font_file("Foo") == (path, 0)
    assert sys_fonts.find_font_file("Nothing Here") is None


def test_ttc_member_is_extracted(tmp_path):
    coll = TTCollection()
    coll.fonts = [_build_font(f"Col{i}", "Regular", _LATIN) for i in range(3)]
    path = str(tmp_path / "col.ttc")
    coll.save(path)
    face = pdf_fonts.pick_runs("Col2", 400, False, "a")[0][1]
    assert (face.path, face.index) == (path, 2)
    data = pdf_fonts.font_bytes(face)
    assert TTFont(io.BytesIO(data))["name"].getDebugName(6) == "Col2-Regular"
    assert pdf_fonts.font_bytes(face) is data


def test_face_metrics(tmp_path):
    _save(_build_font("Foo", "Regular", _LATIN, advance=1000), tmp_path / "foo.ttf")
    face = pdf_fonts.pick_runs("Foo", 400, False, "a")[0][1]
    assert isinstance(face, FontFace)
    assert pdf_fonts.advance(face, "abc") == pytest.approx(1.5)
    assert face.ascender == pytest.approx(0.4)
    assert face.descender == pytest.approx(-0.1)


@pytest.fixture(scope="module")
def bold_serif():
    """同梱の可変フォントの太さ 700 の書体と、そのインスタンスのバイト列 (1 回だけ作る)。"""
    face = pdf_fonts.pick_runs("Noto Serif JP", 700, False, "漢")[0][1]
    return face, pdf_fonts.font_bytes(face)


def test_variable_instance_weight(bold_serif):
    face, data = bold_serif
    assert face.variable and face.weight == 700
    font = TTFont(io.BytesIO(data))
    assert font["OS/2"].usWeightClass == 700
    assert "fvar" not in font
    assert pdf_fonts.font_bytes(face) is data
    light = FontFace(face.path, face.index, 200, False, True, 0.0, 0.0)
    assert pdf_fonts.advance(face, "A") > pdf_fonts.advance(light, "A")
