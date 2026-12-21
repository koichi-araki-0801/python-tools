"""手で直した置換文字 (``TextElement.manual_style``) の SVG 書き出し。

書体・太さ・大きさは ``model/text_style.py`` の「描く値」を通して出す。手の値の無い要素の
出力は従来と変わらない。
"""

from __future__ import annotations

import re

from export import svg_exporter
from export.svg_exporter import page_to_svg
from model.document import Page
from model.elements import DictMatch, ManualStyle, Rect, TextElement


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
