"""行分割の純粋関数 (model.text_wrap) のユニットテスト。Qt 不要。"""

import pytest
from model.elements import Rect, TextElement
from model.text_wrap import (
    _join_runs,
    _tokenize,
    element_lines,
    normalize_newlines,
    overflow_kind,
    target_overflow,
    wrap_lines,
)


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


def test_wrap_keeps_fullwidth_paren_unit():
    # 「時価（US＄）」が括弧の途中で折れない (p269 の不具合と同じ形)
    assert wrap_lines("時価（US＄）", 9.0, 40.0, auto=True) == ["時価", "（US＄）"]


def test_wrap_keeps_ascii_paren_unit():
    # (US$) の推定幅は 22.5pt
    assert wrap_lines("時価(US$)", 9.0, 23.0, auto=True) == ["時価", "(US$)"]


def test_unclosed_paren_falls_back():
    # 閉じが無いと今までどおり 1 文字単位
    assert wrap_lines("時価（US", 9.0, 30.0, auto=True) == ["時価", "（US"]


def test_paren_with_space_is_not_grouped_latin():
    # 空白を含む括弧書きは今までどおり空白で折る
    assert wrap_lines("(see section three for details)", 9, 60, auto=True) == [
        "(see section",
        "three for",
        "details)",
    ]


def test_paren_with_space_is_not_grouped_cjk():
    assert wrap_lines("決算（連結 単体 合算 注記）", 9, 40, auto=True) == [
        "決算（連",
        "結 単体",
        "合算 注",
        "記）",
    ]


def test_wrap_keeps_nested_paren_unit():
    assert wrap_lines("時価（（US）＄）", 9.0, 50.0, auto=True) == [
        "時価",
        "（（US）＄）",
    ]


def test_wrap_latin_by_space():
    assert wrap_lines("Net operating income", 10, 60, auto=True) == [
        "Net",
        "operating",
        "income",
    ]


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
    assert element_lines(_el("営業外収益合計", 30, wrap_align="left")) == [
        "営業外",
        "収益合",
        "計",
    ]
    assert element_lines(_el("営業外収益合計", 30, manual_cover=True)) == [
        "営業外",
        "収益合",
        "計",
    ]


def test_element_lines_within_overflow_tolerance_is_not_wrapped():
    """幅超過の警告に掛からない段 (許容倍率の内側) は折らない (従来の 1 行出力を保つ)。"""
    # 推定幅 30 (全角 3 字) は枠 29 を超えるが 29 * 1.05 = 30.45 以内。
    assert wrap_lines("売上高", 10, 29, auto=True) == ["売上", "高"]
    assert element_lines(_el("売上高", 29, wrap_align="left")) == ["売上高"]


def test_overflow_kind_height_wins():
    # 3 行 * 12 = 36 > 24 * 1.05。2 行目は幅も超えるが、高さを優先する。
    lines = ["あ", "あいうえおかきくけこ", "い"]
    assert overflow_kind(lines, 12, 20, 24, 12) == "height_overflow"


def test_overflow_kind_width_per_line():
    # 改行を含む全体を 1 行として測らず、行ごとに測る。1 行目は狭い。
    assert (
        overflow_kind(["あ", "あいうえおかきくけこ"], 12, 40, 100, 12)
        == "width_overflow"
    )


def test_overflow_kind_none():
    assert overflow_kind(["あ", "い"], 12, 40, 100, 12) is None
    # 1 行は高さを判定しない。
    assert overflow_kind(["あ"], 12, 40, 1, 12) is None


def test_overflow_kind_same_line_count_is_not_height_overflow():
    # 2 行の折返し (行間 14.4・合成枠の高さ 26.4)。同じ 2 行なら下揃えで収まる。
    assert overflow_kind(["あ", "い"], 12, 40, 26.4, 14.4, max_lines=2) is None


def test_overflow_kind_more_lines_than_original():
    assert (
        overflow_kind(["あ", "い", "う"], 12, 40, 26.4, 14.4, max_lines=2)
        == "height_overflow"
    )


def test_single_line_word_with_newline_is_height_overflow():
    box = Rect(0, 0, 40, 12)
    assert (
        target_overflow("A" + "\n" + "B", 12, box, None, auto=False, max_lines=1)
        == "height_overflow"
    )
    assert target_overflow("AB", 12, box, None, auto=False, max_lines=1) is None


# 語の単位を保つ折り方の連なり。漢字の連なりとカタカナの連なりは境目で分かれる。
# ヶ・ヵ は漢字側。々・ー・ヽ・ヾ・ｰ は直前の字の連なりに付く (先頭なら 々 は漢字、
# ほかはカタカナ)。
@pytest.mark.parametrize(
    ("text", "runs"),
    [
        (
            "為替ヘッジ付き外国債券インデックスファンド",
            ["為替", "ヘッジ", "付", "き", "外国債券", "インデックスファンド"],
        ),
        ("省エネ", ["省", "エネ"]),
        ("ウラン鉱", ["ウラン", "鉱"]),
        ("ｲﾝﾃﾞｯｸｽ債券", ["ｲﾝﾃﾞｯｸｽ", "債券"]),
        ("3ヶ月", ["3", "ヶ月"]),
        ("数ヵ月先", ["数ヵ月先"]),
        ("関ケ原", ["関", "ケ", "原"]),
        ("佐々木", ["佐々木"]),
        ("スーパー", ["スーパー"]),
        ("コヽロ", ["コヽロ"]),
        ("ミスヾ", ["ミスヾ"]),
        ("ヾカ", ["ヾカ"]),
        ("漢ーカ", ["漢ー", "カ"]),
        ("カ々漢", ["カ々", "漢"]),
        ("日本ｰ米国", ["日本ｰ米国"]),
        ("ーカタ", ["ーカタ"]),
        ("々々", ["々々"]),
        ("々カ", ["々", "カ"]),
    ],
)
def test_join_runs_splits_kanji_and_katakana(text, runs):
    assert _join_runs(_tokenize(text)) == runs
