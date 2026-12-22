"""テストが共有する準備の関数。"""

from dictionary.store import DictionaryStore
from model.document import Document, Page
from web import rpc_methods
from web.rpc_methods import WebSession
from web.undo_stack import UndoStack


def apply_dict(page: Page, store: DictionaryStore) -> int:
    """`page` に辞書を当て、置換した件数を返す。画面の「再適用」と同じ RPC を通す。"""
    session = WebSession(store, UndoStack())
    session.docs = [Document(source_path="a.pdf", pages=[page])]
    args = {"fileIndex": 0, "pageInFile": 0}
    return rpc_methods.dispatch(session, "reapplyDictPage", args)["count"]
