"""RPC の関数が共有するもの: 開いている PDF の状態 (`WebSession`) と、引数の検査。"""

from __future__ import annotations

import dataclasses
import logging
import math
import shutil
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from engine.pdf_engine import ElementBudget, PdfWriter, RasterBudget
from model import text_style
from model.document import Document, Page
from model.elements import Element, Rect, TextElement

from web.commands import RevertDictMatchCommand

_log = logging.getLogger("pdftosvg")


@dataclasses.dataclass
class Clipboard:
    """切り取り・コピーの置き場 (1 件)。ページの位置ではなく ``file_id`` と ``Page`` で持つ
    (ファイルを外すと並びの番号がずれるため)。``snapshot`` は copy のときだけ持つ。``areas`` は
    cut の要素を囲んで選んだ範囲 (貼るときに、範囲の中の線も切り出す)、``spots`` はそのときの
    要素ごとの箱 (貼るまでに動いていたら、``areas`` は使わない)。"""

    kind: str
    file_id: int
    page: Page
    ids: List[int]
    snapshot: List[Element]
    areas: List[Rect]
    spots: Dict[int, Rect]


@dataclasses.dataclass
class PdfJob:
    """PDF 書き出しの仕事 1 本。元ファイルごとに 1 本の PDF を ``folder`` へ書く。

    ``writer`` は書きかけのファイル (``file_index``) の書き手で、``last`` で閉じる。
    ``done`` は書き終えた PDF の (置き場のパス, 元ファイル名の stem, 利用者の名前) の並び。
    """

    job_id: str
    grayscale: bool
    folder: Path
    done: List[Tuple[Path, str, Optional[str]]] = dataclasses.field(
        default_factory=list
    )
    used_files: set = dataclasses.field(default_factory=set)
    file_index: Optional[int] = None
    writer: Optional[PdfWriter] = None
    pages: int = 0

    def discard(self) -> None:
        """書き手を閉じてから置き場を消す (Windows は開いたファイルを消せないため、この順)。

        閉じるときに例外が出ても、書き手を外して置き場を消す (例外はそのまま上げる)。
        """
        try:
            if self.writer is not None:
                self.writer.close()
        finally:
            self.writer = None
            shutil.rmtree(self.folder, ignore_errors=True)


class WebSession:
    """Web UI 1 セッション分の状態。"""

    def __init__(self, store: DictionaryStore, undo):
        self.store = store
        self.undo = undo
        self.docs: List[Document] = []
        # クリック取り込み (dictSuggest) で折返し 2 行を連結するか。既定 OFF で、
        # チェックボックス ON のときだけ連結候補を返す (連結由来はエントリへ記録)。
        self.suggest_join: bool = False
        # 解析済みページの合計の予算。開いている全 PDF で共有し、ファイルを外したら戻す
        # (`engine/pdf_engine.py` の `_MAX_TOTAL_ELEMENTS` / `_MAX_TOTAL_RASTER_PIXELS`)。
        self.raster_budget = RasterBudget()
        self.element_budget = ElementBudget()
        self._next_file_id = 1
        # file_id -> [使った要素数, 使った画素数]。ファイルを外すときに予算へ戻す量。
        # ページの要素数から逆算しない (利用者が足した枠線・上書きは予算を使っていない)。
        self._taken: Dict[int, List[int]] = {}
        # id(page) -> (辞書の版番号, ページの指紋, [置換済み, 未置換])。`match_counts` 参照。
        self._match_cache: Dict[int, Tuple[int, int, Tuple[int, int]]] = {}
        # file_id -> まだ解析していないページの数。0 になったら開いたままの PDF を閉じる。
        self._unparsed: Dict[int, int] = {}
        self.clipboard: Optional[Clipboard] = None
        # PDF 書き出しの仕事 (1 本だけ)。ファイルの増減で fileIndex がずれるので、そのときは捨てる。
        self.pdf_job: Optional[PdfJob] = None

    def drop_pdf_job(self) -> None:
        """PDF 書き出しの仕事があれば捨て、置き場を消す。"""
        job, self.pdf_job = self.pdf_job, None
        if job is not None:
            job.discard()

    # ---- 参照ヘルパ ----
    def add_document(self, doc: Document) -> None:
        """開いた PDF を一覧の末尾へ足す。ファイルごとの固定の番号を振る。"""
        self.drop_pdf_job()
        doc.file_id = self._next_file_id
        self._next_file_id += 1
        self.docs.append(doc)

    def ensure_parsed(self, doc: Document, page_in_file: int) -> Page:
        """未解析のページを解析して差し替え、解析済みの `Page` を返す。

        ページを引数に取る RPC はすべて `page()` / `all_pages()` を通るので、画面が
        `parsePages` で解析し終える前のページに触っても、ここで先に解析される (安全網)。
        """
        pg = doc.pages[page_in_file]
        if pg.parsed:
            return pg
        self._unparsed.setdefault(
            doc.file_id, sum(1 for p in doc.pages if not p.parsed)
        )
        before = (self.element_budget.remaining, self.raster_budget.remaining)
        try:
            pg = doc.lazy.parse(page_in_file, self.raster_budget, self.element_budget)
        except Exception:  # noqa: BLE001
            # 1 ページが解析できなくても、ファイル全体を止めない。同じ大きさの白紙
            # (`failed`) に差し替えて先へ進む。例外のままにすると `parsePages` が毎回
            # 同じページで失敗し、後ろのページがいつまでも解析されない。
            _log.exception(
                "ページを解析できませんでした: %s p%d",
                doc.source_path,
                page_in_file + 1,
            )
            pg = doc.lazy.failed_page(page_in_file)
        taken = self._taken.setdefault(doc.file_id, [0, 0])
        taken[0] += before[0] - self.element_budget.remaining
        taken[1] += before[1] - self.raster_budget.remaining
        doc.pages[page_in_file] = pg
        self._release_if_done(doc)
        return pg

    def _release_if_done(self, doc: Document) -> None:
        """ファイルの全ページを解析し終えたら、開いたままの PDF (元のバイト列ごと) を閉じて手放す。"""
        left = self._unparsed[doc.file_id] - 1
        self._unparsed[doc.file_id] = left
        if left > 0 or doc.lazy is None:
            return
        doc.lazy.close()
        doc.lazy = None

    def close(self) -> None:
        """終了時に、開いたままの PDF をすべて閉じる。"""
        self.drop_pdf_job()
        for d in self.docs:
            if d.lazy is not None:
                d.lazy.close()
                d.lazy = None

    def match_counts(self, page: Page) -> Tuple[int, int]:
        """`_page_match_counts` を、辞書とページが前回と同じなら覚えた値で返す。

        画面はほぼすべての編集の後で `state` を取り直し、`state` は全ページについて辞書の
        照合を回す。2,000 ページ級では 1 回数秒かかるため、辞書の版番号とページの指紋
        (`_page_fingerprint`) が前回と同じページは数え直さない。編集のたびに覚えた値を
        消す仕組みを各コマンドへ入れずに済むよう、指紋で照合する形にしている。
        """
        key = (self.store.version, _page_fingerprint(page))
        hit = self._match_cache.get(id(page))
        if hit is not None and hit[:2] == key:
            return hit[2]
        counts = _page_match_counts(page, self.store)
        self._match_cache[id(page)] = (key[0], key[1], counts)
        return counts

    def take_elements(self, file_id: int, count: int) -> bool:
        """ファイルに足す要素の分だけ予算を使う。足りなければ何もせず偽。ファイルを外すと戻る。"""
        if not self.element_budget.take(count):
            return False
        self._taken.setdefault(file_id, [0, 0])[0] += count
        return True

    def doc(self, file_index: int) -> Document:
        return self.docs[file_index]

    def page(self, file_index: int, page_in_file: int) -> Page:
        return self.ensure_parsed(self.docs[file_index], page_in_file)

    def all_pages(self):
        """(fileIndex, pageInFile, Page) を順に列挙。未解析のページは解析してから返す。"""
        for fi, d in enumerate(self.docs):
            for pi in range(len(d.pages)):
                yield fi, pi, self.ensure_parsed(d, pi)

    def remove_document(self, file_index: int) -> None:
        """PDF を一覧から外し、開いたままの文書を閉じて、解析済みの分の予算を戻す。"""
        self.drop_pdf_job()
        d = self.docs.pop(file_index)
        if self.clipboard is not None and self.clipboard.file_id == d.file_id:
            self.clipboard = None
        for pg in d.pages:
            self._match_cache.pop(id(pg), None)
        self._unparsed.pop(d.file_id, None)
        elements, pixels = self._taken.pop(d.file_id, (0, 0))
        self.element_budget.give_back(elements)
        self.raster_budget.give_back(pixels)
        if d.lazy is not None:
            d.lazy.close()


# ---- 状態のスナップショット ----
def live_texts(page: Page) -> List[TextElement]:
    """未削除の文字 (リストの並び順)。"""
    return [e for e in page.elements if isinstance(e, TextElement) and not e.deleted]


def _page_match_counts(page: Page, store: DictionaryStore) -> Tuple[int, int]:
    """手順 2 のページ件数 `[置換済み, 未置換]`。`_rpc_planPage` が返す行と同じ述語で数える
    (置換済み = `dict_match` を持つ文字要素、未置換 = 辞書に一致するが未適用の候補)。
    レールのタグ・件数カード・手順 4 のまとめはこの数から描くため、`planPage` の行数と
    ここの数が食い違うと画面の中で件数が合わなくなる。"""
    texts = [e for e in live_texts(page) if not e.manual_cover]
    applied = sum(e.dict_match is not None for e in texts)
    if not store.all():
        return applied, 0
    # 候補 (未置換) は `plan_replacements` の結果から直接数える。`_rpc_planPage` は候補を
    # 「`dict_match` が無い文字要素」の側からも絞るが、`plan_replacements` が返す要素は
    # その条件を満たすものだけなので、再走査せずに数えても行数は一致する。
    waiting = {id(e) for e in texts if e.dict_match is None}
    plans = dict_apply.plan_replacements(page, store)
    pending = sum(id(rep.element) in waiting for rep in plans)
    return applied, pending


def _page_fingerprint(page: Page) -> int:
    """辞書の一致数 (`_page_match_counts`) を左右する、ページの文字要素の値の指紋。

    `dictionary/apply.py` の照合が見る値だけを入れる: 対象の絞り込み (`_text_elements` の
    deleted / manual_cover)、折返しの判定 (`is_wrap_follower` の bbox / origin_y /
    font_size / stretch_x)、行の中の並び (origin_x)、照合する文字 (text)、置換済みか (dict_match)、
    文字の向き (rotation。向きのある文字は折返し連結から外れる)、行を分け直したか (reflow。
    分け直した文字はまとめ直さない)、手で文言を
    決めたか (`text_style.is_hand_worded`。決めた要素は置換し直さない)。
    照合が新しい値を見るようになったら、ここにも足すこと (足し忘れると覚えた古い件数が返る)。
    """
    return hash(
        tuple(
            (
                e.id,
                e.text,
                e.deleted,
                e.manual_cover,
                e.dict_match is None,
                e.bbox.x,
                e.bbox.y,
                e.bbox.w,
                e.bbox.h,
                e.origin_x,
                e.origin_y,
                e.font_size,
                e.stretch_x,
                e.rotation,
                e.reflow,
                text_style.is_hand_worded(e),
            )
            for e in page.elements
            if isinstance(e, TextElement)
        )
    )


def has_ocr_layer(pg: Page) -> bool:
    """不可視の OCR 文字層を持つか。手動の上書き (`manual_cover`) も `invisible` だが
    利用者が置いたものなので数えない。"""
    return any(
        isinstance(e, TextElement) and e.invisible and not e.manual_cover
        for e in pg.elements
    )


def is_move_blocked(pg: Page) -> bool:
    """文字や線を動かせないページか (画像の背景が文字の位置を決めているため)。"""
    return pg.background is not None or pg.is_scanned or has_ocr_layer(pg)


def int_arg(value) -> int:
    """クライアントが送る整数引数を int にする。変換できなければ日本語の ``ValueError``。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"数値の指定が正しくありません: {value!r}") from None


def page_arg(s: WebSession, args: dict) -> Page:
    """``fileIndex`` と ``pageInFile`` の指すページ。足りない・範囲の外なら ``ValueError``。"""
    try:
        fi, pi = int(args["fileIndex"]), int(args["pageInFile"])
        if not (0 <= fi < len(s.docs) and 0 <= pi < len(s.docs[fi].pages)):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("ページの指定が正しくありません。") from None
    return s.page(fi, pi)


def id_set_arg(args: dict, key: str = "elIds") -> set:
    """``args[key]`` を要素 id の集合にする。配列以外 (文字列など) は ``ValueError``。"""
    raw = args.get(key, [])
    if not isinstance(raw, (list, tuple)):
        raise ValueError(
            f"要素の指定が正しくありません（{key} は配列で指定してください）。"
        )
    return {int_arg(i) for i in raw}


def parse_rect_arg(
    args: dict, key: str, pg: Page, *, inside_page: bool = True
) -> Optional[Rect]:
    """``args[key]`` の ``{x, y, w, h}`` をページ座標の矩形にする。無ければ None。

    クライアントが送る値なので信用しない: 数値 4 つ・有限・正の寸法を常に要求し、
    外れたら ``ValueError`` (ディスパッチャが ``{ok:false, error}`` にする)。
    ``inside_page=False`` は矩形自体が成果物に残らない用途 (範囲削除の選択) のためで、
    ページの外まで引いた選択も許す。
    """
    c = args.get(key)
    if c is None:
        return None
    if not isinstance(c, dict):
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。x・y・w・h を持つ値が必要です。"
        )
    try:
        x, y, w, h = (float(c[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。x・y・w・h は数値で指定してください。"
        ) from exc
    if any(not math.isfinite(v) for v in (x, y, w, h)):
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。有限の数値で指定してください。"
        )
    if w <= 0 or h <= 0:
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。幅と高さは正の値にしてください。"
        )
    if inside_page:
        if x < 0 or y < 0:
            raise ValueError(
                f"範囲の指定が正しくありません（{key}）。ページの内側で指定してください。"
            )
        if x + w > pg.width_pt + 0.5 or y + h > pg.height_pt + 0.5:
            raise ValueError(
                f"範囲の指定が正しくありません（{key}）。ページの内側で指定してください。"
            )
    return Rect(x, y, w, h)


def parse_areas(args: dict, pg: Page) -> List[Rect]:
    """``areas`` 引数 (「選んで編集」で囲んだ範囲の並び) を矩形にする。無ければ空。"""
    raw = args.get("areas") or []
    if not isinstance(raw, list) or None in raw:
        raise ValueError(
            "範囲の指定が正しくありません（areas は配列で指定してください）。"
        )
    return [parse_rect_arg({"areas": r}, "areas", pg, inside_page=False) for r in raw]


def parse_clip(args: dict, pg: Page) -> Optional[Rect]:
    """``clip`` 引数をページ座標の矩形にする (`parse_rect_arg` の別名)。"""
    return parse_rect_arg(args, "clip", pg)


def edit_filter(pg: Page) -> Callable[[Element], bool]:
    """このページで直せる文字かを答える関数 (欄・まとめての適用・選択が同じ条件を使う)。"""
    blocked = is_move_blocked(pg)

    def can_edit(e: Element) -> bool:
        if not isinstance(e, TextElement) or not text_style.is_edit_target(e):
            return False
        return not (blocked and text_style.is_raw_text(e))

    return can_edit


def find_text_element(pg: Page, el_id: int) -> Optional[TextElement]:
    for e in pg.elements:
        if e.id == el_id and isinstance(e, TextElement) and not e.deleted:
            return e
    return None


def hidden_lines(pg: Page, el: TextElement) -> List[TextElement]:
    """`el` に置き換えたか、つないだときに隠した後続行。"""
    ids = set(el.dict_revert.extra_ids)
    return [e for e in pg.elements if e.id in ids and isinstance(e, TextElement)]


def unfold_command(pg: Page, el: TextElement) -> RevertDictMatchCommand:
    """`el` を、置換する前か行をつなぐ前へ戻すコマンド。"""
    return RevertDictMatchCommand(pg, el, hidden_lines(pg, el))


def page_location(s: WebSession, file_id: int, page: Page) -> Optional[Tuple[int, int]]:
    """``file_id`` の文書の中で ``page`` が今どの位置にあるか (fileIndex, pageInFile)。"""
    for fi, d in enumerate(s.docs):
        if d.file_id != file_id:
            continue
        for pi, cand in enumerate(d.pages):
            if cand is page:
                return fi, pi
    return None
