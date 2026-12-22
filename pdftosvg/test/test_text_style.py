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
from model.text_wrap import element_layout, element_overflow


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


def test_draw_weight_capped_for_no_bold_hand_font():
    """手の書体が太字の無い書体なら、描く太さを 400 に抑える (手の値は書き換えない)。"""
    assert draw_weight(_el(manual_style=ManualStyle("MS Mincho", None, None))) == 400
    el = _el(manual_style=ManualStyle("MS Mincho", None, 700))
    assert draw_weight(el) == 400
    assert el.manual_style.weight == 700
    assert draw_weight(_el(manual_style=ManualStyle("Meiryo", None, None))) == 700
    assert draw_weight(_el(weight=300, manual_style=ManualStyle("MS Mincho"))) == 300


def test_draw_weight_keeps_no_bold_original():
    """「元のフォント」は元の PDF の見た目なので、元の書体が太字の無い書体でも抑えない。"""
    el = _el(font_family="MS Gothic", weight=700, manual_style=ManualStyle())
    assert draw_weight(el) == 700


def test_edit_target():
    assert is_edit_target(_el(dict_match=DictMatch("a", "b"))) is True
    assert is_edit_target(_el(manual_cover=True)) is True
    assert is_edit_target(_el()) is True  # 置換していない元の文字も直せる
    assert is_edit_target(_el(invisible=True)) is False  # 透明な OCR 文字は直せない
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
    # 元の文字は、書体や太さだけなら未編集の描き方のまま。大きさを決めたら編集済み
    el.manual_style = ManualStyle(family="Meiryo", weight=700)
    assert is_drawn_edited(el) is False
    el.manual_style = ManualStyle(size=9.0)
    assert is_drawn_edited(el) is True
    same = _el(text="x", original_text="x", dict_match=DictMatch("x", "x"))
    same.manual_style = ManualStyle()
    assert is_drawn_edited(same) is True
    el2 = _el(text="y", original_text="x")
    assert is_drawn_edited(el2) is True


def test_allows_bold():
    assert allows_bold(_el(font_family="MS Gothic"), None) is False
    assert allows_bold(_el(font_family="Arial"), None) is True
    assert allows_bold(_el(font_family="MS Gothic"), "Meiryo") is True
    el = _el(font_family="Arial", manual_style=ManualStyle(family="MS Mincho"))
    assert allows_bold(el, None) is False


def _wrapped(text, box_w, n=2, fs=9.0, size=None):
    # 折返し連結の置換済み要素 (test_wrap_fit.py と同じ形)
    return TextElement(
        bbox=Rect(100, 50, box_w, 22),
        text=text,
        original_text="x",
        font_size=fs,
        wrap_align="right",
        line_pitch=11.0,
        wrap_first_baseline=61.0,
        wrap_line_count=n,
        origin_y=72.0,
        manual_style=None if size is None else ManualStyle(size=size),
    )


def test_fixed_size_disables_shrink():
    # 自動では縮めて 2 行に収める語。固定すると縮めず行が増える
    assert element_layout(_wrapped("純資産比率（％）", 29.0))[1] < 9.0
    el = _wrapped("純資産比率（％）", 29.0, size=9.0)
    lines, size = element_layout(el)
    assert size == el.font_size
    assert len(lines) > el.wrap_line_count


def test_fixed_size_overflow_uses_fixed():
    assert element_overflow(_wrapped("純資産比率（％）", 29.0)) is None
    el = _wrapped("純資産比率（％）", 29.0, size=9.0)
    assert element_overflow(el) == "height_overflow"


def test_fixed_size_single_line():
    el = _el(text="基準価額", dict_match=DictMatch("a", "b"))
    el.manual_style = ManualStyle(size=6.0)
    assert element_layout(el) == ([el.text], 6.0)


def test_fixed_size_keeps_word_breaks():
    el = _wrapped("基準価額インデックス", 60.0, fs=10.0, size=10.0)
    assert element_layout(el)[0] == ["基準価額", "インデックス"]
    assert element_layout(_wrapped("基準価額インデックス", 60.0, fs=10.0))[0] == [
        "基準価額",
        "インデックス",
    ]
