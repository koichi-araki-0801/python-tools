"""大きな PDF の遅延読み込み: 開くときは解析せず、ページは使うときか `parsePages` で解析する。

`web/loader.open_document_bytes` は未解析のページを並べた `Document` を返し、
`WebSession.page()` / `all_pages()` が未解析のページをその場で解析する (安全網)。
"""

from __future__ import annotations

import pymupdf
import pytest
from dictionary.store import DictionaryStore
from engine.pdf_engine import load_document
from web import loader, rpc_methods
from web.rpc_methods import WebSession

from .test_web_rpc import FakeUndo


def _pdf_bytes(pages: int, word: str = "Alpha") -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=300, height=200)
        page.insert_text((40, 60), word, fontsize=12)
        page.insert_text((40, 90), f"Line {i + 1}", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture(autouse=True)
def _ample_parse_budget(monkeypatch):
    """`parsePages` の時間の予算を、遅い端末でも 1 回で数ページ解析し終える大きさにする。

    0.15 秒の予算のままだと、遅い端末 (ネットワークドライブ上で回す会社 PC など) では 1 回の
    `parsePages` が途中で切り上げ、「1 回で全ページ解析した」前提の検査が時間次第で落ちる。
    予算そのものを検査するテストは、自分でこの値を上書きする。
    """
    monkeypatch.setattr(rpc_methods, "_PARSE_BUDGET_SEC", 60.0)


@pytest.fixture
def session(tmp_path):
    store = DictionaryStore(tmp_path / "d.json")
    s = WebSession(store, FakeUndo())
    yield s
    store.close()


def _open(s: WebSession, data: bytes, name: str = "a.pdf"):
    doc = loader.open_document_bytes(name, data)
    s.add_document(doc)
    return doc


def test_upload_does_not_parse():
    doc = loader.open_document_bytes("a.pdf", _pdf_bytes(3))
    try:
        assert len(doc.pages) == 3
        assert all(not pg.parsed for pg in doc.pages)
        assert doc.source_path == "a.pdf"
        assert doc.byte_size > 0
    finally:
        doc.lazy.close()


def test_page_svg_parses_unparsed_page(session):
    doc = _open(session, _pdf_bytes(3))
    res = rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 1})
    assert "Line 2" in res["svg"]
    assert [pg.parsed for pg in doc.pages] == [False, True, False]


def test_export_svg_parses_unparsed_page(session):
    doc = _open(session, _pdf_bytes(2))
    res = rpc_methods.dispatch(session, "exportSvg", {"fileIndex": 0, "pageInFile": 0})
    assert "Line 1" in res["svg"]
    assert doc.pages[0].parsed


def test_reapply_dict_parses_all_first(session, tmp_path):
    data = _pdf_bytes(3)
    doc = _open(session, data)
    session.store.add("Alpha", "アルファ")
    res = rpc_methods.dispatch(session, "reapplyDict", {})
    assert all(pg.parsed for pg in doc.pages)
    path = tmp_path / "eager.pdf"
    path.write_bytes(data)
    eager = load_document(str(path))
    expected = sum(
        1
        for pg in eager.pages
        for e in pg.elements
        if getattr(e, "text", "") == "Alpha"
    )
    assert res["count"] == expected == 3


def test_state_does_not_parse(session):
    doc = _open(session, _pdf_bytes(3))
    st = rpc_methods.dispatch(session, "state", {})
    assert st["total"] == 3
    assert all(not pg.parsed for pg in doc.pages)


def test_remove_file_closes_and_gives_back_budget(session):
    before = session.element_budget.remaining
    doc = _open(session, _pdf_bytes(3))
    lazy = doc.lazy
    rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 0})
    assert session.element_budget.remaining < before
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    assert session.element_budget.remaining == before
    assert session.docs == []
    assert lazy._pdf.is_closed


def test_pdf_closed_after_all_pages_parsed(session):
    """全ページを解析し終えたら、開いたままの PDF は要らないので閉じて手放す。"""
    doc = _open(session, _pdf_bytes(3))
    lazy = doc.lazy
    rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 1})
    assert not lazy._pdf.is_closed
    rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    assert lazy._pdf.is_closed
    assert doc.lazy is None
    # 閉じた後も、解析済みのページは使える。ファイルも外せる。
    assert (
        "Line 2"
        in rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 1})[
            "svg"
        ]
    )
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    assert session.docs == []


def test_session_close_closes_open_pdfs(session):
    a = _open(session, _pdf_bytes(2), "a.pdf")
    b = _open(session, _pdf_bytes(2), "b.pdf")
    lazies = [a.lazy, b.lazy]
    session.close()
    assert all(lz._pdf.is_closed for lz in lazies)
    assert a.lazy is None and b.lazy is None


@pytest.mark.parametrize("data", [b"not a pdf"])
def test_rejected_upload_leaves_session_clean(session, data):
    before = session.element_budget.remaining
    with pytest.raises(ValueError):
        loader.open_document_bytes("bad.pdf", data)
    assert session.docs == []
    assert session.element_budget.remaining == before


def test_add_document_assigns_distinct_file_ids(session):
    a = _open(session, _pdf_bytes(1), "a.pdf")
    b = _open(session, _pdf_bytes(1), "b.pdf")
    assert a.file_id != b.file_id


# ---- parsePages ----


def test_parse_pages_parses_in_order_and_reports_counts(session):
    doc = _open(session, _pdf_bytes(3))
    session.store.add("Alpha", "アルファ")
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    assert [p["pageInFile"] for p in res["pages"]] == [0, 1, 2]
    assert res["parsed"] == res["total"] == 3
    assert res["fileIndex"] == 0
    for p in res["pages"]:
        pg = doc.pages[p["pageInFile"]]
        assert p["matches2"] == list(rpc_methods._page_match_counts(pg, session.store))
        assert p["edits3"] == [0, 0, 0, 0]
        assert p["scanned"] is False
        assert p["moveBlocked"] is False
        # 劣化の通知は解析の完了時に `state` から出すので、`parsePages` は返さない。
        assert set(p) == {"pageInFile", "matches2", "edits3", "scanned", "moveBlocked"}


def test_parse_pages_respects_page_limit(session):
    doc = _open(session, _pdf_bytes(60))
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    assert 1 <= len(res["pages"]) <= 50
    assert res["parsed"] == len(res["pages"])


def test_parse_pages_time_budget(session, monkeypatch):
    monkeypatch.setattr(rpc_methods, "_PARSE_BUDGET_SEC", 0.0)
    doc = _open(session, _pdf_bytes(5))
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    assert len(res["pages"]) == 1


def test_parse_pages_when_all_parsed(session):
    doc = _open(session, _pdf_bytes(2))
    rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    assert res["pages"] == []
    assert res["parsed"] == res["total"] == 2


def test_parse_pages_unknown_file_id(session):
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": 999})
    assert res["missing"] is True


def test_parse_pages_after_remove_uses_file_id(session):
    _open(session, _pdf_bytes(1), "a.pdf")
    b = _open(session, _pdf_bytes(2), "b.pdf")
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": b.file_id})
    assert res["fileIndex"] == 0
    assert res["total"] == 2
    assert all(pg.parsed for pg in b.pages)


def test_state_reports_parsed_flags(session):
    doc = _open(session, _pdf_bytes(3))
    st = rpc_methods.dispatch(session, "state", {})
    assert st["parsed"] == [False, False, False]
    assert st["files"][0]["fileId"] == doc.file_id
    assert st["files"][0]["parsed"] == 0
    assert st["matches2"] == [[0, 0]] * 3
    rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 2})
    st = rpc_methods.dispatch(session, "state", {})
    assert st["parsed"] == [False, False, True]
    assert st["files"][0]["parsed"] == 1


def test_page_parse_error_degrades_page_instead_of_blocking(session, monkeypatch):
    """1 ページの解析が例外を出しても、そのページを中身なしの劣化扱いにして先へ進む。

    例外のまま返すと `parsePages` が毎回同じページで失敗し、後ろのページが解析されない。
    """
    from engine import pdf_engine

    real = pdf_engine._extract_page

    def flaky(page, index, raster, elements):
        if index == 1:
            raise RuntimeError("broken page")
        return real(page, index, raster, elements)

    monkeypatch.setattr(pdf_engine, "_extract_page", flaky)
    doc = _open(session, _pdf_bytes(3))
    res = rpc_methods.dispatch(session, "parsePages", {"fileId": doc.file_id})
    assert res["parsed"] == 3
    assert [pg.truncated for pg in doc.pages] == [False, True, False]
    assert doc.pages[1].elements == []
    assert doc.pages[1].parsed
