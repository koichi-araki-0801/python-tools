"""テストが共有する準備の関数。"""

import io

from dictionary.store import DictionaryStore
from model.document import Document, Page
from model.elements import DictMatch, LineElement, Rect, TextElement
from web import rpc_methods
from web.rpc_common import WebSession
from web.undo_stack import UndoStack


def call(s: WebSession, method: str, page: int = 0, **args) -> dict:
    """画面と同じ RPC を呼ぶ。省略すると、最初のファイルの 1 ページ目を指す。"""
    return rpc_methods.dispatch(s, method, {"fileIndex": 0, "pageInFile": page, **args})


def open_session(*pages: Page) -> WebSession:
    """`pages` を並べた文書「部品表.pdf」を開いた状態を作る。"""
    s = WebSession(DictionaryStore(), UndoStack())
    s.docs = [Document(source_path="部品表.pdf", pages=list(pages))]
    return s


def remove_file(s: WebSession, index: int = 0) -> None:
    """一覧の `index` 番目のファイルを外す。"""
    call(s, "removeFile", fileId=s.docs[index].file_id)


def by_id(s: WebSession, el_id: int, page: int = 0):
    """最初のファイルの `page` ページ目 (0 始まり) から、id で要素を引く。"""
    return next(e for e in s.docs[0].pages[page].elements if e.id == el_id)


def text(s: str, x: float, y: float, *, size=12.0, w=40.0, **kw) -> TextElement:
    """1 行の文字。`y` はベースラインで、箱はその上へ `size` の高さを取る。"""
    box = Rect(x, y - size, w, size)
    return TextElement(bbox=box, text=s, font_size=size, origin_x=x, origin_y=y, **kw)


def wrapped(s: str, w: float, **kw) -> TextElement:
    """2 行に折り返した文字 (ベースライン 61 と 72・右揃え) を、1 つの語 `s` に置換した要素。"""
    base = dict(
        bbox=Rect(100, 50, w, 22),
        original_text="x",
        font_size=9.0,
        wrap_align="right",
        line_pitch=11.0,
        wrap_line_count=2,
        origin_x=100,
        origin_y=72.0,
    )
    return TextElement(text=s, **{**base, **kw})


def png(image) -> bytes:
    """Pillow の画像を PNG のバイト列にする。"""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def sample_page() -> Page:
    """200x300 のページ: 置換済みの見出し「品番」・本文「A-1042」・横の罫線。"""
    header = TextElement(
        bbox=Rect(10, 10, 40, 12),
        text="品番",
        original_text="Item No.",
        origin_x=10,
        origin_y=20,
        is_header=True,
        dict_match=DictMatch(source="Item No.", target="品番"),
    )
    body = TextElement(
        bbox=Rect(10, 40, 60, 12), text="A-1042", origin_x=10, origin_y=50
    )
    rule = LineElement(bbox=Rect(10, 30, 180, 0), x0=10, y0=30, x1=190, y1=30)
    return Page(0, 200, 300, elements=[header, body, rule])


def apply_dict(page: Page, store: DictionaryStore) -> int:
    """`page` に辞書を当て、置換した件数を返す。画面の「適用」と同じ RPC を通す。"""
    session = WebSession(store, UndoStack())
    session.docs = [Document(source_path="a.pdf", pages=[page])]
    return call(session, "reapplyDictPage")["count"]
