"""左右の辺で行を分け直す (`ReflowCommand` / `reflowText`): 字を伸ばさず、箱の幅だけを変える。"""

import re

import pymupdf
import pytest
from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from engine import pdf_engine
from export import pdf_layout, svg_exporter
from model import text_style, text_wrap
from model.document import Document, Page
from model.elements import (
    DictMatch,
    LineElement,
    ManualStyle,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from web import rpc_common, rpc_methods
from web.commands import clone_for_paste
from web.rpc_common import WebSession
from web.undo_stack import UndoStack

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
        wrap_first_baseline=100,
        line_pitch=12,
    )


def _session(tmp_path, *els, words=()):
    s = WebSession(DictionaryStore(tmp_path / "d.json"), UndoStack())
    for source, target, joined in words:
        s.store.add(source, target, joined=joined)
    page = Page(index=0, width_pt=500, height_pt=500, elements=list(els))
    s.docs.append(Document(source_path="a.pdf", pages=[page]))
    return s, page


def _call(s, method, **args):
    return rpc_methods.dispatch(s, method, {"fileIndex": 0, "pageInFile": 0, **args})


def _reflow(s, els, x0, x1):
    return _call(s, "reflowText", elIds=[e.id for e in els], x0=x0, x1=x1)


def _svg_ys(page):
    svg = svg_exporter.page_to_svg(page)
    spans = re.findall(r'<tspan x="[^"]*" y="([^"]*)"', svg)
    return [float(v) for v in spans or re.findall(r'<text x="[^"]*" y="([^"]*)"', svg)]


# ── 辞書で置き換えた文字 ──


def test_widening_makes_one_centered_line(tmp_path):
    el = _joined_word()
    s, page = _session(tmp_path, el)
    assert text_wrap.element_lines(el) == ["外国債券投資", "信託運用報告"]
    res = _reflow(s, [el], 40, 170)
    assert text_wrap.element_layout(el) == ([el.text], 10.0)
    assert el.stretch_x == 1.0 and (el.bbox.x, el.bbox.w) == (40, 130)
    assert _svg_ys(page) == [106.0]  # 100 と 112 の真ん中
    assert res["reflow"] is True and res["bbox"]["w"] == 130


def test_narrowing_adds_lines_and_keeps_the_size(tmp_path):
    el = _joined_word()
    s, page = _session(tmp_path, el)
    _reflow(s, [el], 40, 80)
    lines, size = text_wrap.element_layout(el)
    assert (len(lines), size) == (3, 10.0)
    assert _svg_ys(page) == [100, 112, 124]  # 1 行目の位置から下へ増える
    assert text_wrap.element_overflow(el) == "height_overflow"


def test_same_line_count_keeps_the_place(tmp_path):
    el = _joined_word()
    s, page = _session(tmp_path, el)
    before = _svg_ys(page)
    _reflow(s, [el], 40, 104)
    assert _svg_ys(page) == before == [100, 112]


def test_one_line_can_be_narrowed_back(tmp_path):
    el = _joined_word()
    s, page = _session(tmp_path, el)
    _reflow(s, [el], 40, 170)
    _reflow(s, [el], 40, 100)
    assert _svg_ys(page) == [100, 112]


@pytest.mark.parametrize("x1", [80, 104, 170])
def test_pdf_and_svg_agree(tmp_path, x1):
    el = _joined_word()
    s, page = _session(tmp_path, el)
    _reflow(s, [el], 40, x1)
    ops = pdf_layout._text_ops(el, svg_exporter.sanitize_color)
    assert [op.y for op in ops] == pytest.approx(_svg_ys(page))


def test_dict_revert_returns_to_the_original_place(tmp_path):
    els = _pair()
    s, _page = _session(tmp_path, *els, words=[("".join(_LINES), "合計" * 6, True)])
    _call(s, "reapplyDictPage")
    old = els[0].dict_revert.bbox
    _reflow(s, [els[0]], 40, 200)
    _call(s, "revertDictMatch", elId=els[0].id)
    assert (els[0].text, els[0].bbox, els[0].reflow) == (_LINES[0], old, False)
    assert not els[1].deleted
    _call(s, "undo")
    assert els[0].reflow and els[0].bbox.w == 160


# ── 元からある文字 ──


def test_raw_lines_join_into_one_line(tmp_path):
    els = _pair()
    s, page = _session(tmp_path, *els)
    ids = [e.id for e in els]
    assert _call(s, "selectRegion", drawnIds=ids)["reflow"] is True
    res = _reflow(s, els, 40, 130)
    head = els[0]
    assert res["elIds"] == [head.id]
    assert text_wrap.element_lines(head) == ["外国債券投資信託"]
    assert _svg_ys(page) == [106.0]
    assert "textLength" not in svg_exporter.page_to_svg(page)
    _call(s, "undo")
    assert [e.text for e in page.live_elements()] == list(_LINES)
    assert head.dict_revert is None and not head.reflow
    _call(s, "redo")
    assert page.live_elements() == [head]


def test_joining_at_the_same_width_keeps_the_lines(tmp_path):
    els = _pair()
    s, page = _session(tmp_path, *els)
    _reflow(s, els, 40, 80.5)
    assert text_wrap.element_lines(els[0]) == list(_LINES)
    assert _svg_ys(page) == [100, 112]


def test_joined_text_counts_as_an_edit_not_a_removal(tmp_path):
    els = _pair()
    s, _page = _session(tmp_path, *els)
    _reflow(s, els, 40, 130)
    assert _call(s, "removedList")["removed"] == []
    row = _call(s, "editedList")["edited"][0]
    assert (row["elId"], row["joined"]) == (els[0].id, True)
    assert _call(s, "editableText", elId=els[0].id)["canRevert"] is True


def test_revert_text_brings_the_lines_back_in_one_step(tmp_path):
    els = _pair()
    s, page = _session(tmp_path, *els)
    _call(s, "editText", elId=els[0].id, scope="one", changes={"text": "国内債券"})
    _reflow(s, els, 40, 130)
    assert els[0].text == "国内債券投資信託"
    assert els[0].original_text == "外国債券投資信託"
    _call(s, "revertText", elId=els[0].id)
    assert [e.text for e in page.live_elements()] == list(_LINES)
    assert els[0].original_text == _LINES[0]
    assert not text_style.is_raw_edited(els[0])
    _call(s, "undo")
    assert els[0].text == "国内債券投資信託" and els[1].deleted


def test_joined_text_is_still_replaced_and_reverted(tmp_path):
    els = _pair()
    s, page = _session(tmp_path, *els, words=[("".join(_LINES), "Funds", True)])
    _reflow(s, els, 40, 130)
    assert _call(s, "reapplyDictPage")["count"] == 1
    assert els[0].text == "Funds"
    _call(s, "revertDictMatch", elId=els[0].id)
    assert [e.text for e in page.live_elements()] == list(_LINES)
    assert els[0].original_text == _LINES[0]


def test_dictionary_does_not_fold_more_lines_into_a_joined_text(tmp_path):
    els = [*_pair(), _raw("運用報告", 124.0)]
    word = "".join(_LINES) + "運用報告"
    s, _page = _session(tmp_path, *els, words=[(word, "Report", True)])
    _reflow(s, els[:2], 40, 130)
    assert dict_apply.plan_replacements(s.page(0, 0), s.store) == []


@pytest.mark.parametrize(
    "tops,want",
    [
        (("Net", "sales"), "Net sales"),
        (("売上高 (Net", "sales) の推移"), "売上高 (Net sales) の推移"),
        (("基準価額", "NAV"), "基準価額NAV"),
        (("10,", "000口"), "10,000口"),
    ],
)
def test_join_puts_a_space_only_between_latin_words(tmp_path, tops, want):
    els = [_raw(t, 100.0 + 12 * i, w=60.0) for i, t in enumerate(tops)]
    s, _page = _session(tmp_path, *els)
    _reflow(s, els, 40, 300)
    assert els[0].text == want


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
def test_other_selections_are_refused(tmp_path, els):
    s, _page = _session(tmp_path, *els)
    ids = [e.id for e in els]
    assert _call(s, "selectRegion", drawnIds=ids)["reflow"] is False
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
        (dict(kind="fill", y=104), True),  # 枠の無い背景の塗り
        (dict(kind="line", y=101.5), True),  # 上の行の下線
        (dict(kind="line", y=130), True),  # 2 行の外
        (dict(kind="line", y=104, w=15), True),  # 文字の幅の半分に届かない
        (dict(kind="line", y=104, x=300), True),  # 別の列
        (dict(kind="line", y=104, w=8, repeat=5), False),  # 列ごとに分かれた罫線
        (dict(kind="bar", y=104, w=2, repeat=10, step=4), False),  # 点線
    ],
    ids="line bar frame path fill underline outside short column pieces dots".split(),
)
def test_rule_between_the_lines_blocks_joining(tmp_path, rule, joins):
    """表の別々の行を、罫線をまたいでつながない (選んだのは文字だけ)。"""
    y, x, w = rule["y"], rule.get("x", 40), rule.get("w", 40)
    if rule["kind"] == "line":
        el = LineElement(bbox=Rect(x, y, w, 0), x0=x, y0=y, x1=x + w, y1=y)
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
    s, _page = _session(tmp_path, *els, *rules)
    ids = [e.id for e in els]
    assert _call(s, "selectRegion", drawnIds=ids)["reflow"] is joins
    if joins:
        assert _reflow(s, els, 40, 130)["joined"] == 2
    else:
        with pytest.raises(ValueError):
            _reflow(s, els, 40, 130)


def test_font_name_difference_does_not_block_joining(tmp_path):
    """表に無い書体は、英数字だけの行が別の書体名になる。"""
    els = [_raw("騰落率", 100.0), _raw("(%)", 112.0, w=15.0)]
    els[1].font_family = "Arial"
    s, _page = _session(tmp_path, *els)
    _reflow(s, els, 40, 100)
    assert els[0].text == "騰落率(%)"


def test_joined_text_is_not_joined_again(tmp_path):
    els = [*_pair(), _raw("運用報告", 124.0)]
    s, _page = _session(tmp_path, *els)
    _reflow(s, els[:2], 40, 80)
    ids = [els[0].id, els[2].id]
    assert _call(s, "selectRegion", drawnIds=ids)["reflow"] is False


def test_move_scale_copy_and_transfer(tmp_path):
    els = _pair()
    s, page = _session(tmp_path, *els)
    dst = Page(index=1, width_pt=500, height_pt=500)
    s.docs[0].pages.append(dst)
    _reflow(s, els, 40, 130)
    head = els[0]
    _call(s, "moveElements", elIds=[head.id], dx=10, dy=20)
    assert _svg_ys(page) == [126.0]
    res = _call(s, "scaleElements", elIds=[head.id], ox=50, oy=111, sx=2, sy=2)
    assert res["reflow"] is True and head.font_size == 20
    assert len(text_wrap.element_lines(head)) == 1
    _call(s, "copyElements", elIds=[head.id])
    assert _call(s, "pasteElements")["reflow"] is True
    clone = page.live_elements()[-1]
    assert clone.reflow and clone.dict_revert is None
    assert not text_style.is_raw_edited(clone)
    _call(s, "cutElements", elIds=[head.id])
    rpc_methods.dispatch(s, "pasteElements", {"fileIndex": 0, "pageInFile": 1})
    rpc_methods.dispatch(
        s, "revertText", {"fileIndex": 0, "pageInFile": 1, "elId": head.id}
    )
    assert [e.text for e in dst.live_elements()] == list(_LINES)


def test_joining_drops_a_cut_that_holds_a_hidden_line(tmp_path):
    els = _pair()
    s, _page = _session(tmp_path, *els)
    _call(s, "cutElements", elIds=[els[1].id])
    _reflow(s, els, 40, 130)
    assert s.clipboard is None


# ── 引数の検査 ──


def test_width_stays_in_the_page_and_wide_enough_for_one_character(tmp_path):
    el = _joined_word()
    s, _page = _session(tmp_path, el)
    assert _reflow(s, [el], 40, 900)["bbox"]["w"] == 460
    assert _reflow(s, [el], 40, 41)["bbox"] == {"x": 40, "y": 91, "w": 10, "h": 24}
    box = _reflow(s, [el], 49, 50)["bbox"]  # 左の辺を引いたら右の辺を動かさない
    assert (box["x"], box["w"]) == (40, 10)


@pytest.mark.parametrize("bad", [None, "1", True, float("nan")])
def test_bad_numbers_are_refused(tmp_path, bad):
    el = _joined_word()
    s, _page = _session(tmp_path, el)
    with pytest.raises(ValueError):
        _reflow(s, [el], 40, bad)


def test_locked_page_and_missing_element_are_refused(tmp_path):
    el = _joined_word()
    s, page = _session(tmp_path, el)
    with pytest.raises(ValueError):
        _call(s, "reflowText", elIds=[-1], x0=40, x1=100)
    page.elements.append(_raw("透明な文字", 300.0, invisible=True))
    assert rpc_common.is_move_blocked(page)
    with pytest.raises(ValueError):
        _reflow(s, [el], 40, 100)
    assert _call(s, "selectRegion", drawnIds=[el.id])["reflow"] is False


def test_fixed_size_is_kept(tmp_path):
    el = _joined_word()
    el.manual_style = ManualStyle(size=12.0)
    s, _page = _session(tmp_path, el)
    _reflow(s, [el], 40, 200)
    assert text_wrap.element_layout(el) == ([el.text], 12.0)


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
    s, _page = _session(tmp_path)
    s.docs[0] = pdf_engine.load_document(str(path))
    els = [e for e in s.page(0, 0).elements if isinstance(e, TextElement)]
    assert len(els) == 2
    widths = [e.bbox.w for e in els]
    x = els[0].bbox.x
    _reflow(s, els, x, x + max(widths) + 1)
    assert len(text_wrap.element_lines(els[0])) == 2
    _reflow(s, els[:1], x, x + sum(widths) + 6)
    assert len(text_wrap.element_lines(els[0])) == 1
