"""`MoveCommand`: 選んだ要素を座標ごと平行移動する (Undo 可)。"""

import pytest
from model.document import Page
from model.elements import (
    DictMatch,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from web.commands import MoveCommand, ReplaceTextCommand, RevertDictMatchCommand
from web.undo_stack import UndoStack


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


def test_move_translates_each_kind():
    t = _text("a", 10, 20)
    ln = LineElement(bbox=Rect(0, 0, 10, 10), x0=0, y0=0, x1=10, y1=10)
    rc = RectElement(bbox=Rect(1, 2, 3, 4), rect=Rect(1, 2, 3, 4))
    pa = PathElement(bbox=Rect(0, 0, 10, 0), d="M0,0 L10,0 Z")
    im = ImageElement(
        bbox=Rect(5, 5, 10, 10), rect=Rect(5, 5, 10, 10), clip_d="M0,0 L1,1 Z"
    )
    page = _page(t, ln, rc, pa, im)
    MoveCommand(page, [t, ln, rc, pa, im], 5, 7).redo()
    assert (t.origin_x, t.origin_y, t.bbox) == (15, 27, Rect(15, 15, 20, 12))
    assert (ln.x0, ln.y0, ln.x1, ln.y1) == (5, 7, 15, 17)
    assert rc.rect == Rect(6, 9, 3, 4) and rc.bbox == Rect(6, 9, 3, 4)
    assert pa.d == "M5,7 L15,7 Z" and pa.bbox == Rect(5, 7, 10, 0)
    assert im.rect == Rect(10, 12, 10, 10) and im.clip_d == "M5,7 L6,8 Z"


def test_move_raises_z_keeping_order():
    a = _text("a", 0, 10, z=3)
    b = _text("b", 0, 10, z=1)
    top = _text("c", 0, 10, z=10)
    MoveCommand(_page(a, b, top), [a, b], 1, 1).redo()
    assert (b.z, a.z) == (11, 12)


def test_move_undo_restores_coords_and_z():
    t = _text("a", 10, 20, z=2)
    pa = PathElement(bbox=Rect(0, 0, 10, 0), d="M0,0 L10,0 Z", z=4)
    top = _text("c", 0, 10, z=10)
    before = (repr(t), repr(pa))
    cmd = MoveCommand(_page(t, pa, top), [t, pa], 5, 7)
    cmd.redo()
    cmd.undo()
    assert (repr(t), repr(pa)) == before


def test_move_then_revert_stays_at_moved_place():
    top = _text("商品", 50, 40)
    bottom = _text("名称", 50, 52)
    page = _page(top, bottom)
    stack = UndoStack()
    stack.push(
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
        )
    )
    bottom.deleted = True
    stack.push(MoveCommand(page, [top], 5, 7))
    stack.push(RevertDictMatchCommand(top, [bottom]))
    bottom.deleted = False
    assert (top.bbox, top.origin_y) == (Rect(55, 35, 20, 12), 47)
    assert (bottom.bbox, bottom.origin_x, bottom.origin_y) == (
        Rect(55, 47, 20, 12),
        55,
        59,
    )
    assert top.wrap_first_baseline is None


def test_move_rejects_unknown_path_command():
    ok = _text("a", 10, 20)
    bad = PathElement(bbox=Rect(0, 0, 2, 2), d="M0 0a1 1 0 0 1 2 2")
    with pytest.raises(ValueError):
        MoveCommand(_page(ok, bad), [ok, bad], 5, 7)
    assert ok.origin_x == 10 and bad.d == "M0 0a1 1 0 0 1 2 2"
