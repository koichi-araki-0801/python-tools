"""アップロードされた PDF バイト列を、未解析のページを並べた `Document` へ変換する。

ブラウザで選んだ PDF は `/upload` でバイト列として届く。大きな PDF (最大 2,500 ページ) を
開くときに待たせないよう、ここでは開けるかとページ数の上限だけを確かめ、ページは解析
しない。各ページは `index` だけを持つ空の `Page` (`parsed=False`) として並べ、使うときに
`rpc_methods.WebSession.ensure_parsed` が解析した `Page` へ差し替える。開いた PDF は
`Document.lazy` に持たせ、ファイルを一覧から外すときに閉じる。
"""

from __future__ import annotations

from engine.pdf_engine import open_lazy
from model.document import Document, Page


def open_document_bytes(name: str, data: bytes) -> Document:
    """受信バイト `data` を開き、未解析のページを並べた `Document` を返す。

    表示名 `name` を `source_path` へ、バイト長を `byte_size` へ載せる。
    """
    lazy = open_lazy(data)
    doc = Document(
        # source_path は実パスではなく「元の表示名」。書き出しファイル名の stem に使う。
        source_path=name,
        pages=[
            Page(index=i, width_pt=0.0, height_pt=0.0, parsed=False)
            for i in range(lazy.page_count)
        ],
        lazy=lazy,
    )
    # ファイルカードのサイズ表示用にバイト長を保持 (実パスが無く getsize できないため)。
    doc.byte_size = len(data)  # type: ignore[attr-defined]
    return doc
