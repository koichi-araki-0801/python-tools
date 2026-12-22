"""文字の折り方と縮め方 (`model/text_wrap.py`)、手で決めた書体・大きさ (`model/text_style.py`)。"""

import pytest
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
from model.text_wrap import (
    FIT_MIN_SCALE,
    FIT_STEP,
    _join_runs,
    _tokenize,
    _Wrapper,
    element_layout,
    element_lines,
    element_overflow,
    normalize_newlines,
    overflow_kind,
    target_overflow,
)

from .builders import wrapped

# ---- 行の折り方 ----


@pytest.mark.parametrize(
    "text, expected", [("\r\nA\r\n\r\n\r\nB\n", "A\n\nB"), (" \n \n", "")]
)
def test_normalize_newlines(text, expected):
    assert normalize_newlines(text) == expected


@pytest.mark.parametrize(
    "text, size, width, lines",
    [
        ("", 10, 30, [""]),
        ("売上高", 10, 100, ["売上高"]),
        ("営業外収益合計", 10, 30, ["営業外", "収益合", "計"]),
        ("売上高", 10, 29, ["売上", "高"]),
        ("あい", 10, 0, ["あ", "い"]),  # 幅 0 でも 1 字ずつ進む
        # 禁則: 行頭に来る「。」は前の行へ、行末に来る「（」は次の行へ
        ("あいう。え", 10, 30, ["あいう。", "え"]),
        ("あい（う）", 10, 30, ["あい", "（う）"]),
        # 括弧のまとまりの途中では折らない
        ("時価（US＄）", 9, 40, ["時価", "（US＄）"]),
        ("時価(US$)", 9, 23, ["時価", "(US$)"]),
        ("時価（（US）＄）", 9, 50, ["時価", "（（US）＄）"]),
        # 閉じの無い括弧と、空白を含む括弧書きは、まとまりとみなさない
        ("時価（US", 9, 30, ["時価", "（US"]),
        (
            "(see section three for details)",
            9,
            60,
            ["(see section", "three for", "details)"],
        ),
        (
            "決算（連結 単体 合算 注記）",
            9,
            40,
            ["決算（連", "結 単体", "合算 注", "記）"],
        ),
        # 欧文は空白で折り、長い 1 語は字で折る
        ("Net operating income", 10, 60, ["Net", "operating", "income"]),
        ("abcdefghij", 10, 20, ["abcd", "efgh", "ij"]),
    ],
)
def test_wrap(text, size, width, lines):
    assert _Wrapper(size, width).run(text) == lines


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
        ("가나", ["가", "나"]),  # 漢字でもカタカナでもない字はまとめない
    ],
)
def test_join_runs_splits_kanji_and_katakana(text, runs):
    assert _join_runs(_tokenize(text)) == runs


@pytest.mark.parametrize(
    "text, width, kw, lines",
    [
        # 1 行の語の置換は自動で折らず、改行の指定でだけ分ける
        ("営業外収益合計", 30, {}, ["営業外収益合計"]),
        ("売上\n総利益", 5, {}, ["売上", "総利益"]),
        # 折返し連結の置換と手動の上書きは、箱の幅で折る
        ("営業外収益合計", 30, {"wrap_align": "left"}, ["営業外", "収益合", "計"]),
        ("営業外収益合計", 30, {"manual_cover": True}, ["営業外", "収益合", "計"]),
        # 推定幅 30 は箱 29 を超えるが、許容倍率 (1.05) の内側なら折らない
        ("売上高", 29, {"wrap_align": "left"}, ["売上高"]),
    ],
)
def test_element_lines(text, width, kw, lines):
    el = TextElement(bbox=Rect(0, 0, width, 10), text=text, font_size=10, **kw)
    assert element_lines(el) == lines


# ---- 箱からのあふれ ----

_WIDE = "あいうえおかきくけこ"  # 12pt で幅 120


@pytest.mark.parametrize(
    "lines, w, h, pitch, max_lines, expected",
    [
        (["あ", _WIDE, "い"], 20, 24, 12, None, "height_overflow"),  # 幅より高さが先
        (["あ", _WIDE], 40, 100, 12, None, "width_overflow"),  # 幅は行ごとに測る
        (["あ", "い"], 40, 100, 12, None, None),
        (["あ"], 40, 1, 12, None, None),  # 1 行は高さを見ない
        # 元の行数が分かるときは、高さではなく行数で決める
        (["あ", "い"], 40, 26.4, 14.4, 2, None),
        (["あ", "い", "う"], 40, 26.4, 14.4, 2, "height_overflow"),
    ],
)
def test_overflow_kind(lines, w, h, pitch, max_lines, expected):
    assert overflow_kind(lines, 12, w, h, pitch, max_lines) == expected


@pytest.mark.parametrize("text, expected", [("A\nB", "height_overflow"), ("AB", None)])
def test_newline_in_single_line_word_overflows(text, expected):
    box = Rect(0, 0, 40, 12)
    assert target_overflow(text, 12, box, None, auto=False, max_lines=1) == expected


def test_rotated_word_is_measured_in_the_unrotated_box():
    # 3 文字 (約 36pt) は縦長の箱の幅 16.5 には収まらないが、回転前の幅 98.7 には収まる
    el = TextElement(
        bbox=Rect(100, 601.3, 16.5, 98.7), text="置換語", font_size=12, rotation=90
    )
    assert element_overflow(el) is None


# ---- 折り返した語を元の行数に収める ----

_SHRUNK = None  # 元より小さく、下限以上で、FIT_STEP 刻みの大きさ
_FIXED_9, _FIXED_10 = ManualStyle(size=9.0), ManualStyle(size=10.0)


@pytest.mark.parametrize(
    "text, width, font_size, style, lines, size",
    [
        ("満期日", 40.0, 9.0, None, ["満期日"], 9.0),
        # 3 行になる語は、語の単位を保って 2 行に収まるまで縮める
        ("純資産比率（％）", 29.0, 9.0, None, ["純資産比率", "（％）"], _SHRUNK),
        ("純資産比率(%)", 29.0, 9.0, None, ["純資産比率", "(%)"], _SHRUNK),
        # 2 行に収まるなら、語が割れていても縮めない
        ("純資産比率（％）", 36.5, 9.0, None, ["純資産比", "率（％）"], 9.0),
        ("営業外収益合計", 40.0, 10.0, None, ["営業外収", "益合計"], 10.0),
        # 元の大きさのまま、漢字とカタカナの境目・中黒の後ろで折り直す
        (
            "為替ヘッジ付き外国債券インデックスファンド",
            100.0,
            9.0,
            None,
            ["為替ヘッジ付き外国債券", "インデックスファンド"],
            9.0,
        ),
        (
            "外国債券インデックスファンド",
            90.0,
            9.0,
            None,
            ["外国債券", "インデックスファンド"],
            9.0,
        ),
        ("売上高・営業利益", 45.0, 10.0, None, ["売上高・", "営業利益"], 10.0),
        (
            "基準価額インデックス",
            60.0,
            10.0,
            None,
            ["基準価額", "インデックス"],
            10.0,
        ),
        (
            "基準価額インデックス",
            60.0,
            10.0,
            _FIXED_10,
            ["基準価額", "インデックス"],
            10.0,
        ),
    ],
)
def test_fit_to_line_count(text, width, font_size, style, lines, size):
    el = wrapped(text, width, font_size=font_size, manual_style=style)
    got_lines, got = element_layout(el)
    assert got_lines == lines
    if size is _SHRUNK:
        steps = (1 - got / font_size) / FIT_STEP
        assert font_size * FIT_MIN_SCALE <= got < font_size
        assert abs(steps - round(steps)) < 1e-6
        assert element_overflow(el) is None
    else:
        assert got == size


@pytest.mark.parametrize(
    "text, width, style",
    [
        ("非常に長い置換語" * 6, 20.0, None),  # 下限まで縮めても収まらない
        ("A\nB\nC", 40.0, None),  # 改行の指定だけで元の行数を超える
        ("純資産比率（％）", 29.0, _FIXED_9),  # 手で決めた大きさは縮めない
    ],
)
def test_too_many_lines_keep_size_and_overflow(text, width, style):
    el = wrapped(text, width, manual_style=style)
    lines, size = element_layout(el)
    assert size == 9.0 and len(lines) > el.wrap_line_count
    assert element_overflow(el) == "height_overflow"


# ---- 手で決めた書体・大きさ・太さ ----


def _el(**kw) -> TextElement:
    base = dict(
        bbox=Rect(0, 0, 50, 12),
        text="あ",
        font_family="Arial",
        font_size=10.0,
        weight=700,
    )
    return TextElement(**{**base, **kw})


@pytest.mark.parametrize(
    "style, family, size, weight, fixed",
    [
        (None, "Arial", 10.0, 700, None),
        (ManualStyle(), "Arial", 10.0, 700, None),  # 文言だけを直した
        (ManualStyle("MS Gothic", 9.0, 400), "MS Gothic", 9.0, 400, 9.0),
    ],
)
def test_drawn_values(style, family, size, weight, fixed):
    el = _el(manual_style=style)
    drawn = (draw_family(el), draw_size(el), draw_weight(el), fixed_size(el))
    assert drawn == (family, size, weight, fixed)
    assert is_hand_edited(el) is (style is not None)


@pytest.mark.parametrize(
    "kw, weight",
    [
        # 手の書体に太字が無ければ、描く太さを 400 に抑える
        (dict(manual_style=ManualStyle("MS Mincho")), 400),
        (dict(manual_style=ManualStyle("MS Mincho", None, 700)), 400),
        (dict(weight=300, manual_style=ManualStyle("MS Mincho")), 300),
        (dict(manual_style=ManualStyle("Meiryo")), 700),
        # 「元のフォント」は元の PDF の見た目なので抑えない
        (dict(font_family="MS Gothic", manual_style=ManualStyle()), 700),
    ],
)
def test_drawn_weight(kw, weight):
    assert draw_weight(_el(**kw)) == weight


def test_fixed_size_of_single_line_word():
    el = _el(text="基準価額", manual_style=ManualStyle(size=6.0))
    assert element_layout(el) == (["基準価額"], 6.0)


@pytest.mark.parametrize(
    "pitch, size, expected",
    [(12.0, None, 12.0), (12.0, 10.0, 12.0), (12.0, 5.0, 6.0), (None, None, None)],
)
def test_draw_pitch_follows_the_fixed_size(pitch, size, expected):
    el = _el(line_pitch=pitch, manual_style=ManualStyle(size=size))
    assert draw_pitch(el) == expected


@pytest.mark.parametrize(
    "kw, expected",
    [
        (dict(dict_match=DictMatch("a", "b")), True),
        (dict(manual_cover=True), True),
        ({}, True),  # 置換していない元の文字も直せる
        (dict(invisible=True), False),  # 透明な OCR 文字は直せない
        (dict(dict_match=DictMatch("a", "b"), deleted=True), False),
    ],
)
def test_edit_target(kw, expected):
    assert is_edit_target(_el(**kw)) is expected


@pytest.mark.parametrize(
    "kw, expected",
    [
        ({}, False),
        # 書体や太さだけなら未編集の描き方のまま。大きさを決めたら編集済み
        (dict(manual_style=ManualStyle(family="Meiryo", weight=700)), False),
        (dict(manual_style=ManualStyle(size=9.0)), True),
        (dict(dict_match=DictMatch("x", "x"), manual_style=ManualStyle()), True),
        (dict(text="y"), True),
    ],
)
def test_drawn_edited(kw, expected):
    assert is_drawn_edited(_el(**{"text": "x", "original_text": "x", **kw})) is expected


def test_edit_fonts():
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
    assert allows_bold("MS Gothic") is False
    assert allows_bold("Arial") is True  # 一覧に無い書体は抑えない
