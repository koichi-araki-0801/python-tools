"""行分割の純粋関数 (model.text_wrap) のユニットテスト。Qt 不要。"""
from model.elements import Rect, TextElement
from model.text_wrap import element_lines, normalize_newlines, wrap_lines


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


def _el(text, w, **kw):
    return TextElement(bbox=Rect(0, 0, w, 10), text=text, font_size=10, **kw)


def test_element_lines_single_line_word_splits_only_on_newline():
    """1 行の語の置換は自動で折らず、改行の指定でだけ分ける。"""
    assert element_lines(_el("営業外収益合計", 30)) == ["営業外収益合計"]
    assert element_lines(_el("売上\n総利益", 30)) == ["売上", "総利益"]


def test_element_lines_wrap_group_and_cover_auto_wrap():
    """折返し連結の置換と手動の上書きは枠の幅で自動に折る。"""
    assert element_lines(_el("営業外収益合計", 30, wrap_align="left")) == ["営業外", "収益合", "計"]
    assert element_lines(_el("営業外収益合計", 30, manual_cover=True)) == ["営業外", "収益合", "計"]


def test_element_lines_within_overflow_tolerance_is_not_wrapped():
    """幅超過の警告に掛からない段 (許容倍率の内側) は折らない (従来の 1 行出力を保つ)。"""
    # 推定幅 30 (全角 3 字) は枠 29 を超えるが 29 * 1.05 = 30.45 以内。
    assert wrap_lines("売上高", 10, 29, auto=True) == ["売上", "高"]
    assert element_lines(_el("売上高", 29, wrap_align="left")) == ["売上高"]
