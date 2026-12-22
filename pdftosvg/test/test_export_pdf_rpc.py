"""PDF 書き出しの RPC (`exportPdfBegin` / `exportPdfAdd` / `exportPdfEnd` / `exportPdfAbort`)。

PDF はサーバの一時フォルダ (`config.run_tmp_dir()` の下) に置き、`exportPdfEnd` で 1 本なら
その PDF、複数なら ZIP を base64 で返す。テストは文字を含まないページで組み、フォントの
読み込みを避ける (書いた PDF の中身は `test_pdf_write.py` が確かめる)。
"""

from __future__ import annotations

import base64
import io
import zipfile

import config
import pymupdf
import pytest
from dictionary.store import DictionaryStore
from engine import pdf_engine
from export import cover as cover_colors
from model.document import Document, Page
from model.elements import DictMatch, ImageElement, LineElement, Rect, TextElement
from PIL import Image
from web import rpc_methods
from web.rpc_export import _pdf_file_name
from web.rpc_common import WebSession

from .test_web_rpc import FakeUndo


def _doc(name: str, pages: int) -> Document:
    """線を 1 本ずつ描いたページを `pages` 枚持つ文書。"""
    out = []
    for i in range(pages):
        pg = Page(index=i, width_pt=200.0, height_pt=100.0)
        pg.elements = [
            LineElement(bbox=Rect(10, 50, 180, 0), x0=10, y0=50, x1=190, y1=50)
        ]
        out.append(pg)
    return Document(source_path=name, pages=out)


@pytest.fixture
def run_tmp(tmp_path, monkeypatch):
    d = tmp_path / "run"
    d.mkdir()
    monkeypatch.setattr(config, "run_tmp_dir", lambda: d)
    return d


@pytest.fixture
def session(tmp_path, run_tmp):
    store = DictionaryStore(tmp_path / "d.json")
    s = WebSession(store, FakeUndo())
    s.add_document(_doc("a.pdf", 3))
    s.add_document(_doc("b.pdf", 2))
    yield s
    s.close()


def _rpc(s, method, **args):
    return rpc_methods.dispatch(s, method, args)


def _items(*pages):
    return [{"pageInFile": p} for p in pages]


def _begin(s, grayscale=False):
    return _rpc(s, "exportPdfBegin", grayscale=grayscale)["jobId"]


def _add(s, job, fi, items, last=True, name=None):
    args = {"jobId": job, "fileIndex": fi, "items": items, "last": last}
    if name is not None:
        args["name"] = name
    return rpc_methods.dispatch(s, "exportPdfAdd", args)


def _page_count(data: bytes) -> int:
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        return pdf.page_count


def test_single_file_returns_pdf(session, run_tmp):
    job = _begin(session)
    assert _add(session, job, 0, _items(0, 2), name="報告書") == {
        "pages": 2,
        "coverFallback": 0,
    }
    res = _rpc(session, "exportPdfEnd", jobId=job)
    assert res["name"] == "報告書.pdf"
    assert res["count"] == 1
    assert _page_count(base64.b64decode(res["base64"])) == 2
    assert list(run_tmp.iterdir()) == []


def test_single_file_default_name(session):
    job = _begin(session, grayscale=True)
    _add(session, job, 1, _items(0))
    assert _rpc(session, "exportPdfEnd", jobId=job)["name"] == "b_抽出_gray.pdf"


def test_multiple_files_zip_in_order(session, run_tmp):
    session.add_document(_doc("a.pdf", 1))
    job = _begin(session)
    _add(session, job, 0, _items(0, 1, 2), name="無視される")
    _add(session, job, 1, _items(1))
    _add(session, job, 2, _items(0))
    res = _rpc(session, "exportPdfEnd", jobId=job)
    assert res["name"] == "pdf_export.zip"
    assert res["count"] == 3
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(res["base64"]))) as zf:
        assert zf.namelist() == ["a_抽出.pdf", "b_抽出.pdf", "a_抽出_2.pdf"]
        assert [_page_count(zf.read(n)) for n in zf.namelist()] == [3, 1, 1]
    assert list(run_tmp.iterdir()) == []


def test_gray_zip_name(session):
    job = _begin(session, grayscale=True)
    _add(session, job, 0, _items(0))
    _add(session, job, 1, _items(0))
    res = _rpc(session, "exportPdfEnd", jobId=job)
    assert res["name"] == "pdf_export_gray.zip"
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(res["base64"]))) as zf:
        assert zf.namelist() == ["a_抽出_gray.pdf", "b_抽出_gray.pdf"]


def test_items_over_200_continue_in_same_file(session):
    session.add_document(_doc("big.pdf", 201))
    job = _begin(session)
    assert _add(session, job, 2, _items(*range(200)), last=False)["pages"] == 200
    assert _add(session, job, 2, _items(200))["pages"] == 1
    res = _rpc(session, "exportPdfEnd", jobId=job)
    assert _page_count(base64.b64decode(res["base64"])) == 201


@pytest.mark.parametrize("count", [0, 201])
def test_items_count_limit(session, count):
    job = _begin(session)
    with pytest.raises(ValueError):
        _add(session, job, 0, _items(*([0] * count)))


def test_file_page_limit(session, monkeypatch):
    monkeypatch.setattr(pdf_engine, "MAX_PAGES", 3)
    job = _begin(session)
    _add(session, job, 0, _items(0, 1), last=False)
    with pytest.raises(ValueError):
        _add(session, job, 0, _items(2, 0))


def test_wrong_job_id(session):
    job = _begin(session)
    with pytest.raises(ValueError):
        _add(session, job + "x", 0, _items(0))
    _add(session, job, 0, _items(0))
    with pytest.raises(ValueError):
        _rpc(session, "exportPdfEnd", jobId="nope")


def test_other_file_before_last_is_error(session):
    job = _begin(session)
    _add(session, job, 0, _items(0), last=False)
    with pytest.raises(ValueError):
        _add(session, job, 1, _items(0))


def test_bad_item_adds_nothing(session):
    job = _begin(session)
    bad = [{"pageInFile": 0}, {"pageInFile": 1, "clip": {"x": 0, "y": 0, "w": 0}}]
    with pytest.raises(ValueError):
        _add(session, job, 0, bad)
    assert _add(session, job, 0, _items(0))["pages"] == 1
    res = _rpc(session, "exportPdfEnd", jobId=job)
    assert _page_count(base64.b64decode(res["base64"])) == 1


def test_bad_file_index(session):
    job = _begin(session)
    with pytest.raises(ValueError):
        _add(session, job, -1, _items(0))
    with pytest.raises(ValueError):
        _add(session, job, 5, _items(0))
    with pytest.raises(ValueError):
        _add(session, job, 1, _items(-1))


def test_clip_page_uses_clip_size(session):
    job = _begin(session)
    item = {"pageInFile": 0, "clip": {"x": 20, "y": 20, "w": 50, "h": 40}}
    _add(session, job, 0, [item])
    data = base64.b64decode(_rpc(session, "exportPdfEnd", jobId=job)["base64"])
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        r = pdf[0].rect
    # 図の範囲の四辺に余白 (`svg_exporter.CLIP_MARGIN`) が付く。
    assert (r.width, r.height) == pytest.approx((62, 52))


def test_cover_fallback_count(session, monkeypatch):
    monkeypatch.setattr(cover_colors, "MAX_GRAY_IMAGE_PIXELS", 0)  # 色を採らせない
    cover = TextElement(
        bbox=Rect(10, 10, 30, 12),
        text="",
        original_text="zz",
        invisible=True,
        dict_match=DictMatch("zz", ""),
    )
    area = Rect(0, 0, 60, 40)
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "#336699").save(buf, "PNG")
    image = ImageElement(bbox=area, rect=area, img_bytes=buf.getvalue())
    session.docs[0].pages[1].elements += [image, cover]
    job = _begin(session)
    assert _add(session, job, 0, _items(0, 1))["coverFallback"] == 1


def test_abort_removes_folder(session, run_tmp):
    job = _begin(session)
    _add(session, job, 0, _items(0))
    _add(session, job, 1, _items(0), last=False)
    assert list(run_tmp.iterdir()) != []
    assert _rpc(session, "exportPdfAbort", jobId=job) == {}
    assert list(run_tmp.iterdir()) == []
    with pytest.raises(ValueError):
        _rpc(session, "exportPdfEnd", jobId=job)


def test_new_begin_drops_previous_job(session, run_tmp):
    old = _begin(session)
    _add(session, old, 0, _items(0))
    _begin(session)
    assert len(list(run_tmp.iterdir())) == 1
    with pytest.raises(ValueError):
        _rpc(session, "exportPdfEnd", jobId=old)


def test_remove_file_drops_job(session, run_tmp):
    job = _begin(session)
    _add(session, job, 0, _items(0), last=False)
    _rpc(session, "removeFile", fileIndex=1)
    assert list(run_tmp.iterdir()) == []
    with pytest.raises(ValueError):
        _add(session, job, 0, _items(1))


def test_upload_drops_job(session, run_tmp):
    job = _begin(session)
    _add(session, job, 0, _items(0))
    session.add_document(_doc("c.pdf", 1))
    assert list(run_tmp.iterdir()) == []
    with pytest.raises(ValueError):
        _rpc(session, "exportPdfEnd", jobId=job)


def test_close_drops_job(session, run_tmp):
    job = _begin(session)
    _add(session, job, 0, _items(0), last=False)
    session.close()
    assert list(run_tmp.iterdir()) == []


def test_failed_add_drops_job(session, run_tmp, monkeypatch):
    # 書き手の途中の例外で仕事を残さない (残ると次の Add が前のファイルの続きとして拒まれる)。
    def broken(_self, _specs):
        raise RuntimeError("broken")

    job = _begin(session)
    monkeypatch.setattr(pdf_engine.PdfWriter, "add_pages", broken)
    with pytest.raises(RuntimeError):
        _add(session, job, 0, _items(0))
    assert session.pdf_job is None
    assert list(run_tmp.iterdir()) == []


def test_failed_close_still_drops_job(session, run_tmp, monkeypatch):
    # 書き手を閉じるときの例外でも仕事と置き場を捨て、次の書き出しを始められる。
    original = pdf_engine.PdfWriter.close
    calls = []

    def close_once(self):
        calls.append(self)
        if len(calls) == 1:
            original(self)
            raise RuntimeError("close")
        original(self)

    job = _begin(session)
    _add(session, job, 0, _items(0), last=False)
    monkeypatch.setattr(pdf_engine.PdfWriter, "close", close_once)
    with pytest.raises(RuntimeError):
        _begin(session)
    assert session.pdf_job is None
    assert list(run_tmp.iterdir()) == []
    job = _begin(session)
    _add(session, job, 1, _items(0))
    assert _rpc(session, "exportPdfEnd", jobId=job)["count"] == 1


@pytest.mark.parametrize(
    ("user", "expected"),
    [
        (" a.PDF ", "a.pdf"),
        ("con", "_con.pdf"),
        ("LPT9.pdf", "_LPT9.pdf"),
        ("x/y", "x_y.pdf"),
        ('a\\b:c*d?e"f<g>h|i\x01j', "a_b_c_d_e_f_g_h_i_j.pdf"),
        (".", "doc_抽出.pdf"),
        ("", "doc_抽出.pdf"),
        (None, "doc_抽出.pdf"),
        ("名前. ", "名前.pdf"),
    ],
)
def test_pdf_file_name(user, expected):
    assert _pdf_file_name(user, "doc", False) == expected


def test_pdf_file_name_gray_default():
    assert _pdf_file_name("  ", "doc", True) == "doc_抽出_gray.pdf"


def test_pdf_file_name_long():
    name = _pdf_file_name("あ" * 200, "doc", False)
    assert len(name) <= 120
    assert name.endswith(".pdf")


def test_pdf_file_name_cut_trailing_dot():
    name = _pdf_file_name("a" * 115 + ". b", "doc", False)
    assert name == "a" * 115 + ".pdf"


def test_pdf_file_name_default_is_sanitized():
    assert _pdf_file_name(None, "a:b", False) == "a_b_抽出.pdf"
