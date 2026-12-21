"""手で決めた文字の書体・大きさと、描く値の関数 (model.text_style) のテスト。Qt 不要。"""

from model.elements import DictMatch, ManualStyle, Rect, TextElement
from model.fonts import EDIT_FONTS, edit_font
from model.text_style import (
    allows_bold,
    draw_family,
    draw_pitch,
    draw_size,
    draw_weight,
    fixed_size,
    is_drawn_edited,
    is_edit_target,
    is_hand_edited,
)


def _el(**kw) -> TextElement:
    base = dict(
        bbox=Rect(0, 0, 50, 12),
        text="あ",
        font_family="Arial",
        font_size=10.0,
        weight=700,
    )
    base.update(kw)
    return TextElement(**base)


def test_draw_values_default_to_element():
    el = _el()
    assert draw_family(el) == el.font_family
    assert draw_weight(el) == el.weight
    assert fixed_size(el) is None
    assert draw_size(el) == el.font_size
    assert is_hand_edited(el) is False


def test_draw_values_use_manual_style():
    el = _el(manual_style=ManualStyle("MS Gothic", 9.0, 400))
    assert draw_family(el) == "MS Gothic"
    assert draw_size(el) == 9.0
    assert fixed_size(el) == 9.0
    assert draw_weight(el) == 400


def test_text_only_edit_is_hand_edited():
    el = _el(manual_style=ManualStyle())
    assert is_hand_edited(el) is True
    assert draw_family(el) == "Arial"
    assert draw_size(el) == 10.0
    assert draw_weight(el) == 700


def test_edit_target():
    assert is_edit_target(_el(dict_match=DictMatch("a", "b"))) is True
    assert is_edit_target(_el(manual_cover=True)) is True
    assert is_edit_target(_el()) is False
    assert is_edit_target(_el(dict_match=DictMatch("a", "b"), deleted=True)) is False


def test_edit_fonts_table():
    assert [(f.family, f.has_bold) for f in EDIT_FONTS] == [
        ("BIZ UDPGothic", True),
        ("Noto Serif JP", True),
        ("MS Gothic", False),
        ("MS PGothic", False),
        ("MS Mincho", False),
        ("MS PMincho", False),
        ("Meiryo", True),
        ("Yu Gothic", True),
        ("Yu Mincho", False),
    ]
    assert edit_font("Meiryo").label == "メイリオ"
    assert edit_font("Arial") is None


def test_draw_pitch_scales():
    el = _el(line_pitch=12.0, font_size=10.0)
    assert draw_pitch(el) == 12.0
    el.manual_style = ManualStyle(size=10.0)
    assert draw_pitch(el) == 12.0
    el.manual_style = ManualStyle(size=5.0)
    assert draw_pitch(el) == 6.0
    assert draw_pitch(_el()) is None


def test_drawn_edited():
    el = _el(text="x", original_text="x")
    assert is_drawn_edited(el) is False
    el.manual_style = ManualStyle()
    assert is_drawn_edited(el) is True
    el2 = _el(text="y", original_text="x")
    assert is_drawn_edited(el2) is True


def test_allows_bold():
    assert allows_bold(_el(font_family="MS Gothic"), None) is False
    assert allows_bold(_el(font_family="Arial"), None) is True
    assert allows_bold(_el(font_family="MS Gothic"), "Meiryo") is True
    el = _el(font_family="Arial", manual_style=ManualStyle(family="MS Mincho"))
    assert allows_bold(el, None) is False
