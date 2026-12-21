"""手で直した置換文字 (``TextElement.manual_style``) の SVG 書き出し。

書体・太さ・大きさは ``model/text_style.py`` の「描く値」を通して出す。手の値の無い要素の
出力は従来と変わらない。
"""

from __future__ import annotations

import re

import pytest
from engine import sys_fonts
from export import pdf_fonts, pdf_layout, svg_exporter
from export.svg_exporter import page_to_svg
from model.document import Page
from model.elements import DictMatch, ManualStyle, Rect, TextElement
from model.text_wrap import element_layout


def _replaced(**kw):
    base = dict(
        bbox=Rect(50, 88, 200, 12),
        text="置換語",
        original_text="Qty",
        font_family="Arial",
        font_size=12.0,
        origin_x=50,
        origin_y=100,
        dict_match=DictMatch(source="Qty", target="置換語"),
    )
    base.update(kw)
    return TextElement(**base)


def _page_svg(*els):
    pg = Page(index=0, width_pt=300.0, height_pt=200.0)
    pg.elements.extend(els)
    return page_to_svg(pg)


def _text_tag(svg):
    m = re.search(r"<text [^>]*>", svg)
    assert m is not None
    return m.group(0)


def _attr_of(tag, name):
    # font-family は値に二重引用符を含むので単引用符で囲まれる
    m = re.search(rf""" {name}=(?:"([^"]*)"|'([^']*)')""", tag)
    return (m.group(1) or m.group(2)) if m else None


def test_svg_uses_manual_family():
    el = _replaced(manual_style=ManualStyle(family="MS Mincho"))
    tag = _text_tag(svg_exporter._text_to_svg(el))
    assert _attr_of(tag, "font-family").startswith('"MS Mincho"')


def test_svg_uses_manual_weight():
    el = _replaced(manual_style=ManualStyle(family="BIZ UDPGothic", weight=700))
    svg = _page_svg(el)
    assert 'font-weight="700"' in _text_tag(svg)
    faces = re.findall(r"@font-face\{[^}]*\}", svg)
    assert any(
        'font-family:"BIZ UDPGothic"' in f and "font-weight:600 1000" in f
        for f in faces
    )


def test_svg_manual_size_single_line():
    el = _replaced(manual_style=ManualStyle(size=6.0))
    tag = _text_tag(svg_exporter._text_to_svg(el))
    assert _attr_of(tag, "font-size") == "6"


def test_svg_text_only_edit_keeps_font():
    plain = _text_tag(svg_exporter._text_to_svg(_replaced()))
    edited = _text_tag(svg_exporter._text_to_svg(_replaced(manual_style=ManualStyle())))
    for name in ("font-family", "font-size", "font-weight"):
        assert _attr_of(edited, name) == _attr_of(plain, name)


def test_svg_unedited_with_manual_style_draws_as_edited():
    # 文言が元のままでも手の値があれば編集済みの描き方 (箱の縦中央) にする
    el = _replaced(
        text="Qty", original_text="Qty", manual_style=ManualStyle(family="Meiryo")
    )
    tag = _text_tag(svg_exporter._text_to_svg(el))
    assert 'dominant-baseline="central"' in tag
    assert _attr_of(tag, "font-family").startswith('"Meiryo"')


def test_svg_single_line_fixed_fits():
    # 元の 12pt では幅 30 を超える (左端 + textLength)。6pt に固定すると収まって中央据え
    narrow = dict(bbox=Rect(50, 88, 30, 12), text="置換語句")
    over = _text_tag(svg_exporter._text_to_svg(_replaced(**narrow)))
    assert "textLength" in over and "text-anchor" not in over
    el = _replaced(**narrow, manual_style=ManualStyle(size=6.0))
    tag = _text_tag(svg_exporter._text_to_svg(el))
    assert "textLength" not in tag
    assert 'text-anchor="middle"' in tag


def test_line_ys_scales_recorded_pitch_with_fixed_size():
    # 折返し連結の行間は記録した line_pitch を固定した大きさの比で縮める
    base = dict(wrap_align="left", line_pitch=14.4, wrap_line_count=3)
    ys, _ = svg_exporter._line_ys(_replaced(**base), 2)
    assert abs((ys[1] - ys[0]) - 14.4) < 1e-9
    el = _replaced(**base, manual_style=ManualStyle(size=6.0))
    ys, _ = svg_exporter._line_ys(el, 2)
    assert abs((ys[1] - ys[0]) - 7.2) < 1e-9


def test_line_ys_pitch_without_record_uses_fixed_size():
    el = _replaced(manual_cover=True, manual_style=ManualStyle(size=6.0))
    ys, _ = svg_exporter._line_ys(el, 2)
    plain, _ = svg_exporter._line_ys(_replaced(manual_cover=True), 2)
    assert ys[1] - ys[0] < plain[1] - plain[0]


def test_svg_unchanged_without_manual_style():
    # 手の値が None の要素は ManualStyle 導入前と同じ出力 (属性で突き合わせ)
    svg = _page_svg(_replaced())
    tag = _text_tag(svg)
    assert _attr_of(tag, "font-size") == "12"
    assert _attr_of(tag, "font-weight") is None


# ---- PDF の書き出し (SVG と同じ枝・大きさ・位置・書体の鎖) ----


@pytest.fixture
def _no_sys_fonts(monkeypatch, tmp_path):
    """システムのフォントを空のフォルダに差し替え、同梱フォントだけで書体を決める。"""
    monkeypatch.setattr(sys_fonts, "_font_dirs", lambda: [tmp_path])
    sys_fonts._reset()
    pdf_fonts._reset()
    yield
    sys_fonts._reset()
    pdf_fonts._reset()


def _pdf_ops(el):
    pg = Page(index=0, width_pt=300.0, height_pt=200.0)
    pg.elements.append(el)
    return pdf_layout.page_to_pdf_spec(pg).ops


_SVG_TOL = 1e-3  # SVG の数値は小数 3 桁に丸めて出る


def _op_width(op):
    return sum(face.advance(t) for t, face in op.runs) * op.size


def _mid(op):
    face = op.runs[0][1]
    return (face.ascender + face.descender) / 2 * op.size


def _tspans(svg):
    pairs = re.findall(r'<tspan x="([^"]*)" y="([^"]*)"', svg)
    return [(float(x), float(y)) for x, y in pairs]


def _rotate_of(svg):
    m = re.search(r'transform="rotate\(([^)]*)\)"', svg)
    return tuple(float(v) for v in m.group(1).split())


def _wrapped_fixed(**kw):
    base = dict(
        bbox=Rect(100, 50, 29.0, 22),
        text="純資産比率（％）",
        original_text="x",
        font_size=9.0,
        wrap_align="right",
        line_pitch=11.0,
        wrap_first_baseline=61.0,
        wrap_line_count=2,
        origin_x=100,
        origin_y=72.0,
        manual_style=ManualStyle(size=7.0),
    )
    base.update(kw)
    return _replaced(**base)


def _assert_lines_match(el):
    lines, size = element_layout(svg_exporter._local_copy(el))
    assert len(lines) > 1 and size == 7.0
    svg = svg_exporter._text_to_svg(el)
    spans = _tspans(svg)
    ops = _pdf_ops(el)
    assert ["".join(t for t, _ in op.runs) for op in ops] == lines
    assert len(spans) == len(ops)
    for op, (x, y) in zip(ops, spans):
        assert op.size == 7.0
        assert op.y == pytest.approx(y, abs=_SVG_TOL)
        # 右揃え (text-anchor="end"): 行の右端が tspan の x
        assert op.x + _op_width(op) * op.scale_x == pytest.approx(x, abs=_SVG_TOL)
    return svg, ops


def test_pdf_matches_svg_with_manual_size(_no_sys_fonts):
    _assert_lines_match(_wrapped_fixed())


def test_pdf_matches_svg_rotated_manual_size(_no_sys_fonts):
    el = _wrapped_fixed(bbox=Rect(100, 50, 22, 29.0), rotation=90)
    svg, ops = _assert_lines_match(el)
    for op in ops:
        assert (op.rotation, *op.pivot) == pytest.approx(_rotate_of(svg), abs=_SVG_TOL)


def test_pdf_uses_manual_family_first(_no_sys_fonts):
    el = _replaced(
        text="A置換",
        font_family="Times New Roman",
        manual_style=ManualStyle(family="BIZ UDPGothic"),
    )
    (op,) = _pdf_ops(el)
    assert [t for t, _ in op.runs] == ["A置換"]
    assert op.runs[0][1].path.endswith("BIZUDPGothic-Regular.ttf")


def test_no_bold_hand_font_draws_regular_in_svg_and_pdf(_no_sys_fonts):
    """太字の元の文字を太字の無い書体へ替えたら、SVG も PDF も細字で描く。"""
    el = _replaced(text="A置換", weight=700, manual_style=ManualStyle("MS Mincho"))
    assert _attr_of(_text_tag(svg_exporter._text_to_svg(el)), "font-weight") is None
    (op,) = _pdf_ops(el)
    assert all("Bold" not in face.path for _, face in op.runs)
    bold = _replaced(text="A置換", weight=700, manual_style=ManualStyle("Meiryo"))
    (op,) = _pdf_ops(bold)
    assert any("Bold" in face.path for _, face in op.runs)


def _assert_single_matches(el):
    svg = svg_exporter._text_to_svg(el)
    tag = _text_tag(svg)
    assert 'dominant-baseline="central"' in tag
    (op,) = _pdf_ops(el)
    assert op.size == float(_attr_of(tag, "font-size"))
    x, y = float(_attr_of(tag, "x")), float(_attr_of(tag, "y"))
    if 'text-anchor="middle"' in tag:
        assert op.scale_x == 1.0
        assert op.x == pytest.approx(x - _op_width(op) / 2, abs=_SVG_TOL)
    else:
        assert op.x == pytest.approx(x, abs=_SVG_TOL)
        stretch = float(_attr_of(tag, "textLength"))
        assert _op_width(op) * op.scale_x == pytest.approx(stretch, abs=_SVG_TOL)
    assert op.y == pytest.approx(y + _mid(op), abs=_SVG_TOL)
    return svg, op


def test_pdf_matches_svg_text_only_edit(_no_sys_fonts):
    same = dict(text="Qty", original_text="Qty", manual_style=ManualStyle())
    _assert_single_matches(_replaced(**same))
    el = _replaced(**same, bbox=Rect(100, 20, 12, 100), rotation=90)
    svg, op = _assert_single_matches(el)
    assert (op.rotation, *op.pivot) == pytest.approx(_rotate_of(svg), abs=_SVG_TOL)


def test_pdf_matches_svg_single_line_fixed(_no_sys_fonts):
    narrow = dict(bbox=Rect(50, 88, 30, 12), text="置換語句")
    el = _replaced(**narrow, manual_style=ManualStyle(size=6.0))
    _svg, op = _assert_single_matches(el)
    assert op.scale_x == 1.0
