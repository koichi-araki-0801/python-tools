"""`state` のページごとの辞書一致数の覚え置き。

画面はほぼすべての編集の後で `state` を取り直す。全ページで辞書の照合を回すと、2,000 ページ
級の PDF では 1 回に数秒かかる。そこで「辞書の版番号 + ページの指紋」が前回と同じページは
覚えた値を返す。覚えた値が古いまま使われると件数が食い違うので、編集のたびに数え直しと
一致することを確かめる。
"""

from __future__ import annotations

import pymupdf
import pytest
from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from model.elements import DictMatch, ManualStyle
from web import loader, rpc_common, rpc_methods
from web.rpc_common import WebSession

from .test_web_rpc import FakeUndo


def _pdf_bytes(pages: int) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=300, height=200)
        page.insert_text((40, 60), "Alpha", fontsize=12)
        page.insert_text((40, 90), "Beta", fontsize=12)
        page.insert_text((40, 120), f"Line {i + 1}", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def session(tmp_path):
    store = DictionaryStore(tmp_path / "d.json")
    s = WebSession(store, FakeUndo())
    s.add_document(loader.open_document_bytes("a.pdf", _pdf_bytes(2)))
    store.add("Alpha", "アルファ")
    store.add("Beta", "ベータ")
    rpc_methods.dispatch(s, "parsePages", {"fileId": s.docs[0].file_id})
    yield s


def _fresh_matches(s: WebSession) -> list:
    s._match_cache.clear()
    return rpc_methods.dispatch(s, "state", {})["matches2"]


def _text_id(s: WebSession, text: str, pi: int = 0) -> int:
    return next(
        e.id for e in s.docs[0].pages[pi].elements if getattr(e, "text", None) == text
    )


def test_cached_state_equals_fresh_after_each_edit(session):
    s = session
    page0 = {"fileIndex": 0, "pageInFile": 0}
    alpha = _text_id(s, "Alpha")
    beta = _text_id(s, "Beta")
    steps = [
        ("applyDictMatch", {**page0, "elId": alpha}),
        ("revertDictMatch", {**page0, "elId": alpha}),
        ("deleteRegion", {**page0, "rect": {"x": 30, "y": 75, "w": 100, "h": 20}}),
        ("restoreElements", {**page0, "elIds": [beta]}),
        ("reapplyDict", {}),
        ("undo", {}),
        ("redo", {}),
        ("undo", {}),
        ("moveElements", {**page0, "elIds": [beta], "dx": 0, "dy": 30}),
        (
            "scaleElements",
            {**page0, "elIds": [beta], "ox": 40, "oy": 90, "sx": 2, "sy": 1.5},
        ),
        (
            "addCover",
            {**page0, "rect": {"x": 150, "y": 100, "w": 60, "h": 12}, "text": "Alpha"},
        ),
        ("dictAdd", {"source": "Line 1", "target": "行 1"}),
    ]
    for method, args in steps:
        rpc_methods.dispatch(s, method, args)
        cached = rpc_methods.dispatch(s, "state", {})["matches2"]
        assert cached == _fresh_matches(s), method
    entry = rpc_methods.dispatch(s, "dictList", {})["entries"][0]
    rpc_methods.dispatch(s, "dictDelete", {"id": entry["id"]})
    cached = rpc_methods.dispatch(s, "state", {})["matches2"]
    assert cached == _fresh_matches(s)


def _count_plans(monkeypatch) -> list:
    calls = []
    real = dict_apply.plan_replacements

    def counting(page, store):
        calls.append(1)
        return real(page, store)

    monkeypatch.setattr(dict_apply, "plan_replacements", counting)
    return calls


def test_second_state_does_not_replan(session, monkeypatch):
    rpc_methods.dispatch(session, "state", {})
    calls = _count_plans(monkeypatch)
    rpc_methods.dispatch(session, "state", {})
    assert calls == []


def test_dict_change_replans_all_pages(session, monkeypatch):
    rpc_methods.dispatch(session, "state", {})
    rpc_methods.dispatch(session, "dictAdd", {"source": "Line 2", "target": "行 2"})
    calls = _count_plans(monkeypatch)
    rpc_methods.dispatch(session, "state", {})
    assert len(calls) == 2


@pytest.mark.parametrize(
    "name,value",
    [
        ("text", "Beta"),
        ("deleted", True),
        ("origin_x", 99.0),  # 行の中の並び
        ("stretch_x", 1.5),  # 折返しの束ね方
        ("rotation", 90),
        ("manual_style", ManualStyle("Meiryo", None, None)),
        ("reflow", True),  # 手で行を分け直した文字は、辞書でまとめ直さない
    ],
)
def test_fingerprint_sees_what_the_dictionary_match_reads(session, name, value):
    """照合が見る値が 1 つでも変われば数え直す (見落とすと、覚えた古い件数を返す)。"""
    page = session.docs[0].pages[0]
    el = next(e for e in page.elements if getattr(e, "text", None) == "Alpha")
    el.dict_match = DictMatch(source="Alpha", target="アルファ")
    before = rpc_common._page_fingerprint(page)
    setattr(el, name, value)
    assert rpc_common._page_fingerprint(page) != before
