"""行分割の純粋関数 (model.text_wrap) のユニットテスト。Qt 不要。"""
from model.text_wrap import LINE_PITCH_RATIO, normalize_newlines, wrap_lines


def test_normalize_crlf_and_blank_lines():
    assert normalize_newlines("\r\nA\r\n\r\n\r\nB\n") == "A\n\nB"


def test_normalize_newlines_only_whitespace():
    assert normalize_newlines(" \n \n") == ""


def test_wrap_explicit_newline_without_auto():
    assert wrap_lines("売上\n総利益", 10, 5, auto=False) == ["売上", "総利益"]


def test_wrap_cjk_by_char():
    assert wrap_lines("営業外収益合計", 10, 30, auto=True) == ["営業外", "収益合", "計"]


def test_wrap_line_start_kinsoku_pulls_back():
    assert wrap_lines("あいう。え", 10, 30, auto=True) == ["あいう。", "え"]


def test_wrap_line_end_kinsoku_pushes_forward():
    assert wrap_lines("あい（う）", 10, 30, auto=True) == ["あい", "（う）"]


def test_wrap_latin_by_space():
    assert wrap_lines("Net operating income", 10, 60, auto=True) == ["Net", "operating", "income"]


def test_wrap_long_latin_word_by_char():
    assert wrap_lines("abcdefghij", 10, 20, auto=True) == ["abcd", "efgh", "ij"]


def test_wrap_zero_width_box_one_char_per_line():
    assert wrap_lines("あい", 10, 0, auto=True) == ["あ", "い"]


def test_wrap_fits_returns_single_line():
    assert wrap_lines("売上高", 10, 100, auto=True) == ["売上高"]


def test_wrap_empty_text_is_single_empty_line():
    assert wrap_lines("", 10, 30, auto=True) == [""]


def test_line_pitch_ratio_is_one_point_two():
    assert LINE_PITCH_RATIO == 1.2
