"""折返し (複数行に分割された) ヘッダセルを 1 語として辞書照合する。

連結照合は連結由来 (`joined=True`) エントリのみに一致する: 連結取り込みで登録した
語だけが 2 行畳み込みの対象で、単独行で登録した語は偶然連結形と一致しても畳まない。
"""

import re

from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from export.svg_exporter import _fmt, page_to_svg
from model.document import Page
from model.elements import DictMatch, Rect, TextElement
from model.text_wrap import LINE_PITCH_RATIO


def _text(s, x, oy, size=12.0, w=20.0):
    """origin (x, oy)・幅 w pt の TextElement を作る。bbox は列判定用。"""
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


def test_wrapped_header_joined_no_separator(tmp_path):
    """和文「商品」+「名称」(縦 2 行) を連結して "商品名称" で照合する。"""
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=52)  # 直下・同列・同サイズ
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "Product", joined=True)

    n = dict_apply.auto_apply(pg, store)

    assert n == 1
    assert top.text == "Product"
    assert top.dict_match is not None and top.dict_match.source == "商品名称"
    assert bottom.deleted is True  # 2 行目は描画から除外
    # 畳み込み後、先頭要素はグループ全体の合成領域へ据え直される (縦の上詰まり防止)。
    # top bbox=(50,28,20,12) / bottom bbox=(50,40,20,12) → 合成 (50,28,20,24)。
    assert (top.bbox.x, top.bbox.y, top.bbox.w, top.bbox.h) == (50.0, 28.0, 20.0, 24.0)
    # 縦は下揃え (最終行のベースライン)、横は元の行揃え (両行とも左端 50 → 左揃え)。
    assert top.origin_y == 52.0 and top.wrap_align == "left"
    store.close()


def test_wrapped_header_joined_with_space(tmp_path):
    """欧文「Product」+「Name」は空白連結 "Product Name" で照合する。"""
    top = _text("Product", x=50, oy=40)
    bottom = _text("Name", x=50, oy=52)
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Product Name", "製品名", joined=True)

    plans = dict_apply.plan_replacements(_detect(pg), store)

    assert len(plans) == 1
    rep = plans[0]
    assert rep.element is top and rep.target == "製品名"
    assert rep.extras == [bottom]
    # 折返しは合成領域 new_bbox を持つ (SVG 出力で下揃え + 元の行揃えに据え直す)。
    assert rep.new_bbox is not None
    assert (rep.new_bbox.x, rep.new_bbox.y, rep.new_bbox.w, rep.new_bbox.h) == (
        50.0,
        28.0,
        20.0,
        24.0,
    )
    assert rep.align == "left" and rep.baseline_y == 52.0
    store.close()


def test_non_joined_entry_not_wrap_matched(tmp_path):
    """単独行として登録した語 (joined=False) は連結形と一致しても 2 行を畳まない。"""
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=52)  # 幾何的には折返しグループになる並び
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "Product")  # joined 指定なし = 手入力相当

    n = dict_apply.auto_apply(pg, store)

    assert n == 0
    assert top.text == "商品" and bottom.deleted is False
    store.close()


def test_wide_gap_stack_not_joined(tmp_path):
    """縦間隔が広い (font*1.6) 同列セルは折返しとみなさず連結しない (誤判定の回帰防止)。"""
    # gap = 12*1.6 = 19.2 → _LINE_GAP_RATIO(1.3) 超過。別々の単独行として扱う。
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=40 + 12 * 1.6)  # 直下だが行間が広い
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "Product", joined=True)

    # 連結由来エントリでも幾何条件を満たさなければ当たらない。各行は元のまま。
    n = dict_apply.auto_apply(pg, store)

    assert n == 0
    assert top.text == "商品" and not bottom.deleted
    # 束ねられていないので候補は連結文字列でなく単独テキストを返す。
    assert dict_apply.joined_candidate(pg, top, join_wrapped=True) == ("商品", False)
    store.close()


def test_single_line_header_still_matches(tmp_path):
    """単独行ヘッダは従来どおり要素単位で照合される (折返し化の回帰防止)。"""
    head = _text("Qty", x=50, oy=40)
    pg = _page([head])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Qty", "数量")

    n = dict_apply.auto_apply(pg, store)

    assert n == 1
    assert head.text == "数量"
    store.close()


def test_body_stack_joined(tmp_path):
    """ヘッダでない本文セルの複数行 (1 文の折返し) も連結照合する (ヘッダに限定しない)。"""
    # top band (200*0.25=50) より下・非太字 → ヘッダ検出されないが連結対象。
    a = _text("商品", x=50, oy=120)
    b = _text("名称", x=50, oy=132)
    pg = _page([a, b])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "Product", joined=True)

    n = dict_apply.auto_apply(pg, store)

    assert n == 1
    assert a.text == "Product"
    assert a.dict_match is not None and a.dict_match.source == "商品名称"
    assert b.deleted is True  # 2 行目は描画から除外
    store.close()


def test_wrap_align_detected_center(tmp_path):
    """行の中央が揃った折返しセルは中央揃えとして検出される。"""
    # 中央 60 で共通 (左端 40/50・右端 80/70 はばらつく)
    top = _text("Grand", x=40, oy=40, w=40)
    bottom = _text("Total", x=50, oy=52, w=20)
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Grand Total", "総計", joined=True)

    plans = dict_apply.plan_replacements(_detect(pg), store)

    assert len(plans) == 1
    assert plans[0].align == "center" and plans[0].baseline_y == 52.0
    store.close()


def test_wrap_align_detected_right(tmp_path):
    """行の右端が揃った折返しセルは右揃えとして検出される。"""
    top = _text("Grand", x=40, oy=40, w=40)  # 右端 80
    bottom = _text("Total", x=60, oy=52, w=20)  # 右端 80
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Grand Total", "総計", joined=True)

    plans = dict_apply.plan_replacements(_detect(pg), store)

    assert len(plans) == 1
    assert plans[0].align == "right"
    store.close()


def test_svg_joined_replacement_bottom_left(tmp_path):
    """左揃え折返しの置換は合成領域の左下 (最終行ベースライン) へ左揃えで描かれる。"""
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=52)
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "品", joined=True)  # 短い置換語 → 幅超過なし = 圧縮しない
    dict_apply.auto_apply(pg, store)
    store.close()

    svg = page_to_svg(pg)
    line = next(ln for ln in svg.splitlines() if "品" in ln and "<text" in ln)
    assert f'x="{_fmt(50)}"' in line and f'y="{_fmt(52)}"' in line
    assert "text-anchor" not in line  # 左揃えは既定 anchor (start)
    assert "dominant-baseline" not in line  # 縦中央でなくベースライン下揃え
    assert "textLength" not in line  # 全幅への引き伸ばしはしない


def test_svg_joined_replacement_bottom_center(tmp_path):
    """中央揃え折返しの置換は合成領域の下辺中央へ text-anchor=middle で描かれる。"""
    top = _text("Grand", x=40, oy=40, w=40)
    bottom = _text("Total", x=50, oy=52, w=20)
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Grand Total", "計", joined=True)
    dict_apply.auto_apply(pg, store)
    store.close()

    svg = page_to_svg(pg)
    line = next(ln for ln in svg.splitlines() if "計" in ln and "<text" in ln)
    # 合成領域 x=40..80 → 中央 60、最終行ベースライン 52
    assert f'x="{_fmt(60)}"' in line and f'y="{_fmt(52)}"' in line
    assert 'text-anchor="middle"' in line


def test_joined_candidate_wrapped_no_separator():
    """連結 ON の折返し和文セルは、どの行をクリックしても連結 "商品名称" を候補に返す。"""
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=52)
    pg = _page([top, bottom])

    assert dict_apply.joined_candidate(pg, top, join_wrapped=True) == ("商品名称", True)
    assert dict_apply.joined_candidate(pg, bottom, join_wrapped=True) == (
        "商品名称",
        True,
    )


def test_joined_candidate_wrapped_with_space():
    """連結 ON の折返し欧文セルは空白連結 "Product Name" を候補に返す。"""
    top = _text("Product", x=50, oy=40)
    bottom = _text("Name", x=50, oy=52)
    pg = _page([top, bottom])

    assert dict_apply.joined_candidate(pg, top, join_wrapped=True) == (
        "Product Name",
        True,
    )


def test_joined_candidate_off_returns_clicked_line():
    """連結 OFF (既定) では折返しセルでもクリック行の文字列をそのまま候補に返す。"""
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=52)
    pg = _page([top, bottom])

    assert dict_apply.joined_candidate(pg, top) == ("商品", False)
    assert dict_apply.joined_candidate(pg, bottom) == ("名称", False)


def test_joined_candidate_single_line():
    """単独行は連結 ON でもその行の文字列をそのまま候補に返す (連結しない)。"""
    head = _text("Qty", x=50, oy=40)
    pg = _page([head])

    assert dict_apply.joined_candidate(pg, head, join_wrapped=True) == ("Qty", False)


def _detect(pg):
    dict_apply.detect_headers(pg)
    return pg


def test_apply_replacement_writes_dict_revert(tmp_path):
    """バッチ用 `_apply_replacement` も Command と同じく復元情報を残す。"""
    top = _text("商品", x=50, oy=40)
    bottom = _text("名称", x=50, oy=52)
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "Product", joined=True)
    dict_apply.auto_apply(pg, store)
    assert top.dict_revert is not None
    assert top.dict_revert.text == "商品" and top.dict_revert.extra_ids == [bottom.id]
    assert top.dict_revert.origin_y == 40 and top.dict_revert.wrap_align is None
    store.close()


def test_has_replacement_candidate_true_for_page_with_hit(tmp_path):
    """`state` RPC 用の軽量判定: 辞書に一致する要素が 1 件でもあれば True。"""
    el = _text("Qty", x=50, oy=40)
    pg = _page([el])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Qty", "数量")
    assert dict_apply.has_replacement_candidate(pg, store) is True
    store.close()


def test_has_replacement_candidate_false_for_empty_store(tmp_path):
    """辞書が空なら、置換対象になりうる要素があっても走査せず False を返す。"""
    el = _text("Qty", x=50, oy=40)
    pg = _page([el])
    store = DictionaryStore(tmp_path / "d.json")
    assert dict_apply.has_replacement_candidate(pg, store) is False
    store.close()


def test_has_replacement_candidate_false_for_no_hits(tmp_path):
    """辞書に登録があってもページ内のどの要素とも一致しなければ False。"""
    el = _text("Qty", x=50, oy=40)
    pg = _page([el])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Amount", "金額")
    assert dict_apply.has_replacement_candidate(pg, store) is False
    store.close()


def test_manual_cover_adjacent_to_text_is_not_folded_into_wrap_group(tmp_path):
    """手動の上書き (`manual_cover`) は直下・同列・同サイズの通常テキストへ隣接しても
    折返し連結の対象にならない (畳み込まれると 2 行目扱いで `deleted` になり、
    利用者が置いた上書きが盤面から消えたように見える)。"""
    top = _text("商品", x=50, oy=40)
    cover = TextElement(
        bbox=Rect(50, 40, 20, 12),
        text="上書き",
        origin_x=50,
        origin_y=52,
        font_size=12.0,
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch(source="", target="上書き"),
    )
    pg = _page([top, cover])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品上書き", "Product", joined=True)  # 畳み込まれれば一致してしまう語

    n = dict_apply.auto_apply(pg, store)

    assert n == 0  # 連結照合は成立しない (cover は候補集合から除外される)
    assert cover.deleted is False and cover.text == "上書き"
    assert top.text == "商品" and top.deleted is False
    store.close()


def test_wrap_replacement_records_line_info(tmp_path):
    """折返し置換は元の 1 行目のベースライン・行間・行数を記録し、単独行は None。"""
    top = _text("商品", x=50, oy=100)
    bottom = _text("名称", x=50, oy=112)
    single = _text("Qty", x=150, oy=100)
    pg = _page([top, bottom, single])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", "Product", joined=True)
    store.add("Qty", "数量")

    plans = dict_apply.plan_replacements(_detect(pg), store)

    by_el = {id(p.element): p for p in plans}
    wrap = by_el[id(top)]
    assert (wrap.line_pitch, wrap.first_baseline, wrap.line_count) == (12, 100, 2)
    one = by_el[id(single)]
    assert (one.line_pitch, one.first_baseline, one.line_count) == (None, None, None)
    store.close()


_TSPAN_Y = re.compile(r'<tspan x="[^"]*" y="([^"]*)"')


def _text_line(svg, needle):
    return next(ln for ln in svg.splitlines() if "<text" in ln and needle in ln)


def _wrap_group_svg(tmp_path, target, w=60.0):
    """2 行の折返しグループ (baseline 100/112、行間 12) を `target` で置換した SVG 行。"""
    top = _text("商品", x=50, oy=100, w=w)
    bottom = _text("名称", x=50, oy=112, w=w)
    pg = _page([top, bottom])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("商品名称", target, joined=True)
    assert dict_apply.auto_apply(pg, store) == 1
    store.close()
    return page_to_svg(pg)


def test_wrapped_target_with_newline_renders_tspans_bottom_aligned(tmp_path):
    """行数が元の行数以下なら、最後の行を元の最後の行に置いて上へ並べる (下揃え)。"""
    line = _text_line(_wrap_group_svg(tmp_path, "売上\n総利益"), "<tspan")
    assert line.count("<tspan") == 2
    assert _TSPAN_Y.findall(line) == [_fmt(100), _fmt(112)]


def test_wrapped_target_overflow_switches_to_top_aligned(tmp_path):
    """行数が元の行数を超えたら、1 行目を元の 1 行目に置いて下へ並べる (上揃え)。"""
    line = _text_line(_wrap_group_svg(tmp_path, "A\nB\nC"), "<tspan")
    assert _TSPAN_Y.findall(line) == [_fmt(100), _fmt(112), _fmt(124)]


def test_wrapped_long_target_auto_wraps(tmp_path):
    """合成領域の幅に収まらない語は、改行がなくても複数行に折る。"""
    line = _text_line(_wrap_group_svg(tmp_path, "営業外収益合計", w=20.0), "<tspan")
    assert line.count("<tspan") >= 2


def _single_line_svg(tmp_path, target):
    el = _text("Qty", x=150, oy=100)
    pg = _page([el])
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Qty", target)
    assert dict_apply.auto_apply(pg, store) == 1
    store.close()
    return page_to_svg(pg)


def test_single_line_target_with_newline_renders_two_tspans(tmp_path):
    """1 行の語の改行: 1 行目は箱の縦中央、2 行目は font_size * 1.2 下。"""
    line = _text_line(_single_line_svg(tmp_path, "A\nB"), "<tspan")
    assert line.count("<tspan") == 2
    assert _TSPAN_Y.findall(line) == [_fmt(94), _fmt(94 + 12 * LINE_PITCH_RATIO)]
    assert 'dominant-baseline="central"' in line and 'text-anchor="middle"' in line
    # SVG 1.1 のビューアは tspan へ継承しないので、各 tspan にも付ける。
    assert line.count('dominant-baseline="central"') == 3


def test_single_line_long_target_without_newline_unchanged(tmp_path):
    """1 行の語の長い置換 (改行なし) は自動で折らず、出力は従来と 1 文字も変わらない。"""
    line = _text_line(_single_line_svg(tmp_path, "Quantity Ordered"), "Quantity")
    assert line == (
        '<text x="150" y="94" dominant-baseline="central" font-family="sans-serif, sans-serif"'
        ' font-size="12" fill="#000000" textLength="20" lengthAdjust="spacingAndGlyphs">'
        "Quantity Ordered</text>"
    )


def test_empty_target_renders_without_tspan():
    """置換語が空でも落ちず、<tspan> を使わない。"""
    el = _text("Qty", x=150, oy=100)
    el.text = ""
    el.dict_match = DictMatch(source="Qty", target="")
    svg = page_to_svg(_page([el]))
    assert "<tspan" not in svg


def test_wrapped_target_fewer_lines_is_bottom_aligned_with_k_lt_n(tmp_path):
    """3 行の折返しグループを 2 行で置換: 最後の行を元の最後の行に置く (y = 112, 124)。"""
    els = [
        _text("あ", x=50, oy=100),
        _text("い", x=50, oy=112),
        _text("う", x=50, oy=124),
    ]
    pg = _page(els)
    store = DictionaryStore(tmp_path / "d.json")
    store.add("あいう", "A\nB", joined=True)
    assert dict_apply.auto_apply(pg, store) == 1
    store.close()
    line = _text_line(page_to_svg(pg), "<tspan")
    assert _TSPAN_Y.findall(line) == [_fmt(112), _fmt(124)]


def test_manual_cover_two_lines_centered_on_bbox(tmp_path):
    """手動の上書きの 2 行は bbox の縦中央 cy を挟んで cy -/+ p/2 に置く。"""
    cover = TextElement(
        bbox=Rect(50, 88, 20, 12),
        text="A\nB",
        original_text="",
        origin_x=50,
        origin_y=100,
        font_size=12.0,
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch(source="", target="A\nB"),
    )
    line = _text_line(page_to_svg(_page([cover])), "<tspan")
    cy, p = 88 + 12 / 2, 12.0 * LINE_PITCH_RATIO
    assert [float(v) for v in _TSPAN_Y.findall(line)] == [cy - p / 2, cy + p / 2]
    assert line.count('dominant-baseline="central"') == 3
