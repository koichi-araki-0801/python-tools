"""左右の辺で行を分け直す (`ReflowCommand` / `reflowText`): 字を伸ばさず、箱の幅だけを変える。"""

import re

import pymupdf
import pytest
from dictionary import apply as dict_apply
from engine import pdf_engine
from export import pdf_layout, svg_exporter
from model import fonts, text_style, text_wrap
from model.document import Page
from model.elements import (
    DictMatch,
    LineElement,
    ManualStyle,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from web import rpc_common
from web.commands import clone_for_paste

from .builders import call, open_session

_LINES = ("外国債券", "投資信託")


def _raw(text, y, *, x=40.0, w=None, **kw):
    """10pt の元の文字 1 行。`y` はベースライン。"""
    w = len(text) * 10.0 if w is None else w
    return TextElement(
        bbox=Rect(x, y - 9, w, 12),
        text=text,
        font_family="BIZ UDPGothic",
        font_size=10.0,
        origin_x=x,
        origin_y=y,
        **kw,
    )


def _pair(**kw):
    return [_raw(t, 100.0 + 12 * i, **kw) for i, t in enumerate(_LINES)]


def _joined_word():
    """辞書の連結で置き換えて 2 行になった文字 (箱の幅 60pt、12 字)。"""
    return TextElement(
        bbox=Rect(40, 91, 60, 24),
        text="外国債券投資信託運用報告",
        original_text="x",
        font_family="BIZ UDPGothic",
        font_size=10.0,
        origin_x=40,
        origin_y=112,
        dict_match=DictMatch("x", "y"),
        wrap_align="left",
        wrap_line_count=2,
        line_pitch=12,
    )


def _session(*els, joined_word=None):
    """`els` を置いた 1 ページを開く。`joined_word` は行をつないで照合する語 (元, 訳)。"""
    page = Page(0, 500, 500, elements=list(els))
    s = open_session(page)
    if joined_word is not None:
        s.store.add(*joined_word, joined=True)
    return s, page


def _reflow(s, els, x0, x1):
    return call(s, "reflowText", elIds=[e.id for e in els], x0=x0, x1=x1)


def _svg_ys(page):
    svg = svg_exporter.page_to_svg(page)
    spans = re.findall(r'<tspan x="[^"]*" y="([^"]*)"', svg)
    return [float(v) for v in spans or re.findall(r'<text x="[^"]*" y="([^"]*)"', svg)]


# ── 辞書で置き換えた文字 ──


def test_widening_makes_one_centered_line():
    el = _joined_word()
    s, page = _session(el)
    assert text_wrap.element_lines(el) == ["外国債券投資", "信託運用報告"]
    res = _reflow(s, [el], 40, 170)
    assert text_wrap.element_layout(el) == ([el.text], 10.0)
    assert el.stretch_x == 1.0 and (el.bbox.x, el.bbox.w) == (40, 130)
    assert _svg_ys(page) == [106.0]  # 100 と 112 の真ん中
    assert res["reflow"] is True and res["bbox"]["w"] == 130


def test_narrowing_adds_lines_and_keeps_the_size():
    el = _joined_word()
    s, page = _session(el)
    _reflow(s, [el], 40, 80)
    lines, size = text_wrap.element_layout(el)
    assert (len(lines), size) == (3, 10.0)
    assert _svg_ys(page) == [100, 112, 124]  # 1 行目の位置から下へ増える
    assert text_wrap.element_overflow(el) == "height_overflow"


def test_same_line_count_keeps_the_place():
    el = _joined_word()
    s, page = _session(el)
    before = _svg_ys(page)
    _reflow(s, [el], 40, 104)
    assert _svg_ys(page) == before == [100, 112]


def test_one_line_can_be_narrowed_back():
    el = _joined_word()
    s, page = _session(el)
    _reflow(s, [el], 40, 170)
    _reflow(s, [el], 40, 100)
    assert _svg_ys(page) == [100, 112]


@pytest.mark.parametrize("x1", [80, 104, 170])
def test_pdf_and_svg_agree(x1):
    el = _joined_word()
    s, page = _session(el)
    _reflow(s, [el], 40, x1)
    ops = pdf_layout._text_ops(el, svg_exporter.sanitize_color)
    assert [op.y for op in ops] == pytest.approx(_svg_ys(page))


def test_dict_revert_returns_to_the_original_place():
    els = _pair()
    s, _page = _session(*els, joined_word=("".join(_LINES), "合計" * 6))
    call(s, "reapplyDictPage")
    old = els[0].dict_revert.bbox
    _reflow(s, [els[0]], 40, 200)
    call(s, "revertDictMatch", elId=els[0].id)
    assert (els[0].text, els[0].bbox, els[0].reflow) == (_LINES[0], old, False)
    assert not els[1].deleted
    call(s, "undo")
    assert els[0].reflow and els[0].bbox.w == 160


# ── 元からある文字 ──


def test_raw_lines_join_into_one_line():
    els = _pair()
    s, page = _session(*els)
    ids = [e.id for e in els]
    assert call(s, "selectRegion", drawnIds=ids)["reflow"] is True
    res = _reflow(s, els, 40, 130)
    head = els[0]
    assert res["elIds"] == [head.id]
    assert text_wrap.element_lines(head) == ["外国債券投資信託"]
    assert _svg_ys(page) == [106.0]
    assert "textLength" not in svg_exporter.page_to_svg(page)
    assert page.live_elements() == [head]


def test_joining_at_the_same_width_keeps_the_lines():
    els = _pair()
    s, page = _session(*els)
    _reflow(s, els, 40, 80.5)
    assert text_wrap.element_lines(els[0]) == list(_LINES)
    assert _svg_ys(page) == [100, 112]


def test_joined_text_counts_as_an_edit_not_a_removal():
    els = _pair()
    s, _page = _session(*els)
    _reflow(s, els, 40, 130)
    assert call(s, "removedList")["removed"] == []
    row = call(s, "editedList")["edited"][0]
    assert (row["elId"], row["joined"]) == (els[0].id, True)
    assert call(s, "editableText", elId=els[0].id)["canRevert"] is True


def test_revert_text_brings_the_lines_back_in_one_step():
    els = _pair()
    s, page = _session(*els)
    call(s, "editText", elId=els[0].id, scope="one", changes={"text": "国内債券"})
    _reflow(s, els, 40, 130)
    assert els[0].text == "国内債券投資信託"
    assert els[0].original_text == "外国債券投資信託"
    call(s, "revertText", elId=els[0].id)
    assert [e.text for e in page.live_elements()] == list(_LINES)
    assert els[0].original_text == _LINES[0]
    assert not text_style.is_raw_edited(els[0])
    call(s, "undo")
    assert els[0].text == "国内債券投資信託" and els[1].deleted


def test_joined_text_is_still_replaced_and_reverted():
    els = _pair()
    s, page = _session(*els, joined_word=("".join(_LINES), "Funds"))
    _reflow(s, els, 40, 130)
    assert call(s, "reapplyDictPage")["count"] == 1
    assert els[0].text == "Funds"
    call(s, "revertDictMatch", elId=els[0].id)
    assert [e.text for e in page.live_elements()] == list(_LINES)
    assert els[0].original_text == _LINES[0]


def test_dictionary_does_not_fold_more_lines_into_a_joined_text():
    els = [*_pair(), _raw("運用報告", 124.0)]
    word = "".join(_LINES) + "運用報告"
    s, _page = _session(*els, joined_word=(word, "Report"))
    _reflow(s, els[:2], 40, 130)
    assert dict_apply.plan_replacements(s.page(0, 0), s.store) == []


@pytest.mark.parametrize(
    "tops,want",
    [
        (("Net", "sales"), "Net sales"),
        (("売上高 (Net", "sales) の推移"), "売上高 (Net sales) の推移"),
        (("基準価額", "NAV"), "基準価額NAV"),
        (("in 2025", "10 funds"), "in 2025 10 funds"),
        (("1,234", "5,678"), "1,234 5,678"),  # 別々の値をつなげて 1 つの数にしない
        (("10,", "000口"), "10, 000口"),
        (("Net (", "gross )"), "Net (gross )"),
        (("Net (gross", ") sales"), "Net (gross) sales"),
        (("10", "% p.a."), "10% p.a."),
        (("$", "100"), "$100"),
        (("△", "1,234"), "△1,234"),
        (("±", "5"), "±5"),
        (("inter-", "national"), "inter-national"),
        (("A -", "B"), "A - B"),
        (("ｶﾌﾞ", "ｼｷ"), "ｶﾌﾞｼｷ"),
    ],
)
def test_joined_lines_get_a_space_only_where_it_is_needed(tops, want):
    els = [_raw(t, 100.0 + 12 * i, w=60.0) for i, t in enumerate(tops)]
    s, _page = _session(*els)
    _reflow(s, els, 40, 300)
    assert els[0].text == want


def _latin_pair(ratio=0.75):
    """実際の字幅が、見積もりの `ratio` 倍しかない欧文の 2 行。"""
    rows = ("Investment trust report", "for the year ended 2025")
    return [
        _raw(t, 100.0 + 12 * i, w=fonts.estimate_text_width(t, 10.0) * ratio)
        for i, t in enumerate(rows)
    ]


def test_joined_narrow_text_is_not_stretched():
    els = _latin_pair()
    s, page = _session(*els)
    _reflow(s, els, 40, 40 + sum(e.bbox.w for e in els) + 5)
    [op] = pdf_layout._text_ops(els[0], svg_exporter.sanitize_color)
    assert op.scale_x == 1.0
    assert "textLength" not in svg_exporter.page_to_svg(page)
    assert text_wrap.element_overflow(els[0]) is None


def test_fixing_a_word_keeps_the_lines_and_another_font_is_measured_again():
    els = _latin_pair()
    s, page = _session(*els)
    head = els[0]
    _reflow(s, els, 40, 40 + max(e.bbox.w for e in els) + 5)
    assert len(text_wrap.element_lines(head)) == 2
    text = head.text.replace("2025", "2026")
    call(s, "editText", elId=head.id, scope="one", changes={"text": text})
    assert len(text_wrap.element_lines(head)) == 2
    family = fonts.EDIT_FONTS[0].family
    call(s, "editText", elId=head.id, scope="one", changes={"family": family})
    assert "textLength" not in svg_exporter.page_to_svg(page)


def _reflowed_shrunk_word():
    """元の行数へ収めるために縮んだ語を、ほぼ同じ幅で分け直したもの。(session, 要素, 縮んだ大きさ)"""
    els = _pair()
    s, _page = _session(*els, joined_word=("".join(_LINES), "外国債券投資信託報告"))
    call(s, "reapplyDictPage")
    size = text_wrap.element_layout(els[0])[1]
    assert size < 10
    _reflow(s, [els[0]], 40, 82)
    return s, els, size


def test_a_shrunk_word_keeps_its_size():
    _s, els, size = _reflowed_shrunk_word()
    assert text_wrap.element_layout(els[0])[1] == size


def test_a_shrunk_word_can_be_scaled_and_then_reverted():
    s, els, size = _reflowed_shrunk_word()
    call(s, "scaleElements", elIds=[els[0].id], ox=40, oy=91, sx=2, sy=2)
    assert text_wrap.element_layout(els[0])[1] == pytest.approx(size * 2)
    call(s, "revertDictMatch", elId=els[0].id)
    assert [e.font_size for e in els] == pytest.approx([20, 20])


def test_joining_after_a_revert_uses_the_original_size():
    s, els, _size = _reflowed_shrunk_word()
    call(s, "revertDictMatch", elId=els[0].id)
    _reflow(s, els, 40, 130)
    assert text_wrap.element_layout(els[0])[1] == 10


def test_a_shrunk_word_set_back_to_its_size_has_the_original_pitch():
    s, els, _size = _reflowed_shrunk_word()
    call(s, "editText", elId=els[0].id, scope="one", changes={"size": 10.0})
    assert text_style.draw_pitch(els[0]) == 12


def test_a_size_set_by_hand_survives_scaling_and_reverting():
    els = _pair()
    s, _page = _session(*els, joined_word=("".join(_LINES), "合計"))
    for e in els:
        call(s, "editText", elId=e.id, scope="one", changes={"size": 12.0})
    _reflow(s, els, 40, 200)
    call(s, "scaleElements", elIds=[els[0].id], ox=40, oy=91, sx=2, sy=2)
    call(s, "reapplyDictPage")
    call(s, "revertDictMatch", elId=els[0].id)
    assert [text_style.draw_size(e) for e in els] == [24, 24]


def test_a_pasted_copy_is_picked_as_a_joined_word():
    els = _pair()
    s, page = _session(*els)
    _reflow(s, els, 40, 130)
    call(s, "copyElements", elIds=[els[0].id])
    call(s, "pasteElements")
    clone = page.live_elements()[-1]
    assert dict_apply.joined_candidate(page, clone, True) == ("".join(_LINES), True)


def test_nothing_is_recorded_when_the_width_does_not_change():
    els = _pair()
    s, _page = _session(*els)
    _reflow(s, els, 40, 80)  # 幅が同じでも、つないだことは記録する
    assert _reflow(s, els[:1], 40, 80)["elIds"] == [els[0].id]
    call(s, "undo")
    assert not s.undo.canUndo()


def test_revert_text_restores_every_joined_line():
    els = _pair()
    s, _page = _session(*els)
    for e in els:
        call(s, "editText", elId=e.id, scope="one", changes={"bold": True})
    _reflow(s, els, 40, 130)
    call(s, "revertText", elId=els[0].id)
    assert [e.manual_style for e in els] == [None, None]
    call(s, "undo")
    assert els[0].text == "".join(_LINES) and els[1].manual_style is not None


@pytest.mark.parametrize(
    "word", ["売上高 (Net sales) の推移", "売上高 (Netsales) の推移"]
)
@pytest.mark.parametrize("join", [False, True], ids=["separate", "joined"])
def test_mixed_words_match_before_and_after_joining(word, join):
    """つなぎ方が変わる前に登録した、空白の無い語にも当たる。"""
    els = [_raw("売上高 (Net", 100.0, w=60), _raw("sales) の推移", 112.0, w=60)]
    s, page = _session(*els, joined_word=(word, "合計"))
    assert (
        dict_apply.joined_candidate(page, els[0], True)[0]
        == "売上高 (Net sales) の推移"
    )
    if join:
        _reflow(s, els, 40, 100)
    assert call(s, "reapplyDictPage")["count"] == 1


def test_a_word_picked_from_joined_text_is_replaced():
    els = [*_pair(), _raw("運用報告", 124.0)]
    s, page = _session(*els)
    _reflow(s, els[:2], 40, 80)
    picked = dict_apply.joined_candidate(page, els[0], True)
    assert picked == ("".join(_LINES), True)
    s.store.add(picked[0], "日本株式投資信託", joined=picked[1])
    [plan] = dict_apply.plan_replacements(page, s.store)
    assert plan.warning is None  # 置き換えた後と同じ判定 (2 行に折れて収まる)
    call(s, "reapplyDictPage")
    assert text_wrap.element_overflow(els[0]) is None


def test_deleting_joined_text_lists_only_one_row():
    els = _pair()
    s, _page = _session(*els)
    _reflow(s, els, 40, 130)
    call(s, "applyDelete", elIds=[els[0].id])
    assert [r["elId"] for r in call(s, "removedList")["removed"]] == [els[0].id]


def _with_rule(els):
    r = Rect(40, 120, 80, 0.5)
    return [*els, RectElement(bbox=r, rect=r, stroke=None, fill="#000000")]


@pytest.mark.parametrize(
    "els",
    [
        _with_rule(_pair()),  # 罫線も一緒に選んだ
        [_raw(_LINES[0], 100.0), _raw(_LINES[1], 112.0, weight=700)],
        [_raw(_LINES[0], 100.0), _raw(_LINES[1], 112.0, color="#ff0000")],
        [_raw(_LINES[0], 100.0), _raw("ABC", 100.0, x=80.0), _raw(_LINES[1], 112.0)],
        [_raw(_LINES[0], 100.0), _raw(_LINES[1], 130.0)],  # 行間が広すぎる
        [_raw(_LINES[0], 100.0), _raw(_LINES[1], 112.0, x=200.0)],  # 別の列
        _pair(rotation=90),
        [_raw(_LINES[0], 100.0)],
        [
            _raw(_LINES[0], 100.0),
            _raw(_LINES[1], 112.0, dict_match=DictMatch("a", "b")),
        ],
    ],
    ids="rule bold color inline gap column rotated single replaced".split(),
)
def test_other_selections_are_refused(els):
    s, _page = _session(*els)
    ids = [e.id for e in els]
    assert call(s, "selectRegion", drawnIds=ids)["reflow"] is False
    with pytest.raises(ValueError):
        _reflow(s, els, 40, 200)
    assert not s.undo.canUndo()


@pytest.mark.parametrize(
    "rule,joins",
    [
        (dict(kind="line", y=104), False),
        (dict(kind="bar", y=104), False),  # 細い四角で描いた罫線
        (dict(kind="frame", y=104), False),  # 下の行を囲む枠の上の辺
        (dict(kind="path", y=104), False),  # 1 つのパスにまとまった罫線
        (dict(kind="arc", y=104), True),  # 両端だけが同じ高さの弧
        (dict(kind="arc", y=104, bulge=0), False),  # 曲線の命令で書いた、まっすぐな線
        (dict(kind="arc", y=104, stroke=None), True),  # 塗りだけの弧
        (dict(kind="fill", y=104), True),  # 枠の無い背景の塗り
        (dict(kind="line", y=101.5), True),  # 上の行の下線
        (dict(kind="line", y=130), True),  # 2 行の外
        (dict(kind="line", y=104, w=15), True),  # 文字の幅の半分に届かない
        (dict(kind="line", y=104, x=300), True),  # 別の列
        (dict(kind="line", y=104, w=8, repeat=5), False),  # 列ごとに分かれた罫線
        (dict(kind="bar", y=104, w=2, repeat=10, step=4), False),  # 点線
    ],
    ids="line bar frame path arc flat_curve filled_arc fill underline outside short column pieces dots".split(),
)
def test_rule_between_the_lines_blocks_joining(rule, joins):
    """表の別々の行を、罫線をまたいでつながない (選んだのは文字だけ)。"""
    y, x, w = rule["y"], rule.get("x", 40), rule.get("w", 40)
    if rule["kind"] == "line":
        el = LineElement(bbox=Rect(x, y, w, 0), x0=x, y0=y, x1=x + w, y1=y)
    elif rule["kind"] == "arc":
        top, end = y - rule.get("bulge", 12), x + w
        d = f"M{x},{y} C{x + 10},{top} {end - 10},{top} {end},{y}"
        el = PathElement(
            bbox=Rect(x, top, w, y - top), d=d, stroke=rule.get("stroke", "#000000")
        )
    elif rule["kind"] == "path":
        el = PathElement(
            bbox=Rect(x, 90, w, 30),
            d=f"M{x},90 H{x + w} M{x},{y} H{x + w} M{x},120 H{x + w}",
        )
    else:
        box = Rect(x, y, w, 0.5 if rule["kind"] == "bar" else 14)
        framed = rule["kind"] == "frame"
        color = dict(stroke="#000000" if framed else None, fill="#cccccc")
        el = RectElement(bbox=box, rect=box, **color)
    step = rule.get("step", w)
    rules = [
        clone_for_paste([el], i * step, 0, 0)[0] for i in range(rule.get("repeat", 1))
    ]
    els = _pair()
    s, _page = _session(*els, *rules)
    ids = [e.id for e in els]
    assert call(s, "selectRegion", drawnIds=ids)["reflow"] is joins
    if joins:
        assert _reflow(s, els, 40, 130)["joined"] == 2
    else:
        with pytest.raises(ValueError):
            _reflow(s, els, 40, 130)


def test_font_name_difference_does_not_block_joining():
    """表に無い書体は、英数字だけの行が別の書体名になる。"""
    els = [_raw("騰落率", 100.0), _raw("(%)", 112.0, w=15.0)]
    els[1].font_family = "Arial"
    s, _page = _session(*els)
    _reflow(s, els, 40, 100)
    assert els[0].text == "騰落率(%)"


def test_joined_text_is_not_joined_again():
    els = [*_pair(), _raw("運用報告", 124.0)]
    s, _page = _session(*els)
    _reflow(s, els[:2], 40, 80)
    ids = [els[0].id, els[2].id]
    assert call(s, "selectRegion", drawnIds=ids)["reflow"] is False


def test_move_scale_copy_and_transfer():
    els = _pair()
    s, page = _session(*els)
    dst = Page(1, 500, 500)
    s.docs[0].pages.append(dst)
    _reflow(s, els, 40, 130)
    head = els[0]
    call(s, "moveElements", elIds=[head.id], dx=10, dy=20)
    assert _svg_ys(page) == [126.0]
    res = call(s, "scaleElements", elIds=[head.id], ox=50, oy=111, sx=2, sy=2)
    assert res["reflow"] is True and head.font_size == 20
    assert len(text_wrap.element_lines(head)) == 1
    call(s, "copyElements", elIds=[head.id])
    assert call(s, "pasteElements")["reflow"] is True
    clone = page.live_elements()[-1]
    assert clone.reflow and clone.dict_revert is None
    assert not text_style.is_raw_edited(clone)
    call(s, "cutElements", elIds=[head.id])
    call(s, "pasteElements", page=1)
    call(s, "revertText", page=1, elId=head.id)
    assert [e.text for e in dst.live_elements()] == list(_LINES)


def test_joining_drops_a_cut_that_holds_a_hidden_line():
    els = _pair()
    s, _page = _session(*els)
    call(s, "cutElements", elIds=[els[1].id])
    _reflow(s, els, 40, 130)
    assert s.clipboard is None


# ── 引数の検査 ──


def test_width_stays_in_the_page_and_wide_enough_for_one_character():
    el = _joined_word()
    s, _page = _session(el)
    assert _reflow(s, [el], 40, 900)["bbox"]["w"] == 460
    assert _reflow(s, [el], 40, 41)["bbox"] == {"x": 40, "y": 91, "w": 10, "h": 24}
    box = _reflow(s, [el], 49, 50)["bbox"]  # 左の辺を引いたら右の辺を動かさない
    assert (box["x"], box["w"]) == (40, 10)


@pytest.mark.parametrize("bad", [None, "1", True, float("nan")])
def test_bad_numbers_are_refused(bad):
    el = _joined_word()
    s, _page = _session(el)
    with pytest.raises(ValueError):
        _reflow(s, [el], 40, bad)


def test_locked_page_and_missing_element_are_refused():
    el = _joined_word()
    s, page = _session(el)
    with pytest.raises(ValueError):
        call(s, "reflowText", elIds=[-1], x0=40, x1=100)
    page.elements.append(_raw("透明な文字", 300.0, invisible=True))
    assert rpc_common.is_move_blocked(page)
    with pytest.raises(ValueError):
        _reflow(s, [el], 40, 100)
    assert call(s, "selectRegion", drawnIds=[el.id])["reflow"] is False


def test_fixed_size_is_kept():
    el = _joined_word()
    el.manual_style = ManualStyle(size=12.0)
    s, _page = _session(el)
    pitch = text_style.draw_pitch(el)
    _reflow(s, [el], 40, 200)
    assert text_wrap.element_layout(el) == ([el.text], 12.0)
    assert (el.font_size, text_style.draw_pitch(el)) == (10.0, pitch)


@pytest.mark.parametrize(
    "x1, reflow, ys",
    [
        (70, False, [100, 124, 148, 172]),  # 元の 2 行より多い: 元の 1 行目から下へ
        (400, True, [106]),  # 元より少ない: 元の 2 行の真ん中
    ],
)
def test_fixed_size_lines_start_from_the_original_first_line(x1, reflow, ys):
    """行の間隔は決めた大きさの比で広がるが、1 行目の位置は元の行の間隔で決まる。"""
    el = _joined_word()
    el.manual_style = ManualStyle(size=20.0)
    s, page = _session(el)
    if reflow:
        _reflow(s, [el], 40, x1)
    assert _svg_ys(page)[: len(ys)] == ys


# ── 抽出した文字 (字幅の詰まった書体) ──


def test_narrow_font_keeps_its_line_count_and_fits_at_its_real_width(tmp_path):
    """見積もりの字幅は実際より広い。補正しないと、つないだだけで 2 行が 3 行になる。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=500, height=500)
    for i, t in enumerate(("Illustrated little fill", "filling still initial")):
        pg.insert_text((40, 100 + 12 * i), t, fontname="helv", fontsize=10)
    path = tmp_path / "narrow.pdf"
    doc.save(path)
    doc.close()
    s, _page = _session()
    s.docs[0] = pdf_engine.load_document(str(path))
    els = [e for e in s.page(0, 0).elements if isinstance(e, TextElement)]
    assert len(els) == 2
    widths = [e.bbox.w for e in els]
    x = els[0].bbox.x
    _reflow(s, els, x, x + max(widths) + 1)
    assert len(text_wrap.element_lines(els[0])) == 2
    _reflow(s, els[:1], x, x + sum(widths) + 6)
    assert len(text_wrap.element_lines(els[0])) == 1
