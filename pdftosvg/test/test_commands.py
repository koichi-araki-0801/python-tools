"""編集の操作すべてに共通する約束: 取り消しで丸ごと元に戻り、やり直しで同じ結果になる。"""

import copy

import pytest
from dictionary.store import DictionaryStore
from model.document import Document, Page
from model.elements import LineElement, Rect, RectElement, TextElement
from web import rpc_methods
from web.rpc_methods import WebSession
from web.undo_stack import UndoStack


def _text(text, y, **kw):
    box = Rect(40, y - 9, 80, 12)
    return TextElement(bbox=box, text=text, origin_x=40, origin_y=y, font_size=10, **kw)


@pytest.fixture
def s(tmp_path):
    """2 ページの文書。1 ページ目に、折り返した 2 行・1 行の語・線・枠線・追加した文字がある。"""
    session = WebSession(DictionaryStore(tmp_path / "d.json"), UndoStack())
    session.store.add("外国債券投資信託", "Funds", joined=True)
    session.store.add("合計", "Total")
    box = Rect(40, 200, 60, 30)
    els = [
        _text("外国債券", 100),
        _text("投資信託", 112),
        _text("合計", 150),
        LineElement(bbox=Rect(40, 170, 80, 0), x0=40, y0=170, x1=120, y1=170),
        RectElement(bbox=box, rect=box, manual_border=True),
    ]
    pages = [Page(i, 300, 300, elements=els if i == 0 else []) for i in range(2)]
    session.docs = [Document(source_path="a.pdf", pages=pages, file_id=1)]
    _call(session, "addCover", rect=_BOX, text="追加した文字")
    session.undo.clear()
    return session


_BOX = {"x": 150, "y": 200, "w": 60, "h": 30}


def _call(s, method, page=0, **args):
    return rpc_methods.dispatch(s, method, {"fileIndex": 0, "pageInFile": page, **args})


def _ids(s, *index):
    return [s.docs[0].pages[0].elements[i].id for i in index]


# 前もって行う操作 (元に戻す対象の外)
def _replaced(s):
    _call(s, "reapplyDictPage")


def _edited(s):
    _call(
        s,
        "editText",
        elId=_ids(s, 2)[0],
        scope="one",
        changes={"text": "計", "size": 8},
    )


def _joined(s):
    _call(s, "reflowText", elIds=_ids(s, 0, 1), x0=40, x1=200)


def _deleted(s):
    _call(s, "applyDelete", elIds=_ids(s, 2, 3))


def _copied(s):
    _call(s, "copyElements", elIds=_ids(s, 0, 3))


def _cut_replaced(s):
    _replaced(s)
    _call(s, "cutElements", elIds=_ids(s, 0, 3))


_TEXT_CHANGES = {"text": "直した", "family": "Meiryo", "size": 14, "bold": True}

_OPERATIONS = {
    "delete": (None, "applyDelete", lambda s: {"elIds": _ids(s, 0, 3)}),
    "delete region": (None, "deleteRegion", lambda s: {"rect": _BOX}),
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
        lambda s: {"elId": _ids(s, 5)[0], "scope": "one", "changes": _TEXT_CHANGES},
    ),
    "revert text": (_edited, "revertText", lambda s: {"elId": _ids(s, 2)[0]}),
    "move": (
        None,
        "moveElements",
        lambda s: {"elIds": _ids(s, 0, 3), "dx": 5, "dy": 9},
    ),
    "move replaced": (
        _replaced,
        "moveElements",
        lambda s: {"elIds": _ids(s, 0), "dx": 5, "dy": 9},
    ),
    "scale": (
        _replaced,
        "scaleElements",
        lambda s: {"elIds": _ids(s, 0, 3, 4), "ox": 40, "oy": 40, "sx": 1.5, "sy": 1.2},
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
        lambda s: {"elId": _ids(s, 5)[0], "rect": {**_BOX, "x": 100, "h": 50}},
    ),
    "reword cover": (
        None,
        "updateCover",
        lambda s: {"elId": _ids(s, 5)[0], "text": "変えた"},
    ),
    "border": (
        None,
        "updateBorder",
        lambda s: {"elId": _ids(s, 4)[0], "rect": _BOX, "color": "#ff0000", "width": 3},
    ),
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
    _call(s, method, **args(s))
    after = state()
    assert after != before
    _call(s, "undo")
    assert state() == before
    _call(s, "redo")
    assert state() == after


@pytest.mark.parametrize("method", ["addBorder", "addCover"])
def test_undo_hides_an_added_element(s, method):
    """追加の取り消しは、要素をリストに残したまま隠す (やり直しで同じ id のまま出す)。"""
    page = s.docs[0].pages[0]
    before = page.live_elements()
    _call(s, method, rect=_BOX)
    el_id = page.live_elements()[-1].id
    _call(s, "undo")
    assert page.live_elements() == before
    _call(s, "redo")
    assert page.live_elements()[-1].id == el_id
