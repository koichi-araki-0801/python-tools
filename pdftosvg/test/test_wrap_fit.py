"""折返し連結の置換を字を小さくして元の行数に収める (`element_layout`)。

元の大きさで行数が収まり語も割れていなければ出力を変えない。行数は収まるが語・括弧の
まとまりの内側で折れているときは、元の大きさのまま語の単位を保つ折り方を試す。縮めるのは
元の行数を超えるときだけ。漢字の連なりとカタカナの連なりの境目は語の境目とみなす。
"""

from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from export.svg_exporter import page_to_svg
from model.document import Page
from model.elements import Rect, TextElement
from model.text_wrap import (
    FIT_MIN_SCALE,
    FIT_STEP,
    element_layout,
    element_overflow,
)


def _wrapped_el(text, box_w, n=2, fs=9.0):
    # 折返し連結の置換済み要素 (p269 の見出しの形)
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
    )


def _text(s, x, oy, size=12.0, w=20.0):
    return TextElement(
        bbox=Rect(x, oy - size, w, size),
        text=s,
        font_size=size,
        origin_x=x,
        origin_y=oy,
    )


def _page(elements):
    pg = Page(index=0, width_pt=300.0, height_pt=200.0)
    pg.elements.extend(elements)
    return pg


def _fitted(size, fs, min_scale):
    # 元の大きさより小さく、下限の倍率以上で、FIT_STEP 刻みの大きさ
    shrink = (1 - size / fs) / FIT_STEP
    return fs * min_scale <= size < fs and abs(shrink - round(shrink)) < 1e-6


def test_fit_prefers_word_units():  # 3 行 -> 縮めて 2 行 (受け入れ基準)
    lines, size = element_layout(_wrapped_el("純資産比率（％）", 29.0))
    assert lines == ["純資産比率", "（％）"] and _fitted(size, 9.0, FIT_MIN_SCALE)


def test_fit_prefers_word_units_ascii():
    lines, size = element_layout(_wrapped_el("純資産比率(%)", 29.0))
    assert lines == ["純資産比率", "(%)"]


def test_split_only_does_not_shrink():  # 2 行で割れている -> 元の大きさのまま
    el = _wrapped_el("純資産比率（％）", 36.5)
    assert element_layout(el) == (["純資産比", "率（％）"], 9.0)


def test_kanji_katakana_boundary_is_not_split():  # 境目で折れた行は縮めない
    el = _wrapped_el("為替ヘッジ付き外国債券インデックスファンド", 100.0)
    assert element_layout(el) == (
        ["為替ヘッジ付き外国債券", "インデックスファンド"],
        9.0,
    )


def test_split_refolds_at_original_size():  # カタカナの途中 -> 境目で折り直す
    el = _wrapped_el("外国債券インデックスファンド", 90.0)
    assert element_layout(el) == (["外国債券", "インデックスファンド"], 9.0)


def test_split_only_keeps_when_needs_too_much():  # 1 行 6pt にはしない
    el = _wrapped_el("営業外収益合計", 40.0, fs=10.0)
    assert element_layout(el) == (["営業外収", "益合計"], 10.0)


def test_split_only_breaks_after_nakaguro():  # 中黒の後ろは語の境目
    el = _wrapped_el("売上高・営業利益", 45.0, fs=10.0)
    assert element_layout(el) == (["売上高・", "営業利益"], 10.0)


def test_fit_keeps_size_when_it_fits():
    assert element_layout(_wrapped_el("満期日", 40.0)) == (["満期日"], 9.0)


def test_fit_gives_up_below_min():
    el = _wrapped_el("非常に長い置換語" * 6, 20.0)
    assert element_layout(el)[1] == 9.0 and element_overflow(el) == "height_overflow"


def test_explicit_newlines_over_n_not_fitted():
    assert element_layout(_wrapped_el("A\nB\nC", 40.0))[1] == 9.0


def test_svg_uses_fitted_size_without_stretch():
    svg = page_to_svg(_page([_wrapped_el("純資産比率（％）", 29.0)]))
    assert 'font-size="9"' not in svg and "textLength" not in svg


def _applied_svg(tmp_path, elements, source, target, *, joined):
    pg = _page(elements)
    store = DictionaryStore(tmp_path / f"{source}.json")
    store.add(source, target, joined=joined)
    assert dict_apply.auto_apply(pg, store) == 1
    store.close()
    return page_to_svg(pg)


def _text_lines(svg):
    # 埋め込みフォント (`<style>`) は手元の書体で変わるので、`<text>` の行だけを比べる。
    return [ln for ln in svg.splitlines() if ln.startswith("<text")]


def test_unchanged_outputs(tmp_path):
    # 単独行の置換・元の大きさで収まり割れていない連結置換・本文セルの連結
    # (test_wrap_header.py の test_body_stack_joined の形) の出力が実装前と変わらない。
    single = _applied_svg(
        tmp_path, [_text("Qty", 150, 100)], "Qty", "数量", joined=False
    )
    assert _text_lines(single) == [
        '<text x="150" y="94" dominant-baseline="central"'
        ' font-family=\'sans-serif, "BIZ UDPGothic", sans-serif\' font-size="12"'
        ' fill="#000000" textLength="20" lengthAdjust="spacingAndGlyphs">数量</text>'
    ]

    fits = page_to_svg(_page([_wrapped_el("満期日", 40.0)]))
    assert _text_lines(fits) == [
        '<text x="140" y="72" text-anchor="end"'
        ' font-family=\'sans-serif, "BIZ UDPGothic", sans-serif\' font-size="9"'
        ' fill="#000000">満期日</text>'
    ]

    body = _applied_svg(
        tmp_path,
        [_text("商品", 50, 120, w=60.0), _text("名称", 50, 132, w=60.0)],
        "商品名称",
        "Product Name",
        joined=True,
    )
    assert _text_lines(body) == [
        '<text x="50" y="120" font-family="sans-serif, sans-serif" font-size="12"'
        ' fill="#000000"><tspan x="50" y="120">Product</tspan>'
        '<tspan x="50" y="132">Name</tspan></text>'
    ]
