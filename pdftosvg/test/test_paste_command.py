"""`TransferCommand` / `PasteCopyCommand` / `clone_for_paste` / `fit_move` (ページを跨ぐ貼り付け)。"""

from model.document import Page
from model.elements import DictMatch, Rect, TextElement
from web.commands import (
    PasteCopyCommand,
    ReplaceTextCommand,
    TransferCommand,
    clone_for_paste,
    fit_move,
)


def _text(s, x, oy, size=12.0, w=20.0, z=0):
    return TextElement(
        bbox=Rect(x, oy - size, w, size),
        text=s,
        font_size=size,
        origin_x=x,
        origin_y=oy,
        z=z,
    )


def _page(*els):
    return Page(index=0, width_pt=500, height_pt=500, elements=list(els))


def test_transfer_moves_between_pages_and_undo_restores_order():
    a, b, c = _text("a", 10, 20, z=1), _text("b", 30, 20, z=2), _text("c", 50, 20, z=3)
    src, dst = _page(a, b, c), _page(_text("x", 0, 10, z=7))
    cmd = TransferCommand(src, dst, [b], 0, 0)
    cmd.redo()
    assert [e.text for e in src.elements] == ["a", "c"]
    assert dst.elements[-1] is b and b.z == 8
    cmd.undo()
    assert [e.text for e in src.elements] == ["a", "b", "c"] and b.z == 2
    assert [e.text for e in dst.elements] == ["x"]
    assert cmd.pages == (src, dst)


def test_transfer_carries_wrap_followers_and_revert_box():
    top, bottom = _text("商品", 50, 40), _text("名称", 50, 52)
    src, dst = _page(top, bottom), _page()
    ReplaceTextCommand(
        top,
        DictMatch(source="商品名称", target="Product"),
        extras=[bottom],
        layout=dict(
            bbox=Rect(50, 28, 20, 24),
            wrap_align="left",
            origin_y=52.0,
            line_pitch=12.0,
            wrap_first_baseline=40.0,
            wrap_line_count=2,
        ),
    ).redo()
    bottom.deleted = True
    before = (
        top.bbox,
        top.origin_y,
        top.dict_revert.bbox,
        bottom.bbox,
        bottom.origin_x,
    )
    cmd = TransferCommand(src, dst, [top], 5, 7)
    cmd.redo()
    assert src.elements == [] and dst.elements == [top, bottom]
    assert (top.bbox, top.origin_y) == (Rect(55, 35, 20, 24), 59)
    assert top.dict_revert.bbox == Rect(55, 35, 20, 12)
    assert (bottom.bbox, bottom.origin_x) == (Rect(55, 47, 20, 12), 55)
    cmd.undo()
    assert src.elements == [top, bottom] and dst.elements == []
    assert (
        top.bbox,
        top.origin_y,
        top.dict_revert.bbox,
        bottom.bbox,
        bottom.origin_x,
    ) == before


def test_clone_for_paste_new_ids_and_no_revert():
    t = _text("後", 10, 20)
    t.original_text = "前"
    t.dict_match = DictMatch(source="前", target="後")
    ReplaceTextCommand(
        t, DictMatch(source="前", target="後"), extras=[_text("x", 0, 0)]
    ).redo()
    t.dict_revert.extra_ids = [99]
    [c] = clone_for_paste([t], 10, 10, top_z=5)
    assert c.id != t.id and c.dict_revert is None
    assert c.dict_match == t.dict_match and c.original_text == "前" and c.text == "後"
    assert (c.origin_x, c.origin_y, c.z) == (20, 30, 6)
    assert (t.origin_x, t.origin_y) == (10, 20)
    assert t.dict_revert is not None


def test_clone_for_paste_keeps_manual_cover():
    t = _text("上書き", 10, 20)
    t.manual_cover = True
    t.invisible = True
    t.dict_match = DictMatch(source="", target="上書き")
    [c] = clone_for_paste([t], 0, 0, top_z=0)
    assert c.manual_cover and c.invisible and c.dict_match == t.dict_match
    assert c is not t and c.dict_match is not t.dict_match


def test_paste_copy_undo_removes_clones():
    dst = _page(_text("x", 0, 10))
    clones = clone_for_paste([_text("a", 0, 10)], 0, 0, top_z=0)
    cmd = PasteCopyCommand(dst, clones)
    cmd.redo()
    assert dst.elements[-1] is clones[0]
    cmd.undo()
    assert [e.text for e in dst.elements] == ["x"]
    assert cmd.pages == (dst,)


def test_fit_move_pushes_back_inside():
    pg = Page(index=0, width_pt=100, height_pt=100)
    assert fit_move(Rect(90, 0, 20, 10), pg, 0, 0) == (-10, 0)
    assert fit_move(Rect(0, 0, 10, 10), pg, 10, 10) == (10, 10)


def test_fit_move_larger_than_page_goes_top_left():
    pg = Page(index=0, width_pt=100, height_pt=100)
    assert fit_move(Rect(20, 30, 300, 400), pg, 0, 0) == (-20, -30)


def _wrapped_pair(top_x, z_top, z_bottom):
    top, bottom = (
        _text("商品", top_x, 40, z=z_top),
        _text("名称", top_x, 52, z=z_bottom),
    )
    ReplaceTextCommand(
        top,
        DictMatch(source="商品名称", target="Product"),
        extras=[bottom],
        layout=dict(
            bbox=Rect(top_x, 28, 20, 24),
            wrap_align="left",
            origin_y=52.0,
            line_pitch=12.0,
            wrap_first_baseline=40.0,
            wrap_line_count=2,
        ),
    ).redo()
    bottom.deleted = True
    return top, bottom


def test_transfer_follower_z_goes_above_destination_elements():
    top, bottom = _wrapped_pair(50, 1, 2)
    src, dst = _page(top, bottom), _page(_text("x", 0, 10, z=7))
    cmd = TransferCommand(src, dst, [top], 0, 0)
    cmd.redo()
    assert (top.z, bottom.z) == (8, 9)
    cmd.undo()
    assert (top.z, bottom.z) == (1, 2)


def test_transfer_two_elements_z_order_and_redo_undo_redo():
    a, b = _text("a", 10, 20, z=3), _text("b", 30, 20, z=5)
    top, bottom = _wrapped_pair(60, 4, 6)
    src, dst = _page(a, top, bottom, b), _page(_text("x", 0, 10, z=7))
    cmd = TransferCommand(src, dst, [b, top], 0, 0)
    cmd.redo()
    # 親の直後にその後続行が来る (z の小さい親から順)
    assert (top.z, bottom.z, b.z) == (8, 9, 10)
    cmd.undo()
    assert (a.z, top.z, bottom.z, b.z) == (3, 4, 6, 5)
    cmd.redo()
    assert (top.z, bottom.z, b.z) == (8, 9, 10)
