"""PDF の書体名から表示する書体を決める (`model/fonts.py`) と、書体の埋め込み (`export/font_embed.py`)。"""

from io import BytesIO

import config
import pytest
from export import font_embed
from fontTools.ttLib import TTFont
from model import fonts
from model.fonts import MappedFont, estimate_text_width, is_width_overflow, map_font

from .builders import text


@pytest.mark.parametrize(
    "s, size, width", [("品番", 12.0, 24.0), ("AB", 12.0, 12.0), ("A品", 10.0, 15.0)]
)
def test_estimate_text_width(s, size, width):
    assert estimate_text_width(s, size) == width


@pytest.mark.parametrize(
    "box_w, expected",
    [(20.0, True), (22.8, True), (22.9, False), (40.0, False), (0.0, False)],
)
def test_width_overflow_allows_five_percent(box_w, expected):
    # 推定幅は 24pt。幅の分からない箱 (0) は警告しない
    assert is_width_overflow("品番", 12.0, box_w) is expected


_GOTHIC, _MINCHO = "BIZ UDPGothic", "Noto Serif JP"
_TIMES = "Times New Roman"


@pytest.mark.parametrize(
    "name, family, weight, italic",
    [
        # PDF の標準の書体
        ("Times-Roman", _TIMES, 400, False),
        ("Times-Bold", _TIMES, 700, False),
        ("Times-BoldItalic", _TIMES, 700, True),
        ("Helvetica", "Arial", 400, False),
        ("Helvetica-BoldOblique", "Arial", 700, True),
        ("Courier", "Courier New", 400, False),
        ("Courier-Oblique", "Courier New", 400, True),
        ("Symbol", "Segoe UI Symbol", 400, False),
        # Windows の書体
        ("ArialMT", "Arial", 400, False),
        ("Arial-BoldMT", "Arial", 700, False),
        ("TimesNewRomanPSMT", _TIMES, 400, False),
        ("TimesNewRomanPS-BoldItalicMT", _TIMES, 700, True),
        ("CourierNewPS-ItalicMT", "Courier New", 400, True),
        ("MS-PMincho", "MS PMincho", 400, False),
        ("MS-Gothic", "MS Gothic", 400, False),
        ("YuGothic-Bold", "Yu Gothic", 700, False),
        ("Meiryo", "Meiryo", 400, False),
        # 有料の書体は、同梱のゴシックか明朝へ替える
        ("HiraKakuProN-W6", _GOTHIC, 600, False),
        ("HiraMinProN-W3", _MINCHO, 300, False),
        ("KozMinPr6N-Regular", _MINCHO, 400, False),
        ("KozGoPr6N-Bold", _GOTHIC, 700, False),
        ("NotoSansJP-Medium", _GOTHIC, 500, False),
        ("NotoSerifJP-Black", _MINCHO, 900, False),
        ("NotoSerifJP-ExtraLight", _MINCHO, 200, False),
        ("NotoSansJP-ExtraBold", _GOTHIC, 800, False),
        ("NotoSansJP-DemiLight", _GOTHIC, 300, False),
        ("SegoeUI-Semilight", "Segoe UI", 300, False),
        ("IPAexMincho", _MINCHO, 400, False),
        ("UDReiminPr6N-Light", _MINCHO, 300, False),
        ("UDReiminPr6N-Regular", _MINCHO, 400, False),
        ("UDShinGoNTPr6N-Reg", _GOTHIC, 400, False),
        ("UDShinGoNTPr6N-Light", _GOTHIC, 300, False),
        ("UDShinGoNTPr6N-Medium", _GOTHIC, 500, False),
        ("UDShinGoNTPr6N-DeBold", _GOTHIC, 600, False),
        ("RyuminPro-Regular", _MINCHO, 400, False),
        ("ShinGoPro-DB", _GOTHIC, 600, False),
        # 表に無い名前は、名前に含まれる語で見分ける
        ("SomeMincho", _MINCHO, 400, False),
        ("FooMing", _MINCHO, 400, False),
        ("UD黎ミンXyz", _MINCHO, 400, False),
        ("A-OTF-Futogo-Xyz", _GOTHIC, 400, False),
        ("ほげゴシック", _GOTHIC, 400, False),
        ("FooMono", "Courier New", 400, False),
        ("FooTypewriter", "Courier New", 400, False),
        ("Foo-Sans-Serif", "Arial", 400, False),  # "sans" を "serif" より先に見る
        ("FooGothic", "Arial", 400, False),  # 名前だけでは和文と決めない
        ("ほげGothic", _GOTHIC, 400, False),
        ("FooGaramond", _TIMES, 400, False),
        ("UnknownFont-Bold", "Arial", 700, False),
        # 記号の書体と同じ名前でも、名前だけでは記号の書体に替えない
        ("Wingdings", "Arial", 400, False),
        ("Wingdings-Regular", "Arial", 400, False),
        ("CambriaMath", "Arial", 400, False),
    ],
)
def test_map_font(name, family, weight, italic):
    assert map_font(name) == MappedFont(family, weight=weight, italic=italic)


@pytest.mark.parametrize(
    "name, s, family",
    [
        ("UnknownFont", "請求書", _GOTHIC),
        ("UnknownFont", "Invoice 123", "Arial"),
        ("FancySerif", "請求書", _MINCHO),
        ("RyuminPro-Regular", "あ", _MINCHO),
        ("ShinGoPro-DB", "あ", _GOTHIC),
        ("Wingdings", "\N{BULLET}", "Arial"),
    ],
)
def test_map_font_looks_at_the_text(name, s, family):
    assert map_font(name, s).family == family


@pytest.mark.parametrize(
    "s, expected",
    [
        ("ひらがな", True),
        ("カタカナ", True),
        ("漢字", True),
        ("ﾊﾝｶｸ", True),
        ("Ａ１", True),
        ("ASCII text 123", False),
    ],
)
def test_contains_japanese(s, expected):
    assert fonts.contains_japanese(s) is expected


@pytest.mark.parametrize(
    "family, s, chain",
    [
        (_TIMES, "Report", [_TIMES, "serif"]),
        (_TIMES, "売上 Report", [_TIMES, _MINCHO, "serif"]),
        ("Arial", "売上", ["Arial", _GOTHIC, "sans-serif"]),
        # 先頭が和文の書体なら、和文の書体を足さない
        (_GOTHIC, "売上", [_GOTHIC, "sans-serif"]),
        ("Yu Mincho", "売上", ["Yu Mincho", "serif"]),
    ],
)
def test_fallback_chain(family, s, chain):
    assert fonts.fallback_chain(family, s) == chain
    css = [f'"{name}"' for name in chain[:-1]] + chain[-1:]
    assert fonts.fallback_css(family, s) == ", ".join(css)


# ---- 同梱の書体の埋め込み ----


@pytest.mark.parametrize(
    "family, embedded, variable",
    [
        (_GOTHIC, True, False),
        (_MINCHO, True, True),
        (_TIMES, False, False),
        ("MS Gothic", False, False),
    ],
)
def test_bundled_families(family, embedded, variable):
    assert fonts.needs_embedding(family) is embedded
    assert fonts.is_variable_family(family) is variable


@pytest.mark.parametrize(
    "weight, bucket", [(300, 400), (500, 400), (600, 700), (700, 700)]
)
def test_static_weight_bucket(weight, bucket):
    assert fonts.static_weight_bucket(_GOTHIC, weight) == bucket


def test_bundled_fonts_are_not_woff2():
    """WOFF2 から字を抜き出すと、全部の字形を作り直すので数十秒かかる。"""
    names = [*fonts.BUNDLED_FONTS.values(), *fonts.BUNDLED_VARIABLE.values()]
    assert names
    for name in names:
        assert not name.lower().endswith(".woff2"), name
        assert config.font_path(name).exists(), name


@pytest.mark.parametrize(
    "family, weights, ranges",
    [
        (_MINCHO, [300, 400, 700], ["100 900"]),  # 可変の書体は 1 つで全部の太さ
        (_GOTHIC, [400, 500, 700], ["1 599", "600 1000"]),
    ],
)
def test_embedded_font_faces(family, weights, ranges):
    css = font_embed.font_face_css(
        [text("字", 10, 20, font_family=family, weight=w) for w in weights]
    )
    assert css.count("@font-face") == css.count(f'font-family:"{family}"')
    assert css.count("data:font/woff2;base64,") == len(ranges)
    assert css.count("@font-face") == len(ranges)
    assert all(f"font-weight:{r}" in css for r in ranges)


def test_subset_font_keeps_the_source_timestamp():
    """書き出した時刻を混ぜない (同じページから、いつも同じ SVG を出すため)。"""
    name = "BIZUDPGothic-Regular.ttf"
    source = TTFont(BytesIO(font_embed._source_font_bytes(name)))
    subset = TTFont(BytesIO(font_embed._subset_woff2(name, set("見出し"))))
    assert subset["head"].modified == source["head"].modified
