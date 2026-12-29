"""編集の操作 (`web/commands.py`)・Undo の履歴・図形の座標の計算 (`geometry_ops`)。

どの操作にも共通する約束 (取り消しで丸ごと元に戻り、やり直しで同じ結果になる) は、先頭の
`_OPERATIONS` の表で確かめる。操作を増やしたら表に行を足す。
"""

import copy
import re

import pytest
from export import svg_exporter
from model import text_wrap
from model.document import Page
from model.elements import (
    DictMatch,
    DictRevertInfo,
    ImageElement,
    LineElement,
    ManualStyle,
    PathElement,
    Rect,
    RectElement,
)
from model.geometry_ops import AxisMap, map_path_d
from web.commands import (
    MoveCommand,
    ReplaceTextCommand,
    RevertDictMatchCommand,
    ScaleCommand,
    TransferCommand,
    UpdateCoverCommand,
    clone_for_paste,
    fit_move,
)
from web.undo_stack import MAX_UNDO_DEPTH, UndoStack

from .builders import call, open_session, text
from .test_pdf_layout import _KINDS, _el

_BOX = {"x": 150, "y": 200, "w": 60, "h": 30}


def _path():
    return PathElement(bbox=Rect(0, 0, 10, 0), d="M0,0 L10,0 Z", stroke_width=2)


def _image():
    box = Rect(20, 20, 10, 10)
    return ImageElement(bbox=box, rect=box, clip_d="M20,20 L30,30 Z")


# ---- 取り消しとやり直し ----


@pytest.fixture
def s():
    """2 ページの文書。1 ページ目の要素は、番号の順に
    0-1: 折り返した 2 行、2: 1 行の語、3: 線、4: 枠線、5: 図形、6: 画像、7: 追加した文字。"""
    box = Rect(40, 200, 60, 30)
    els = [
        text("外国債券", 40, 100, size=10, w=80),
        text("投資信託", 40, 112, size=10, w=80),
        text("合計", 40, 150, size=10, w=80),
        LineElement(bbox=Rect(40, 170, 80, 0), x0=40, y0=170, x1=120, y1=170),
        RectElement(bbox=box, rect=box, manual_border=True),
        _path(),
        _image(),
    ]
    s = open_session(Page(0, 300, 300, elements=els), Page(1, 300, 300))
    s.store.add("外国債券投資信託", "Funds", joined=True)
    s.store.add("合計", "Total")
    call(s, "addCover", rect=_BOX, text="追加した文字")
    s.undo.clear()
    return s


def _ids(s, *index):
    return [s.docs[0].pages[0].elements[i].id for i in index]


# 前もって行う操作 (元に戻す対象の外)
def _replaced(s):
    call(s, "reapplyDictPage")


def _edited(s):
    changes = {"text": "計", "size": 8}
    call(s, "editText", elId=_ids(s, 2)[0], scope="one", changes=changes)


def _edited_and_replaced(s):
    _edited(s)
    _replaced(s)


def _joined(s):
    call(s, "reflowText", elIds=_ids(s, 0, 1), x0=40, x1=200)


def _deleted(s):
    call(s, "applyDelete", elIds=_ids(s, 2, 3))


def _boxed(s):
    """1 行の語 (2) を、枠線付きの矩形 1 つのセルで囲む (動かすと線に分けて枠を切る)。"""
    b = s.docs[0].pages[0].elements[2].bbox
    r = Rect(b.x - 5, b.y - 5, b.w + 10, b.h + 10)
    s.docs[0].pages[0].elements.append(RectElement(bbox=r, rect=r, stroke="#000000"))


def _copied(s):
    call(s, "copyElements", elIds=_ids(s, 0, 3))


def _cut_replaced(s):
    _replaced(s)
    call(s, "cutElements", elIds=_ids(s, 0, 3))


_TEXT_CHANGES = {"text": "直した", "family": "Meiryo", "size": 14, "bold": True}

_OPERATIONS = {
    "delete": (None, "applyDelete", lambda s: {"elIds": _ids(s, 0, 3)}),
    "delete region": (None, "deleteRegion", lambda s: {"rect": _BOX}),
    "cut region": (
        _boxed,
        "deleteRegion",
        lambda s: {"rect": {"x": 60, "y": 130, "w": 20, "h": 60}, "textOnly": False},
    ),
    "restore": (_deleted, "restoreElements", lambda s: {"elIds": _ids(s, 2)}),
    "replace": (None, "reapplyDictPage", lambda s: {}),
    "revert replace": (_replaced, "revertDictMatch", lambda s: {"elId": _ids(s, 0)[0]}),
    "edit text": (
        None,
        "editText",
        lambda s: {"elId": _ids(s, 2)[0], "scope": "one", "changes": _TEXT_CHANGES},
    ),
    "edit cover": (
        None,
        "editText",
        lambda s: {"elId": _ids(s, 7)[0], "scope": "one", "changes": _TEXT_CHANGES},
    ),
    "revert text": (_edited, "revertText", lambda s: {"elId": _ids(s, 2)[0]}),
    "move": (
        None,
        "moveElements",
        lambda s: {"elIds": _ids(s, 0, 3, 5, 6), "dx": 5, "dy": 9},
    ),
    "move replaced": (
        _replaced,
        "moveElements",
        lambda s: {"elIds": _ids(s, 0), "dx": 5, "dy": 9},
    ),
    "move in drawn cell": (
        _boxed,
        "moveElements",
        lambda s: {"elIds": _ids(s, 2), "dx": 5, "dy": 9},
    ),
    "scale": (
        _edited_and_replaced,
        "scaleElements",
        lambda s: {
            "elIds": _ids(s, 0, 2, 3, 4, 5, 6, 7),
            "ox": 0,
            "oy": 0,
            "sx": 1.4,
            "sy": 1.2,
        },
    ),
    "join lines": (
        None,
        "reflowText",
        lambda s: {"elIds": _ids(s, 0, 1), "x0": 40, "x1": 200},
    ),
    "revert joined": (_joined, "revertText", lambda s: {"elId": _ids(s, 0)[0]}),
    "move cover": (
        None,
        "updateCover",
        lambda s: {"elId": _ids(s, 7)[0], "rect": {**_BOX, "x": 100, "h": 50}},
    ),
    "reword cover": (
        None,
        "updateCover",
        lambda s: {"elId": _ids(s, 7)[0], "text": "変えた"},
    ),
    "border": (
        None,
        "updateBorder",
        lambda s: {"elId": _ids(s, 4)[0], "rect": _BOX, "color": "#ff0000", "width": 3},
    ),
    "add border": (None, "addBorder", lambda s: {"rect": _BOX}),
    "add cover": (None, "addCover", lambda s: {"rect": _BOX, "text": "追加"}),
    "paste copy": (_copied, "pasteElements", lambda s: {"page": 1}),
    "paste cut": (_cut_replaced, "pasteElements", lambda s: {"page": 1}),
}


@pytest.mark.parametrize(
    "prepare,method,args", _OPERATIONS.values(), ids=_OPERATIONS.keys()
)
def test_undo_restores_everything_and_redo_repeats(s, prepare, method, args):
    """書き出しに出ない項目 (戻すための控えなど) も含めて比べる。"""

    def state():
        return copy.deepcopy([p.elements for p in s.docs[0].pages])

    if prepare is not None:
        prepare(s)
    before = state()
    call(s, method, **args(s))
    after = state()
    assert after != before
    # 別のページにいる利用者へ、どのページの操作を取り消したかを知らせる
    assert call(s, "undo")["pages"]
    assert state() == before
    call(s, "redo")
    assert state() == after


# ---- Undo の履歴 ----


class _Cmd:
    """実行を `log` に残すだけの操作 (+ = redo、- = undo)。"""

    def __init__(self, name, log=None, pages=()):
        self.name = name
        self.log = [] if log is None else log
        self.pages = pages

    def redo(self):
        self.log.append("+" + self.name)

    def undo(self):
        self.log.append("-" + self.name)


def test_push_runs_the_command_and_undo_redo_return_it():
    st, log = UndoStack(), []
    assert st.undo() is None and st.redo() is None
    c = _Cmd("a", log)
    st.push(c)
    assert log == ["+a"] and st.canUndo() and not st.canRedo()
    assert st.undo() is c and st.undo() is None
    assert log == ["+a", "-a"] and not st.canUndo() and st.canRedo()
    assert st.redo() is c and st.redo() is None
    assert log == ["+a", "-a", "+a"]


def test_macro_collapses_to_single_step():
    st, log = UndoStack(), []
    with st.macro():
        for name in "abc":
            st.push(_Cmd(name, log))
    assert log == ["+a", "+b", "+c"]
    st.undo()  # 1 回で、逆の順に全部戻る
    assert log[-3:] == ["-c", "-b", "-a"]
    assert not st.canUndo() and st.canRedo()
    st.redo()
    assert log[-3:] == ["+a", "+b", "+c"]


def test_empty_macro_not_pushed():
    st = UndoStack()
    with st.macro():
        pass
    assert not st.canUndo()


def test_macro_is_closed_when_an_operation_fails():
    """途中で失敗しても、後の操作をまとめに入れ続けない。"""
    st, log = UndoStack(), []
    with pytest.raises(ValueError), st.macro():
        st.push(_Cmd("a", log))
        raise ValueError
    st.push(_Cmd("b", log))
    st.undo()
    st.undo()
    assert log == ["+a", "+b", "-b", "-a"]


def test_new_push_truncates_redo_branch():
    st, log = UndoStack(), []
    st.push(_Cmd("a", log))
    st.push(_Cmd("b", log))
    st.undo()
    assert st.canRedo()
    st.push(_Cmd("c", log))  # b のやり直しは捨てる
    assert not st.canRedo()
    st.undo()
    st.undo()
    assert log[-2:] == ["-c", "-a"]


def test_macro_pages_concatenate_without_duplicates():
    p, q, r = object(), object(), object()
    st = UndoStack()
    with st.macro():
        for pages in ((p, q), (q, r), ()):
            st.push(_Cmd("a", pages=pages))
    assert st.undo().pages == (p, q, r)


def test_undo_stack_drops_the_oldest_beyond_the_depth_limit():
    """履歴は操作の前後の要素を持つので、際限なく積むとメモリが増え続ける。"""
    st, log = UndoStack(), []
    for i in range(MAX_UNDO_DEPTH + 50):
        st.push(_Cmd(str(i), log))
    undone = 0
    while st.undo() is not None:
        undone += 1
    assert undone == MAX_UNDO_DEPTH
    assert log[-1] == "-50"  # 残っていた中で最も古いもの


# ---- 辞書の置換と「戻す」 ----


def _wrapped_pair(x=50, z=(0, 0)):
    """折り返した 2 行 (商品 / 名称) を「Product」へ置換し、2 行目を隠した状態。"""
    top = text("商品", x, 40, w=20, z=z[0])
    bottom = text("名称", x, 52, w=20, z=z[1])
    ReplaceTextCommand(
        _page(top, bottom),
        top,
        DictMatch(source="商品名称", target="Product"),
        extras=[bottom],
        layout=dict(
            bbox=Rect(x, 28, 20, 24),
            wrap_align="left",
            origin_y=52.0,
            line_pitch=12.0,
            wrap_line_count=2,
        ),
    ).redo()
    bottom.deleted = True
    return top, bottom


def _wrap_info(el):
    return el.line_pitch, el.wrap_line_count


def test_replace_command_keeps_what_is_needed_to_revert():
    top, bottom = _wrapped_pair()
    assert top.dict_revert == DictRevertInfo(
        text="商品",
        bbox=Rect(50, 28, 20, 12),
        wrap_align=None,
        origin_x=50,
        origin_y=40,
        extra_ids=[bottom.id],
        original_text="商品",
    )


def test_revert_undo_keeps_an_extra_that_was_not_deleted():
    """戻す前から見えていた後続行は、戻しを取り消しても隠さない。"""
    top, bottom = _wrapped_pair()
    bottom.deleted = False
    top.dict_revert.original_text = None  # 控えに無ければ、元の文言の項目には触らない
    top.original_text = "控えに無い"
    cmd = RevertDictMatchCommand(_page(top, bottom), top, [bottom])
    cmd.redo()
    assert not bottom.deleted and top.original_text == "控えに無い"
    cmd.undo()
    assert not bottom.deleted


def test_chained_replace_reverts_to_the_first_text():
    """A→B→C と置換が続いても、1 回の「戻す」で最初の原文と隠した行へ戻る。

    2 回目の置換で控えを上書きすると、戻し先が途中の訳語になり、原文に戻れなくなる。
    """
    top, bottom = _wrapped_pair()
    page = _page(top, bottom)
    ReplaceTextCommand(page, top, DictMatch(source="Product", target="製品")).redo()
    assert top.dict_revert.text == "商品"
    assert top.dict_revert.extra_ids == [bottom.id]
    assert _wrap_info(top) == (12, 2)

    RevertDictMatchCommand(_page(top, bottom), top, [bottom]).redo()
    assert (top.text, top.dict_match, top.dict_revert) == ("商品", None, None)
    assert (top.bbox, top.origin_y) == (Rect(50, 28, 20, 12), 40)
    assert _wrap_info(top) == (None, None)
    assert not bottom.deleted


# 2 行を別々に置き換えてから、もう一度まとめて置き換えたときの「戻す」


def _twice_replaced():
    """「外国債券」「投資信託」を 1 行ずつ置き換え、続けて 2 行を 1 語にまとめたページ。"""
    lines = [text("外国債券", 40, 100, w=80), text("投資信託", 40, 112, w=80)]
    s = open_session(Page(0, 300, 300, elements=list(lines)), Page(1, 300, 300))
    for source, target in (("外国債券", "外債"), ("投資信託", "投信")):
        s.store.add(source, target)
    call(s, "reapplyDictPage")
    s.store.add("外債投信", "Funds", joined=True)
    call(s, "reapplyDictPage")
    assert (lines[0].text, lines[1].deleted) == ("Funds", True)
    return s, lines


def test_revert_brings_back_a_line_hidden_by_the_second_replace():
    s, (first, second) = _twice_replaced()
    call(s, "revertDictMatch", elId=first.id)
    assert (first.text, first.deleted) == ("外国債券", False)
    assert (second.text, second.deleted) == ("投信", False)
    assert call(s, "removedList")["removed"] == []
    call(s, "undo")
    assert (first.text, second.deleted) == ("Funds", True)


def _cut_and_paste(s, ids):
    call(s, "cutElements", elIds=ids)
    call(s, "pasteElements", page=1)


@pytest.mark.parametrize(
    "operate",
    [
        lambda s, ids: call(s, "moveElements", elIds=ids, dx=30, dy=20),
        lambda s, ids: call(s, "scaleElements", elIds=ids, ox=0, oy=0, sx=1.5, sy=1.2),
        lambda s, ids: call(s, "rotateElements", elIds=ids),
        lambda s, ids: call(s, "rotatePage", turn=90),
        _cut_and_paste,
    ],
    ids=["move", "scale", "rotate", "rotate page", "cut and paste"],
)
def test_reverting_line_by_line_after_moving(operate):
    """まとめた文字を動かした後に 1 行ずつ戻すと、初めの 2 行を動かしたのと同じ所に出る。"""
    s, replaced = _twice_replaced()
    operate(s, [replaced[0].id])
    page = next(i for i, p in enumerate(s.docs[0].pages) if replaced[0] in p.elements)
    for el in replaced:
        call(s, "revertDictMatch", page=page, elId=el.id)

    plain = [text("外国債券", 40, 100, w=80), text("投資信託", 40, 112, w=80)]
    other = open_session(Page(0, 300, 300, elements=list(plain)), Page(1, 300, 300))
    operate(other, [e.id for e in plain])

    def place(e):
        return e.origin_x, e.origin_y, e.bbox.x, e.bbox.y, e.bbox.w, e.bbox.h

    for got, want in zip(replaced, plain, strict=True):
        assert got.text == want.text
        assert place(got) == pytest.approx(place(want))


def test_moved_lines_stay_above_a_fill_after_revert():
    box = Rect(0, 0, 300, 300)
    fill = RectElement(bbox=box, rect=box, fill="#cccccc", stroke=None, z=50)
    s, lines = _twice_replaced()
    page = s.docs[0].pages[0]
    page.elements.append(fill)
    call(s, "moveElements", elIds=[lines[0].id], dx=5, dy=5)
    call(s, "revertDictMatch", elId=lines[0].id)
    assert page.live_elements() == [fill, *lines]


# ---- 移動 ----


def _page(*els):
    return Page(0, 500, 500, elements=list(els))


def test_move_translates_each_kind():
    t = text("a", 10, 20, w=20)
    ln = LineElement(bbox=Rect(0, 0, 10, 10), x0=0, y0=0, x1=10, y1=10)
    rc = RectElement(bbox=Rect(1, 2, 3, 4), rect=Rect(1, 2, 3, 4))
    pa, im = _path(), _image()
    els = [t, ln, rc, pa, im]
    MoveCommand(_page(*els), els, 5, 7).redo()
    assert (t.origin_x, t.origin_y, t.bbox) == (15, 27, Rect(15, 15, 20, 12))
    assert (ln.x0, ln.y0, ln.x1, ln.y1) == (5, 7, 15, 17)
    assert rc.rect == rc.bbox == Rect(6, 9, 3, 4)
    assert pa.d == "M5,7 L15,7 Z" and pa.bbox == Rect(5, 7, 10, 0)
    assert im.rect == Rect(25, 27, 10, 10) and im.clip_d == "M25,27 L35,37 Z"


def test_move_raises_z_keeping_order():
    a, b, top = (text(name, 0, 10, z=z) for name, z in (("a", 3), ("b", 1), ("c", 10)))
    MoveCommand(_page(a, b, top), [a, b], 1, 1).redo()
    assert (b.z, a.z) == (11, 12)


def test_move_then_revert_stays_at_moved_place():
    top, bottom = _wrapped_pair()
    MoveCommand(_page(top, bottom), [top], 5, 7).redo()
    RevertDictMatchCommand(_page(top, bottom), top, [bottom]).redo()
    assert (top.bbox, top.origin_x, top.origin_y) == (Rect(55, 35, 20, 12), 55, 47)
    assert bottom.bbox == Rect(55, 47, 20, 12)
    assert (bottom.origin_x, bottom.origin_y) == (55, 59)
    assert top.wrap_line_count is None


def test_move_rejects_unknown_path_command():
    """動かせない図形が 1 つでもあれば、ほかの要素も動かさない。"""
    ok = text("a", 10, 20)
    bad = PathElement(bbox=Rect(0, 0, 2, 2), d="M0 0a1 1 0 0 1 2 2")
    with pytest.raises(ValueError):
        MoveCommand(_page(ok, bad), [ok, bad], 5, 7)
    assert ok.origin_x == 10 and bad.d == "M0 0a1 1 0 0 1 2 2"


# ---- ページをまたぐ貼り付け ----


def test_transfer_carries_wrap_followers_and_revert_box():
    top, bottom = _wrapped_pair()
    src, dst = _page(top, bottom), _page()
    TransferCommand(src, dst, [top], 5, 7).redo()
    assert src.elements == [] and dst.elements == [top, bottom]
    assert (top.bbox, top.origin_y) == (Rect(55, 35, 20, 24), 59)
    assert top.dict_revert.bbox == Rect(55, 35, 20, 12)
    assert (bottom.bbox, bottom.origin_x) == (Rect(55, 47, 20, 12), 55)


def test_transfer_puts_elements_on_top_in_their_order():
    a, b = text("a", 10, 20, z=3), text("b", 30, 20, z=5)
    top, bottom = _wrapped_pair(60, z=(4, 6))
    src, dst = _page(a, top, bottom, b), _page(text("x", 0, 10, z=7))
    TransferCommand(src, dst, [b, top], 0, 0).redo()
    assert src.elements == [a]
    # 親の直後にその後続行が来る (z の小さい親から順)
    assert (top.z, bottom.z, b.z) == (8, 9, 10)


def test_clone_for_paste_new_ids_and_no_revert():
    t, _bottom = _wrapped_pair()
    [c] = clone_for_paste([t], 10, 10, top_z=5)
    assert c.id != t.id and c.dict_revert is None and t.dict_revert is not None
    assert (c.text, c.original_text, c.dict_match) == ("Product", "商品", t.dict_match)
    assert (c.origin_x, c.origin_y, c.z) == (60, 62, 6)
    assert (t.origin_x, t.origin_y) == (50, 52)


def test_clone_for_paste_keeps_manual_cover():
    match = DictMatch(source="", target="上書き")
    t = text("上書き", 10, 20, manual_cover=True, invisible=True, dict_match=match)
    [c] = clone_for_paste([t], 0, 0, top_z=0)
    assert c.manual_cover and c.invisible and c.dict_match == match
    assert c is not t and c.dict_match is not match


@pytest.mark.parametrize(
    "box,offset,want",
    [
        (Rect(90, 0, 20, 10), (0, 0), (-10, 0)),  # はみ出した分を押し戻す
        (Rect(0, 0, 10, 10), (10, 10), (10, 10)),
        (Rect(20, 30, 300, 400), (0, 0), (-20, -30)),  # ページより大きければ左上へ
    ],
)
def test_fit_move(box, offset, want):
    assert fit_move(box, Page(0, 100, 100), *offset) == want


# ---- 拡大縮小 ----


def _scale(page, els, ox, oy, sx, sy):
    ScaleCommand(page, els, ox, oy, sx, sy).redo()


def _near(r, x, y, w, h):
    assert (r.x, r.y, r.w, r.h) == pytest.approx((x, y, w, h))


def test_scale_each_kind_keeps_line_widths():
    ln = LineElement(
        bbox=Rect(10, 10, 20, 0), x0=10, y0=10, x1=30, y1=10, width=1.5, z=1
    )
    rc = RectElement(bbox=Rect(10, 10, 20, 10), rect=Rect(10, 10, 20, 10))
    pa, im = _path(), _image()
    above = text("上", 0, 10, z=5)
    _scale(_page(ln, rc, pa, im, above), [ln, rc, pa, im], 10, 10, 2, 3)
    assert (ln.x0, ln.y0, ln.x1, ln.y1, ln.width) == (10, 10, 50, 10, 1.5)
    assert ln.z == 1  # 移動と違い、前後の順は変えない
    _near(rc.rect, 10, 10, 40, 30)
    _near(rc.bbox, 10, 10, 40, 30)
    assert rc.stroke_width == 1.0
    assert pa.d == "M-10,-20 L10,-20 Z" and pa.stroke_width == 2
    _near(im.rect, 30, 40, 20, 30)
    assert im.clip_d == "M30,40 L50,70 Z"


@pytest.mark.parametrize(
    "rect,size",
    [
        (Rect(10, 20, 100, 0.5), (200, 0.5)),  # 横罫
        (Rect(10, 20, 0.5, 100), (0.5, 200)),  # 縦罫
        (Rect(10, 20, 3, 3), (6, 6)),  # QR のセル
        (Rect(10, 20, 100, 5), (200, 10)),  # 帯
    ],
)
def test_thin_filled_rect_keeps_its_thickness(rect, size):
    """塗りだけの細い矩形は罫線なので、線と同じく太さを変えず中心だけ動かす。"""
    rc = RectElement(bbox=rect, rect=rect, stroke=None, fill="#000000")
    _scale(_page(rc), [rc], 10, 10, 2, 2)
    cx, cy = rect.x + rect.w / 2, rect.y + rect.h / 2
    assert rc.rect.x + rc.rect.w / 2 == pytest.approx(10 + (cx - 10) * 2)
    assert rc.rect.y + rc.rect.h / 2 == pytest.approx(10 + (cy - 10) * 2)
    assert (rc.rect.w, rc.rect.h) == pytest.approx(size)
    assert rc.bbox == rc.rect


def _fills(boxes):
    return [RectElement(bbox=r, rect=r, stroke=None, fill="#000000") for r in boxes]


def test_packed_thin_rects_scale_as_one_picture():
    """バーコードや帯を積んだ塗りは罫線ではないので、幅と間隔を同じ比で伸ばす。"""
    bars = _fills(Rect(x, 10, 1, 30) for x in (10, 12, 14, 16, 18))
    _scale(_page(*bars), bars, 10, 10, 3, 1)
    assert [b.rect.x for b in bars] == pytest.approx([10, 16, 22, 28, 34])
    assert [b.rect.w for b in bars] == pytest.approx([3] * 5)


def test_table_rules_keep_their_thickness():
    """行の間隔をあけて並ぶ罫線と、端をつないだ短い罫線は、並んでいても罫線のまま。"""
    rows = [Rect(10, y, 100, 0.5) for y in (10, 18, 26, 34, 42)]
    joined = [Rect(x, 60, 20, 0.5) for x in (10, 30, 50, 70, 90)]
    els = _fills(rows + joined)
    _scale(_page(*els), els, 0, 0, 2, 3)
    assert [e.rect.h for e in els] == pytest.approx([0.5] * 10)
    assert els[0].rect.w == pytest.approx(200)


def test_scaling_back_restores_the_plain_drawing():
    t = _el("short")
    before = svg_exporter._text_to_svg(t)
    page = _page(t)
    for sx, sy in ((3, 7), (0.1, 0.3), (1 / 3 / 0.1, 1 / 7 / 0.3)):
        _scale(page, [t], 0, 0, sx, sy)
    assert t.stretch_x == 1.0
    assert svg_exporter._text_to_svg(t) == before


def test_uniform_scale_does_not_stretch():
    t = _el("wrap", manual_style=ManualStyle(size=9.0))
    _scale(_page(t), [t], 0, 0, 1.5, 1.5)
    assert t.stretch_x == 1.0
    assert t.font_size == pytest.approx(15)
    assert t.line_pitch == pytest.approx(18)
    assert t.manual_style.size == pytest.approx(13.5)
    assert (t.origin_x, t.origin_y) == pytest.approx((60, 111))


def test_free_scale_keeps_the_ratio_in_stretch():
    t = _el("short")
    _scale(_page(t), [t], 0, 0, 3, 2)
    assert t.font_size == pytest.approx(20) and t.stretch_x == pytest.approx(1.5)
    [c] = clone_for_paste([t], 0, 0, 0)
    assert (c.font_size, c.stretch_x, c.bbox) == (t.font_size, t.stretch_x, t.bbox)
    r = _el("short", rotation=90)  # 縦に進む文字は、画面の横が字の縦
    _scale(_page(r), [r], 0, 0, 3, 2)
    assert r.font_size == pytest.approx(30) and r.stretch_x == pytest.approx(2 / 3)


def _drawn_xy(el):
    """SVG に書いた x / y へ行列を当てた、実際に描かれる位置 (横書き)。"""
    svg = svg_exporter._text_to_svg(el)
    x, y = (float(re.search(rf' {a}="([^"]+)"', svg).group(1)) for a in "xy")
    m = re.search(r"matrix\(([^)]*)\)", svg)
    if m:
        k, _, _, _, e, _ = map(float, m.group(1).split())
        x = x * k + e
    return x, y


def _drawn_length(el):
    """`textLength` で幅を決めた文字の、行列を当てた後の幅。幅を決めていなければ None。"""
    svg = svg_exporter._text_to_svg(el)
    m = re.search(r'textLength="([^"]+)"', svg)
    k = re.search(r"matrix\((\S+)", svg)
    return m and float(m.group(1)) * (float(k.group(1)) if k else 1)


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("sx,sy", [(2, 2), (3, 1), (1, 2.5), (0.7, 0.9)])
def test_drawn_text_follows_the_scaled_point(kind, sx, sy):
    """どの描き方でも、描く位置は元の位置を拡大縮小した点になり、行分けは変わらない。"""
    el = _el(kind)
    x, y = _drawn_xy(el)
    rows = text_wrap.element_lines(el)
    length = _drawn_length(el)
    _scale(_page(el), [el], 20, 30, sx, sy)
    assert _drawn_xy(el) == pytest.approx(
        (20 + (x - 20) * sx, 30 + (y - 30) * sy), abs=0.01
    )
    assert text_wrap.element_lines(el) == rows
    if length is None:
        assert _drawn_length(el) is None
    else:
        assert _drawn_length(el) == pytest.approx(length * sx, abs=0.01)


def test_revert_after_scale_restores_the_scaled_original():
    top, bottom = _wrapped_pair()
    left = top.origin_x
    _scale(_page(top, bottom), [top], 0, 0, 2, 3)
    RevertDictMatchCommand(_page(top, bottom), top, [bottom]).redo()
    assert top.text == "商品" and not bottom.deleted
    _near(top.bbox, 100, 84, 40, 36)
    _near(bottom.bbox, 100, 120, 40, 36)
    assert (top.origin_y, bottom.origin_y) == pytest.approx((120, 156))
    assert top.origin_x == bottom.origin_x == pytest.approx(left * 2)
    assert top.stretch_x == bottom.stretch_x == pytest.approx(2 / 3)
    assert top.font_size == bottom.font_size == pytest.approx(36)


def test_redrawing_a_cover_drops_the_stretch():
    t = _el("cover")
    _scale(_page(t), [t], 0, 0, 3, 1)
    cmd = UpdateCoverCommand(_page(t), t, Rect(0, 0, 50, 20), None, 14.0)
    cmd.redo()
    assert t.stretch_x == 1.0
    cmd.undo()
    assert t.stretch_x == pytest.approx(3)


# ---- 図形の座標 ----


@pytest.mark.parametrize(
    "d,axis_map,want",
    [
        (
            "M0,0 L10,0 C1,2 3,4 5,6 Z",
            AxisMap(tx=1, ty=2),
            "M1,2 L11,2 C2,4 4,6 6,8 Z",
        ),
        ("M0,0H5V7", AxisMap(tx=1, ty=2), "M1,2H6V9"),
        ("M0,0H10V20H0Z", AxisMap(tx=1.5, ty=-2), "M1.5,-2H11.5V18H1.5Z"),
        ("M1,1 L2,2", AxisMap(tx=-1, ty=-1), "M0,0 L1,1"),
        (
            "M10,10 L20,10 H30 V40 Z",
            AxisMap.scale_about(10, 10, 2, 3),
            "M10,10 L30,10 H50 V100 Z",
        ),
    ],
    ids="curve hv rect zero scale".split(),
)
def test_map_path_d(d, axis_map, want):
    assert map_path_d(d, axis_map) == want


@pytest.mark.parametrize("d", ["M0,0 l1,1", "M0 0a1 1 0 0 1 2 2", "M0 0A1 1 0 0 1 2 2"])
def test_map_path_d_rejects_relative_or_arc(d):
    with pytest.raises(ValueError):
        map_path_d(d, AxisMap(tx=1, ty=1))


# ---- 何も変わらない編集 ----


@pytest.mark.parametrize(
    "method, args",
    [
        ("editText", lambda s: {"elId": _ids(s, 2)[0], "changes": {"text": "合計"}}),
        ("updateCover", lambda s: {"elId": _ids(s, 7)[0], "text": "追加した文字"}),
        ("updateCover", lambda s: {"elId": _ids(s, 7)[0], "rect": _BOX}),
        ("updateBorder", lambda s: {"elId": _ids(s, 4)[0], "width": 1.0}),
    ],
    ids=["text", "cover text", "cover rect", "border"],
)
def test_unchanged_edit_is_not_recorded(s, method, args):
    """積むと、次の Ctrl+Z が何も起きないように見える。"""
    call(s, method, scope="one", **args(s))
    assert not s.undo.canUndo()
