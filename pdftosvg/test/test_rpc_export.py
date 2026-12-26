"""手順 4 の書き出しの RPC: SVG・ZIP・PDF と、保存するファイル名。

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
from engine import pdf_engine
from export import cover as cover_colors
from model.document import Document, Page
from model.elements import DictMatch, ImageElement, LineElement, Rect
from PIL import Image
from web import rpc_methods
from web.rpc_export import _pdf_file_name

from .builders import call, open_session, sample_page, text


def _unzip(data: str) -> dict:
    """base64 の ZIP を {名前: 中身} にする (入っている順)。"""
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(data))) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


# ---- SVG ----

_CLIP = {"clip": {"x": 0, "y": 0, "w": 9, "h": 9}}
_FIG = {"grayscale": True, "figIndex": 2, **_CLIP}


@pytest.fixture
def one_page():
    return open_session(sample_page())


def test_export_svg_clips_and_drops_the_editing_marks(one_page):
    clip = {"x": 0, "y": 0, "w": 100, "h": 100}
    svg = call(one_page, "exportSvg", clip=clip)["svg"]
    assert 'viewBox="0 0 106 106"' in svg  # 範囲 + 余白 (CLIP_MARGIN)
    assert "data-el=" not in svg


@pytest.mark.parametrize(
    "args,want",
    [
        ({}, "部品表_p1.svg"),
        ({"grayscale": True}, "部品表_p1_gray.svg"),
        (_CLIP, "部品表_p1_fig1.svg"),
        (_FIG, "部品表_p1_fig2_gray.svg"),
        ({"name": "月報"}, "月報_p1.svg"),
        ({"name": "月報", **_FIG}, "月報_p1_fig2_gray.svg"),
        ({"name": "月報", "nameAs": "file"}, "月報.svg"),
        ({"name": "月報", "nameAs": "file", **_FIG}, "月報.svg"),
        ({"name": " a/b.SVG ", "nameAs": "file"}, "a_b.svg"),
        ({"name": "月報.zip", "nameAs": "file"}, "月報.zip.svg"),
        ({"name": "con", "nameAs": "file"}, "_con.svg"),
        ({"name": " . ", "nameAs": "file"}, "部品表_p1.svg"),
        ({"name": "", "nameAs": "prefix"}, "部品表_p1.svg"),
        ({"name": None}, "部品表_p1.svg"),
    ],
)
def test_export_svg_name(one_page, args, want):
    assert call(one_page, "exportSvg", **args)["name"] == want


def test_export_svg_rejects_unknown_name_kind(one_page):
    with pytest.raises(ValueError, match="nameAs"):
        call(one_page, "exportSvg", name="a", nameAs="x")


# ---- ZIP ----


@pytest.mark.parametrize(
    "names,want",
    [
        (["a_p1.svg", "b_p1.svg"], ["a_p1.svg", "b_p1.svg"]),
        (["Report_p1.svg", "report_p1.svg"], ["Report_p1.svg", "report_p1_2.svg"]),
        (["s_p1.svg"] * 3, ["s_p1.svg", "s_p1_2.svg", "s_p1_3.svg"]),
        # 連番を足した名前が、別のファイルの名前とも重ならない
        (
            ["x_p1.svg", "x_p1_2.svg", "x_p1.svg"],
            ["x_p1.svg", "x_p1_2.svg", "x_p1_3.svg"],
        ),
    ],
)
def test_zip_entries_never_share_a_name(names, want):
    """同名の PDF を選ぶと名前が重なる。ZIP に同じ名前があると、展開したとき片方が消える。"""
    entries = [{"name": n, "text": f"<svg>{i}</svg>"} for i, n in enumerate(names)]
    res = rpc_methods.dispatch(None, "zipEntries", {"entries": entries})
    files = _unzip(res["zipBase64"])
    assert list(files) == want and res["count"] == len(names)
    assert [d.decode() for d in files.values()] == [e["text"] for e in entries]


@pytest.mark.parametrize(
    "args,want",
    [
        ({"name": "月報"}, "月報_svg.zip"),
        ({"name": "月報", "grayscale": True}, "月報_gray_svg.zip"),
        ({"name": "a:b.svg"}, "a_b_svg.zip"),
        ({"name": "月報.zip"}, "月報.zip_svg.zip"),
        ({"name": " "}, None),  # 返さなければ、画面が既定の名前を使う
        ({}, None),
    ],
)
def test_zip_name(args, want):
    res = rpc_methods.dispatch(None, "zipEntries", {"entries": [], **args})
    assert res.get("name") == want


# ---- PDF ----


def _doc(name: str, pages: int) -> Document:
    """線を 1 本ずつ描いたページを `pages` 枚持つ文書。"""

    def line():
        return LineElement(bbox=Rect(10, 50, 180, 0), x0=10, y0=50, x1=190, y1=50)

    return Document(name, [Page(i, 200, 100, elements=[line()]) for i in range(pages)])


@pytest.fixture
def run_tmp(tmp_path, monkeypatch):
    d = tmp_path / "run"
    d.mkdir()
    monkeypatch.setattr(config, "run_tmp_dir", lambda: d)
    return d


@pytest.fixture
def s(run_tmp):
    s = open_session()
    s.docs = []
    s.add_document(_doc("a.pdf", 3))
    s.add_document(_doc("b.pdf", 2))
    yield s
    s.close()


def _items(*pages):
    return [{"pageInFile": p} for p in pages]


def _begin(s, grayscale=False):
    return call(s, "exportPdfBegin", grayscale=grayscale)["jobId"]


def _add(s, job, file, items, last=True, **kw):
    args = dict(jobId=job, fileIndex=file, items=items, last=last, **kw)
    return call(s, "exportPdfAdd", **args)


def _end(s, job):
    return call(s, "exportPdfEnd", jobId=job)


def _page_count(data: bytes) -> int:
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        return pdf.page_count


def test_single_file_returns_pdf(s, run_tmp):
    job = _begin(s)
    res = _add(s, job, 0, _items(0, 2), name="報告書")
    assert res == {"pages": 2, "coverFallback": 0}
    res = _end(s, job)
    assert (res["name"], res["count"]) == ("報告書.pdf", 1)
    assert _page_count(base64.b64decode(res["base64"])) == 2
    assert list(run_tmp.iterdir()) == []


def test_single_file_default_name(s):
    job = _begin(s, grayscale=True)
    _add(s, job, 1, _items(0))
    assert _end(s, job)["name"] == "b_抽出_gray.pdf"


@pytest.mark.parametrize("gray", ["", "_gray"])
def test_multiple_files_zip_in_order(s, run_tmp, gray):
    s.add_document(_doc("a.pdf", 1))
    job = _begin(s, grayscale=bool(gray))
    _add(s, job, 0, _items(0, 1, 2), name="無視される")
    _add(s, job, 1, _items(1))
    _add(s, job, 2, _items(0))
    res = _end(s, job)
    assert (res["name"], res["count"]) == (f"pdf_export{gray}.zip", 3)
    assert [(n, _page_count(d)) for n, d in _unzip(res["base64"]).items()] == [
        (f"a_抽出{gray}.pdf", 3),
        (f"b_抽出{gray}.pdf", 1),
        (f"a_抽出{gray}_2.pdf", 1),
    ]
    assert list(run_tmp.iterdir()) == []


def test_items_over_200_continue_in_same_file(s):
    s.add_document(_doc("big.pdf", 201))
    job = _begin(s)
    assert _add(s, job, 2, _items(*range(200)), last=False)["pages"] == 200
    assert _add(s, job, 2, _items(200))["pages"] == 1
    assert _page_count(base64.b64decode(_end(s, job)["base64"])) == 201


def test_file_page_limit(s, monkeypatch):
    monkeypatch.setattr(pdf_engine, "MAX_PAGES", 3)
    job = _begin(s)
    _add(s, job, 0, _items(0, 1), last=False)
    with pytest.raises(ValueError):
        _add(s, job, 0, _items(2, 0))


@pytest.mark.parametrize(
    "file,items",
    [
        (0, []),
        (0, _items(*[0] * 201)),
        (-1, _items(0)),
        (5, _items(0)),
        (1, _items(-1)),
        (0, [*_items(0), {"pageInFile": 1, "clip": {"x": 0, "y": 0, "w": 0}}]),
    ],
    ids="empty over200 file-1 file5 page-1 clip".split(),
)
def test_bad_items_add_nothing(s, file, items):
    job = _begin(s)
    with pytest.raises(ValueError):
        _add(s, job, file, items)
    assert _add(s, job, 0, _items(0))["pages"] == 1
    assert _page_count(base64.b64decode(_end(s, job)["base64"])) == 1


def test_wrong_job_id(s):
    job = _begin(s)
    with pytest.raises(ValueError):
        _add(s, job + "x", 0, _items(0))
    assert call(s, "exportPdfAbort", jobId="nope") == {}  # 今の仕事は残る
    _add(s, job, 0, _items(0))
    with pytest.raises(ValueError):
        _end(s, "nope")


def test_other_file_before_last_is_error(s):
    job = _begin(s)
    _add(s, job, 0, _items(0), last=False)
    with pytest.raises(ValueError):
        _add(s, job, 1, _items(0))


def test_clip_page_uses_clip_size(s):
    job = _begin(s)
    clip = {"x": 20, "y": 20, "w": 50, "h": 40}
    _add(s, job, 0, [{"pageInFile": 0, "clip": clip}])
    data = base64.b64decode(_end(s, job)["base64"])
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        r = pdf[0].rect
    # 図の範囲の四辺に余白 (`svg_exporter.CLIP_MARGIN`) が付く。
    assert (r.width, r.height) == pytest.approx((62, 52))


def test_cover_fallback_count(s, monkeypatch):
    monkeypatch.setattr(cover_colors, "MAX_GRAY_IMAGE_PIXELS", 0)  # 色を採らせない
    cover = text("", 10, 22, w=30, original_text="zz", invisible=True)
    cover.dict_match = DictMatch("zz", "")
    area = Rect(0, 0, 60, 40)
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "#336699").save(buf, "PNG")
    image = ImageElement(bbox=area, rect=area, img_bytes=buf.getvalue())
    s.docs[0].pages[1].elements += [image, cover]
    assert _add(s, _begin(s), 0, _items(0, 1))["coverFallback"] == 1


@pytest.mark.parametrize(
    "action",
    [
        lambda s, job: call(s, "exportPdfAbort", jobId=job),
        lambda s, job: _begin(s),
        lambda s, job: call(s, "removeFile", fileIndex=1),
        lambda s, job: s.add_document(_doc("c.pdf", 1)),
        lambda s, job: s.close(),
    ],
    ids=["abort", "begin again", "remove file", "add file", "close"],
)
def test_job_is_dropped(s, run_tmp, action):
    """書き終えた PDF と書きかけの PDF が、一時フォルダに残らない。"""
    job = _begin(s)
    _add(s, job, 0, _items(0))
    _add(s, job, 1, _items(0), last=False)
    [folder] = run_tmp.iterdir()
    action(s, job)
    assert not folder.exists()
    with pytest.raises(ValueError):
        _add(s, job, 1, _items(1))
    with pytest.raises(ValueError):
        _end(s, job)


def test_failed_add_drops_job(s, run_tmp, monkeypatch):
    # 書き手の途中の例外で仕事を残さない (残ると次の Add が前のファイルの続きとして拒まれる)。
    def broken(_self, _specs):
        raise RuntimeError("broken")

    job = _begin(s)
    monkeypatch.setattr(pdf_engine.PdfWriter, "add_pages", broken)
    with pytest.raises(RuntimeError):
        _add(s, job, 0, _items(0))
    assert s.pdf_job is None
    assert list(run_tmp.iterdir()) == []


def test_failed_close_still_drops_job(s, run_tmp, monkeypatch):
    # 書き手を閉じるときの例外でも仕事と置き場を捨て、次の書き出しを始められる。
    original = pdf_engine.PdfWriter.close
    calls = []

    def close_once(self):
        calls.append(self)
        original(self)
        if len(calls) == 1:
            raise RuntimeError("close")

    job = _begin(s)
    _add(s, job, 0, _items(0), last=False)
    monkeypatch.setattr(pdf_engine.PdfWriter, "close", close_once)
    with pytest.raises(RuntimeError):
        _begin(s)
    assert s.pdf_job is None
    assert list(run_tmp.iterdir()) == []
    job = _begin(s)
    _add(s, job, 1, _items(0))
    assert _end(s, job)["count"] == 1


@pytest.mark.parametrize(
    "user,stem,gray,want",
    [
        (" a.PDF ", "doc", False, "a.pdf"),
        ("con", "doc", False, "_con.pdf"),
        ("LPT9.pdf", "doc", False, "_LPT9.pdf"),
        ("x/y", "doc", False, "x_y.pdf"),
        ('a\\b:c*d?e"f<g>h|i\x01j', "doc", False, "a_b_c_d_e_f_g_h_i_j.pdf"),
        ("名前. ", "doc", False, "名前.pdf"),
        (".", "doc", False, "doc_抽出.pdf"),
        ("", "doc", False, "doc_抽出.pdf"),
        (None, "doc", False, "doc_抽出.pdf"),
        ("  ", "doc", True, "doc_抽出_gray.pdf"),
        (None, "a:b", False, "a_b_抽出.pdf"),
        ("あ" * 200, "doc", False, "あ" * 116 + ".pdf"),  # 拡張子を入れて 120 文字まで
        ("a" * 115 + ". b", "doc", False, "a" * 115 + ".pdf"),  # 切った末尾のピリオド
    ],
)
def test_pdf_file_name(user, stem, gray, want):
    assert _pdf_file_name(user, stem, gray) == want
