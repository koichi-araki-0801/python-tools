"""PyMuPDF を用いて PDF を中間ドキュメントモデルへ抽出する。

ライセンス注意: PyMuPDF は AGPL。社内配布前提のため採用しているが、外部配布が
必要になった場合はこのモジュールだけを BSD エンジン (pypdfium2) 等へ差し替える。
"""

from __future__ import annotations

import bisect
import functools
import io
import logging
import math
import re
from pathlib import Path
from typing import (
    Callable,
    Dict,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import pymupdf  # PyMuPDF
from model import fonts
from model.document import Document, Page, RasterBackground
from model.elements import (
    UPRIGHT_ORIENT,
    Dash,
    Element,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    sanitize_text,
)
from model.geometry_ops import fmt_num, rect_d
from model.pdf_ops import (
    FontFace,
    ImageOp,
    Ink,
    LineOp,
    Op,
    PathOp,
    PdfPageSpec,
    RectOp,
    Rgba,
    Segments,
    TextOp,
)
from PIL import Image

from engine import classify, image_bytes, symbol_maps, sys_fonts
from engine.colors import int_to_hex, rgbf_to_hex, with_opacity

_log = logging.getLogger("pdftosvg")

# span flags ビット
_FLAG_ITALIC = 1 << 1
_FLAG_BOLD = 1 << 4

_SCAN_RENDER_SCALE = 2.0  # スキャンページのラスタ化倍率

# ラスタ化の資源上限。MediaBox は攻撃者が自由に書ける値で、実測では 20000x20000 pt・実体
# 3,610 バイトの PDF が素通りし 40000x40000 = 4.8 GB を確保して 36〜42 秒かかった。
# 上限に当たったら**縮小 degrade** する (GUI 操作の途中で無言の 40 秒停止が最悪であり、
# 可視な劣化のほうがまし)。縮小しても収まらないページは背景を諦めて None を返す。
MAX_RASTER_PIXELS = 16_000_000  # 1 ページの出力ピクセル数 (A4 @2.0 = 2.2M px の約 7 倍)
# 1 ページで変換する画像 (`image_bytes`) の画素数の合計
_MAX_CONVERTED_PIXELS = 4 * MAX_RASTER_PIXELS
_MIN_RENDER_SCALE = 0.25  # これ以下には縮めない (縮めても読めないため諦めへ倒す)
# 開いている全 PDF の解析済みページの合計のラスタ予算 (ページ上限だけでは足りない)
_MAX_TOTAL_RASTER_PIXELS = 128_000_000
MAX_PAGES = 2_500  # 受け付けるページ数と、1 つの PDF に書き出すページ数の上限

# 要素数の資源上限。ラスタ予算がページ寸法を押さえるのと同じ理由で、**ベクターページの
# 要素数**も PDF 作成者が自由に決められる値である。要素数は seqno 照合・折返しグループ化
# (`dictionary/apply.py`) など後段すべての係数になるため、抽出の時点で頭を押さえる。
# 上限に当たったページは要素を切り捨てて `Page.truncated` を立てる (無言で固まるより、
# 可視な劣化のほうがまし = ラスタ背景の degrade と同じ判断)。
MAX_PAGE_ELEMENTS = 12_000  # 1 ページに積む要素数 (実運用の密なページで 1〜2 千)
# 開いている全 PDF の解析済みページの合計 (上限内のページを大量に並べる形を止める)。
# 2,500 ページ x 平均 192 要素 (実 PDF の実測) = 48 万に余裕を見た値。
_MAX_TOTAL_ELEMENTS = 600_000

# クリップ 1 個あたりの item 数上限。PDF 作成者 (= 攻撃者) が決められる値なので、
# 巨大なパスで `d` 文字列を膨らませる形を止める。超過したクリップは
# **適用せず** 矩形のまま貼る (degrade。読み込み自体は止めない)。
MAX_CLIP_ITEMS = 1_000

# seqno 照合の索引パラメータ。候補は行バンド (高さ `_SEQNO_BAND_PT`) に登録し、
# クエリと y が重なるバンドだけを見る。重なりが正なら y も必ず重なるので、
# バンド絞り込みは結果を変えない (同点は元の並び順で解決する `_best_seqno` 参照)。
_SEQNO_BAND_PT = 16.0
# 1 候補が跨いでよいバンド数。これを超える (= ページ半分より高い) 候補は `tall` へ寄せる。
# `fill-shade` の無限大 bbox がここに落ちる。登録は候補あたり最大この数なので、索引の
# メモリもここで頭が押さえられる。
_SEQNO_MAX_BANDS = 32
# `tall` の上限。超えたらバンド索引が意味を失うので**照合そのものを諦める**
# (z は抽出順のフォールバックになる。走査し続けるより諦めるほうがよい)。
_SEQNO_MAX_TALL = 256
# 索引を組む候補数の上限。索引の構築自体も候補数に比例するので、桁違いの候補が来たら
# 組まずに諦める (`get_texttrace` の件数はページ作成者の裁量で、要素数予算より前に来る)。
_SEQNO_MAX_CANDIDATES = 50_000
# 1 クエリで見る候補数の上限。同一バンドへ候補を敷き詰める細工に対する最後の歯止め。
_SEQNO_MAX_SCAN = 1_024

# 文字を描かない PDF 描画モード (3 = 不可視、7 = クリップへ足すだけ)。`get_text("dict")` の
# span はモードを持たないので、`get_texttrace()` の `type` を seqno 経由で写す。
_INVISIBLE_RENDER_MODES = frozenset({3, 7})


def _invisible_seqnos(traces: List[dict]) -> "set[int]":
    """すべてのエントリが不可視モードである seqno の集合。可視と混在する seqno は含めない
    (誤って本物の文字を消さない側へ倒す)。"""
    visible: "set[int]" = set()
    invisible: "set[int]" = set()
    for t in traces:
        target = invisible if t.get("type") in _INVISIBLE_RENDER_MODES else visible
        target.add(t["seqno"])
    return invisible - visible


# 表示上の文字の進む向き (SVG 座標の単位ベクトル) と `TextElement.rotation` の対応。
_DIR_ROTATIONS = (
    ((1.0, 0.0), 0),
    ((0.0, 1.0), 90),
    ((-1.0, 0.0), 180),
    ((0.0, -1.0), 270),
)
_DIR_TOL = 1e-3  # 向きの各成分の許容誤差


def _text_rotation(direction, rot: "pymupdf.Matrix | None") -> int:
    """行の `dir` を表示上へ写し、`TextElement.rotation` (0/90/180/270) を決める。

    4 方向のどれにも当たらない斜めの文字は 0 とする。回転の無いページでも縦の軸ラベルを
    90/270 にするため、`rot` が無くても `dir` から決める。
    """
    dx, dy = direction
    if rot is not None:
        # 平行移動を除いた線形部分だけを掛ける (向きはベクトルなので)
        dx, dy = dx * rot.a + dy * rot.c, dx * rot.b + dy * rot.d
    for (ex, ey), rotation in _DIR_ROTATIONS:
        if abs(dx - ex) <= _DIR_TOL and abs(dy - ey) <= _DIR_TOL:
            return rotation
    return 0


def _to_display(p, rot: "pymupdf.Matrix | None"):
    """PyMuPDF の点・矩形・四辺形を表示上の空間へ写す (矩形は 4 隅を囲む箱になる)。

    `rot` が無ければ `p` をそのまま返す (単位行列を掛けると `-0.0` が生まれ、回転の無い
    ページの出力が変わるため掛けない)。
    """
    return p if rot is None else p * rot


def _map_xyxy(box, rot: "pymupdf.Matrix | None") -> tuple:
    """`(x0, y0, x1, y1)` を表示上へ写し、4 隅を囲む軸に揃った箱として返す。"""
    if rot is None:
        return tuple(box)
    return tuple(pymupdf.Rect(box) * rot)


def _pt(p) -> str:
    return f"{fmt_num(p[0])},{fmt_num(p[1])}"


def _xy(p: Tuple[float, float], rot: "pymupdf.Matrix | None") -> Tuple[float, float]:
    """`get_cdrawings` の点 `(x, y)` を表示上へ写す。

    写す計算は PyMuPDF に任せる (MuPDF は 32 ビットの小数で計算するので、同じ式を Python で書くと
    下位の桁が変わり、書き出しの数字が変わりうる)。回転の無いページはそのまま返す。
    """
    return p if rot is None else tuple(pymupdf.Point(p) * rot)


def _rect_item(r: Tuple[float, float, float, float], rot) -> Tuple[float, ...]:
    """`get_cdrawings` の矩形 (項目 `re`) を、向きをそろえて表示上へ写す。`get_cdrawings` は
    PDF に書かれた向きのまま返す (幅や高さが負の矩形がある)。"""
    x0, y0, x1, y1 = r
    return _map_xyxy((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), rot)


def _quad_item(q, rot) -> Tuple[Tuple[float, float], ...]:
    """`get_cdrawings` の四辺形 (項目 `qu`) の 4 隅 (左上, 右上, 左下, 右下) を表示上へ写す。"""
    return q if rot is None else tuple(tuple(p) for p in pymupdf.Quad(q) * rot)


class RasterBudget:
    """解析済みページの合計のラスタ化ピクセル予算。1 ページの上限だけでは「上限内のページを
    大量に並べる」形を止められないので、開いている全 PDF で 1 つの予算を持ち回る
    (`web/rpc_common.WebSession` が持つ)。ファイルを閉じたら `give_back` で戻す。"""

    def __init__(self, total: int = _MAX_TOTAL_RASTER_PIXELS) -> None:
        self.total = total
        self.remaining = total

    def take(self, pixels: int) -> bool:
        if pixels > self.remaining:
            return False
        self.remaining -= pixels
        return True

    def give_back(self, pixels: int) -> None:
        self.remaining = min(self.total, self.remaining + pixels)


class ElementBudget:
    """解析済みページの合計の要素数予算 (`RasterBudget` と同じ持ち回り方)。

    1 ページの上限だけでは「上限内のページを大量に並べる」形を止められない。
    """

    def __init__(self, total: int = _MAX_TOTAL_ELEMENTS) -> None:
        self.total = total
        self.remaining = total

    def take(self, count: int = 1) -> bool:
        if count > self.remaining:
            return False
        self.remaining -= count
        return True

    def give_back(self, count: int) -> None:
        self.remaining = min(self.total, self.remaining + count)


class _PageElements:
    """1 ページへ積む要素の受け皿。ページ上限と文書予算のどちらかに当たったら
    `full` を立て、以降の追加を捨てて `Page.truncated` を立てる。

    呼び出し側は `full` を見てループを畳む (ループを続けても捨てられるだけなので、
    「上限に当たった後も全 span を走査する」無駄を作らない)。
    """

    def __init__(self, page: Page, budget: "ElementBudget | None") -> None:
        self.page = page
        self.budget = budget
        self.full = False
        self._count = 0

    def z(self, seqno: int) -> int:
        """次に積む要素の重なり順。描かれた順 `seqno` が同じものは、積んだ順に重ねる。"""
        return seqno * _Z_TIER + self._count

    def add(self, element: Element) -> bool:
        if self.full:
            return False
        if len(self.page.elements) >= MAX_PAGE_ELEMENTS or (
            self.budget is not None and not self.budget.take()
        ):
            self.full = True
            self.page.truncated = True
            return False
        self.page.elements.append(element)
        self._count += 1
        return True


class PdfOpenError(ValueError):
    """PDF を開けなかった。PyMuPDF の例外は `__cause__` に残し、文言は利用者向けの日本語。"""


def _open_stream(data: bytes) -> "pymupdf.Document":
    """`pymupdf.open` の失敗を `PdfOpenError` へ包む (PyMuPDF の例外を外へ出さない)。

    一時ファイルを経由せずメモリ上のバイト列から開く。開いたまま持つ (`_LazyPdf`) ので、
    Windows で「開いているファイルは消せない」問題を避けるため。
    """
    try:
        return pymupdf.open(stream=data, filetype="pdf")
    except (RuntimeError, ValueError, OSError) as exc:
        raise PdfOpenError(
            "PDF を開けませんでした。ファイルが壊れているか、PDF ではない可能性があります。"
        ) from exc


def _check_openable(pdf: "pymupdf.Document") -> None:
    """読み込めない PDF を利用者向けの文言の `ValueError` で拒否する。"""
    # 開封パスワード付き (user password) は復号手段を持たないので明示拒否する。
    # 検査せずに進めると PyMuPDF の `document closed or encrypted` がそのまま UI へ
    # 出て、利用者に「パスワード保護」と伝わらない。権限制限のみ (owner password
    # だけ・`needs_pass` が偽) の PDF は抽出 API が権限を強制しないので通常どおり読む。
    if pdf.needs_pass:
        raise ValueError(
            "パスワード保護された PDF は読み込めません (開封パスワードを解除して"
            "ください)。"
        )
    if pdf.page_count > MAX_PAGES:
        raise ValueError(
            f"PDF のページ数（{pdf.page_count:,} ページ）が、読み込める上限"
            f"（{MAX_PAGES:,} ページ）を超えています。"
            "必要なページだけを別の PDF に保存してから読み込んでください。"
        )


# MuPDF のキャッシュを空ける間隔 (ページ数) と、空ける割合 (100 = 全部)。
_STORE_SHRINK_PAGES = 50
_EMPTY_STORE_PERCENT = 100


class _LazyPdf:
    """開いたままの PDF。ページは `parse` で 1 ページずつ解析する。

    大きな PDF を開くときに全ページを解析すると待たせるので、開く時点ではページ数だけを
    数え、ページは使うときに解析する (呼び出し側は `web/rpc_common.WebSession`)。
    PyMuPDF の文書はスレッド安全ではないため、呼び出し側は RPC のロックの中から 1 本ずつ
    呼ぶ。予算は開いている全 PDF で共有するものを呼び出し側が渡す。
    """

    def __init__(self, pdf: "pymupdf.Document") -> None:
        self._pdf = pdf
        self._parsed = (
            0  # これまでに解析したページの数 (キャッシュを空ける区切りに使う)
        )

    @property
    def page_count(self) -> int:
        return self._pdf.page_count

    def parse(self, index: int, raster: RasterBudget, elements: ElementBudget) -> Page:
        """`index` 番目のページを解析する。全ページ一括 (`load_document`) と同じ結果を返す。

        MuPDF は読んだページのフォントや画像をキャッシュに溜め続け、大きな PDF では 1 プロセスで
        数百 MB になる (空きメモリの少ない端末では、解析がほぼ倍遅くなる)。`_STORE_SHRINK_PAGES`
        ページごとに空ける。空けた直後の 1 ページだけ、読み直しの分だけ遅くなる。
        """
        self._parsed += 1
        if self._parsed % _STORE_SHRINK_PAGES == 0:
            pymupdf.TOOLS.store_shrink(_EMPTY_STORE_PERCENT)
        return _extract_page(self._pdf[index], index, raster, elements)

    def failed_page(self, index: int) -> Page:
        """解析できなかったページの代わりにする、同じ大きさの白紙。大きさも取れなければ A4。"""
        try:
            rect = self._pdf[index].rect
        except Exception:  # noqa: BLE001 - 壊れたページは開くだけでも例外が出うる
            rect = pymupdf.paper_rect("a4")
        return Page(index, rect.width, rect.height, failed=True)

    def close(self) -> None:
        if not self._pdf.is_closed:
            self._pdf.close()


def open_lazy(data: bytes) -> _LazyPdf:
    """PDF を開き、読み込めるかとページ数の上限だけを確かめて `_LazyPdf` を返す。"""
    pdf = _open_stream(data)
    try:
        _check_openable(pdf)
    except ValueError:
        pdf.close()
        raise
    return _LazyPdf(pdf)


def load_document(path: str) -> Document:
    """PDF を開き、全ページを解析した Document を構築する。"""
    with open(path, "rb") as f:
        lazy = open_lazy(f.read())
    doc = Document(source_path=path)
    budget = RasterBudget()
    elements = ElementBudget()
    try:
        for i in range(lazy.page_count):
            doc.pages.append(lazy.parse(i, budget, elements))
    finally:
        lazy.close()
    return doc


def _scan_inputs(
    page: "pymupdf.Page", textpage: "pymupdf.TextPage"
) -> Tuple[int, float, float]:
    """スキャン判定 (`classify.is_scanned`) へ渡す 文字数・ページ面積・画像面積 を取り出す。

    PyMuPDF に触れる部分をここへ寄せ、`classify` を純粋関数に保つ。画像面積は
    `pymupdf.Rect` の幅・高さから出す (逆向きの矩形の幅をどう扱うかを `Rect` に任せたまま
    変えないため。タプルから引き算で出すとそこが変わりうる)。

    文字数は呼び手が rawdict にも使う `textpage` から数える (文字の読み取りを 1 ページで 1 回に
    する)。画像は `get_image_info` のまま別に取る: rawdict のフラグはページの外を切るので、同じ
    textpage から取ると、ページからはみ出す画像の面積が変わり、判定が変わりうる。
    `get_image_info` は描画命令を読み直すので、判定に面積が要るページでだけ呼ぶ (要らなければ 0)。
    """
    text_chars = len(page.get_text("text", textpage=textpage).strip())
    page_area = abs(page.rect.width * page.rect.height)
    image_area = 0.0
    if not classify.needs_image_area(text_chars):
        return text_chars, page_area, image_area
    for info in page.get_image_info():
        bbox = info.get("bbox")
        if bbox:
            r = pymupdf.Rect(bbox)
            image_area += abs(r.width * r.height)
    return text_chars, page_area, image_area


class _TextReader:
    """文字の塊を要素にして、ページへ積む。"""

    def __init__(
        self,
        page: "pymupdf.Page",
        traces: List[dict],
        rot: "pymupdf.Matrix | None",
        sink: _PageElements,
    ) -> None:
        self._rot = rot
        self._sink = sink
        self._index = _SeqnoIndex(
            [(t["seqno"], Rect.from_xyxy(*t["bbox"])) for t in traces]
        )
        # 照合を諦めた索引は何にも当たらないので、不可視の集合も作らない
        self._invisible = set() if self._index.degraded else _invisible_seqnos(traces)
        self._last_seqno = 0
        try:
            self._repairs = _page_repairs(page, traces)
        except Exception:  # noqa: BLE001 - 壊れたフォント名を集められなくてもページは出す
            _log.warning(
                "ページ %d: 読み取れない文字を探せなかった",
                sink.page.index + 1,
                exc_info=True,
            )
            self._repairs = {}
            sink.page.unreadable_text = True

    def add_block(self, block: dict) -> None:
        for line in block.get("lines", []):
            rotation = _text_rotation(line.get("dir", (1.0, 0.0)), self._rot)
            for span in line.get("spans", []):
                if self._sink.full:
                    return
                self._add_span(span, rotation)

    def _add_span(self, span: dict, rotation: int) -> None:
        if span.get("font") in self._repairs:
            span, unreadable = _repair_span(span, self._repairs[span["font"]])
            if unreadable:
                self._sink.page.unreadable_text = True
        # 照合できない文字は、直前の文字と同じ順に重ねる。不可視とはみなさない (本物の文字を
        # 消さないため)。
        matched = self._index.match(Rect.from_xyxy(*span["bbox"]), None)
        seqno = matched if matched is not None else self._last_seqno
        for part in _split_span(span):
            el = _text_element(
                part,
                self._sink.z(seqno),
                invisible=matched in self._invisible,
                rot=self._rot,
                rotation=rotation,
            )
            if el is not None:
                self._last_seqno = seqno
                self._sink.add(el)


def _extract_page(
    page: "pymupdf.Page",
    index: int,
    budget: "RasterBudget | None" = None,
    elements: "ElementBudget | None" = None,
) -> Page:
    """1 ページを Page へ抽出する。スキャン判定ならラスタ背景のみ、ベクターなら
    テキスト/画像/描画を PDF の実ペイント順 (seqno) を復元した z 付きで積む。"""
    rect = page.rect  # 表示上 (回転後) の寸法
    textpage = page.get_textpage(flags=pymupdf.TEXTFLAGS_RAWDICT)
    scanned = classify.is_scanned(*_scan_inputs(page, textpage))
    p = Page(
        index=index,
        width_pt=rect.width,
        height_pt=rect.height,
        is_scanned=scanned,
    )

    if scanned:
        # `None` = ラスタ化を省略した (上限超過)。背景無しのまま返し、`web/rpc_methods.py` の
        # `_rpc_state` が `noBackground` として数え `app.js` がトーストで伝える
        # (`Page.truncated` と同じ通知経路。無言で欠落させない)。
        p.background = _render_background(page, budget)
        return p

    # 重なり順は、PDF が実際に描いた順 (seqno) から決める。get_text は読み順、get_drawings はパス順で
    # 返すので、そのまま積むと「塗りが先・白い文字が後」が逆転し、文字が四角に隠れる。
    traces = page.get_texttrace()
    # 文字ごとの位置が要るので rawdict で取る (`_span_text_box` が前後の空白を外す)。
    blocks = page.get_text("rawdict", textpage=textpage).get("blocks", [])
    # 描いた順番 (`get_bboxlog`) は描画命令を読み直すので、画像の塊があるページでだけ取る
    images = None
    # 文字・描画・画像・クリップは `/Rotate` を掛ける前の座標で返る。要素へ入れる座標だけを表示上へ
    # 写し、seqno とクリップの照合は回転前の箱どうしで行う。
    rot = page.rotation_matrix if page.rotation else None
    # 描画は 2 回取ると走査が二重になるので、クリップも返る `extended=True` で 1 回だけ取る。
    # `get_drawings` は結果を PyMuPDF の Point などへ包み直すだけで、その分が重いので、包む前の
    # `get_cdrawings` を読む (点はタプル、矩形は向きをそろえる前の 4 つ組で返る)。
    drawings = page.get_cdrawings(extended=True)
    clip_index = _clip_index(drawings)
    sink = _PageElements(p, elements)
    texts = _TextReader(page, traces, rot, sink)
    pictures = _ImageReader(p, clip_index, rot)

    for block in blocks:
        if sink.full:
            break
        if block.get("type") != 1:
            texts.add_block(block)
            continue
        if images is None:
            images = _ImageOrder(page, sum(1 for b in blocks if _is_stencil(b)))
        bbox = Rect.from_xyxy(*block["bbox"])
        paint = None
        if _is_stencil(block):
            seqno, paint = images.mask(bbox)
        else:
            seqno = images.image(bbox)
        img = pictures.element(block, sink.z(seqno), paint)
        if img is not None:
            sink.add(img)

    shapes = list(_shapes(drawings))
    lower = sum(s.multiply for s in shapes) <= _MAX_MULTIPLY
    letters = [e for e in p.elements if _is_visible_text(e)]
    for shape in shapes:
        if sink.full:
            break
        z = sink.z(int(shape.drawing.get("seqno") or 0))
        for el in _drawing_elements(shape.drawing, z, rot, shape.opacity):
            if shape.multiply and lower:
                el.z = _z_under_text(el, letters)
            sink.add(el)

    return p


class _Shape(NamedTuple):
    """`get_cdrawings` の図形 1 つと、それを囲むまとまり (group) から決まる描き方。"""

    drawing: dict
    opacity: float
    multiply: bool  # 下の色に掛け合わせて塗るか (蛍光ペンの帯がこの塗り方)


def _shapes(drawings: List[dict]) -> "Iterator[_Shape]":
    """描画の並びから図形だけを取り出す。clip は画像へ紐づけるので、ここでは飛ばす。

    まとまりの中身は、`level` がまとまりより深いことで分かる:

        group level=1 / f level=2 / f level=2 / f level=1   -> 中身は前の 2 つ
    """
    groups: List[Tuple[int, float, bool]] = []  # (level, 不透明度の積, 掛け合わせるか)
    for drawing in drawings:
        level = drawing.get("level") or 0
        while groups and groups[-1][0] >= level:
            groups.pop()
        _level, opacity, multiply = groups[-1] if groups else (0, 1.0, False)
        kind = drawing.get("type")
        if kind == "group":
            opacity *= drawing.get("opacity", 1.0)
            multiply = multiply or drawing.get("blendmode") == "Multiply"
            groups.append((level, opacity, multiply))
        elif kind in ("f", "s", "fs"):
            yield _Shape(drawing, opacity, multiply)


# 文字の下へ移す「掛け合わせる図形」の、1 ページの数の上限。図形ごとに全部の文字と比べるので、
# 全部をこの塗り方で描いたページでは諦める (重なり順は元の PDF のままになる)。
_MAX_MULTIPLY = 200


def _is_visible_text(el: Element) -> bool:
    return isinstance(el, TextElement) and not el.invisible


def _covers_line(el: Element, letter: TextElement) -> bool:
    """図形が文字の行に掛かっているか。行の真ん中を通るかで見る。

    箱が触れるだけの文字は数えない。詰まった表では隣の行の箱と重なるので、数えると帯が隣の行の
    文字の下まで下がり、自分の行の地の色に隠れる。
    """
    box = el.bbox
    if isinstance(el, (LineElement, PathElement)) and not getattr(el, "fill", None):
        half = (el.width if isinstance(el, LineElement) else el.stroke_width) / 2
        box = Rect(box.x - half, box.y - half, box.w + 2 * half, box.h + 2 * half)
    if not letter.bbox.intersects(box):
        return False
    cx, cy = letter.bbox.x + letter.bbox.w / 2, letter.bbox.y + letter.bbox.h / 2
    if letter.rotation in (90, 270):
        return box.x <= cx <= box.x1
    return box.y <= cy <= box.y1


def _z_under_text(el: Element, letters: List[TextElement]) -> int:
    """掛け合わせて塗る図形の重なり順。覆う文字のうち、一番下のもののすぐ下にする。

    SVG と PDF へは普通の塗りで書くので、元の順のままだと文字を覆い隠す。`- 1` は、文字の順
    (`_PageElements.z`) がその段の先頭のとき、同じ値になって上に残るのを防ぐ。
    """
    under = [t.z for t in letters if _covers_line(el, t)]
    if not under:
        return el.z
    lowest = min(under)
    return min(el.z, lowest - lowest % _Z_TIER - 1)


# 1 ページ内の要素数を超える十分大きな tier 幅 (z = seqno * tier + 連番)
_Z_TIER = 1_000_000


def _overlap_area(a: Rect, b: Rect) -> float:
    w = min(a.x1, b.x1) - max(a.x, b.x)
    h = min(a.y1, b.y1) - max(a.y, b.y)
    return w * h if (w > 0 and h > 0) else 0.0


def _best_seqno(
    bbox: Rect,
    entries: "Iterator[Tuple[int, int, Rect]]",
    default: Optional[int],
    limit: int,
) -> Optional[int]:
    """`(元の並び順, seqno, Rect)` の列から IoU 最大の seqno を選ぶ (走査上限 `limit`)。

    重なり「面積」最大で照合すると、軸ラベル全体を 1 度の text-show で描いた
    巨大 span が、その内側の小さな凡例ラベル span を吸い込み、誤って早い描画順
    (seqno) を与えてしまう (→ 後から塗られる凡例ボックス背景に隠れて消える)。
    IoU (重なり / 和集合) なら巨大候補は和集合が大きく自然に弾かれ、最もフィット
    する狭い span が選ばれる。fill-shade のような無限大 bbox の候補も IoU≈0 で
    排除されるため、画像照合側の「無限 bbox 吸い込み」対策も兼ねる。

    同点は**元の並び順が先**を採る。索引は候補を見る順を変えるので、同じ PDF から
    いつも同じ SVG が出るよう、順序を明示的に持ち込む (`test_svg_exporter` の決定性はこの性質に依存する)。
    """
    best = default
    best_iou = 0.0
    best_idx = -1
    qa = bbox.w * bbox.h
    scanned = 0
    for idx, seqno, r in entries:
        if scanned >= limit:
            break  # 走査上限に当たったらそこまでで決める (回し続けない)
        scanned += 1
        ov = _overlap_area(bbox, r)
        if ov <= 0:
            continue
        iou = ov / (qa + r.w * r.h - ov)
        if iou > best_iou or (iou == best_iou and 0 <= idx < best_idx):
            best_iou = iou
            best = seqno
            best_idx = idx
    return best


def _band_range(y0: float, y1: float) -> "Tuple[int, int] | None":
    """y 範囲が跨ぐ行バンドの添字範囲。非有限・`_SEQNO_MAX_BANDS` 超は `None`。"""
    lo, hi = (y0, y1) if y0 <= y1 else (y1, y0)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return None
    b0 = int(math.floor(lo / _SEQNO_BAND_PT))
    b1 = int(math.floor(hi / _SEQNO_BAND_PT))
    if b1 - b0 + 1 > _SEQNO_MAX_BANDS:
        return None
    return b0, b1


class _SeqnoIndex:
    """seqno 候補の行バンド索引。`match` は y が重なる候補だけを見る。

    重なり面積が正なら y も必ず重なるため、バンドで絞っても選ばれる候補は変わらない
    (同点解決は `_best_seqno` が元の並び順で行う)。ページ高さ級に高い候補
    (`fill-shade` の無限大 bbox 等) はどのバンドにも属さないので `tall` に集め、常に見る。

    それでも潰れる形が 3 つあるので上限を置く: ①候補そのものが桁違いに多い
    ②`tall` を大量に並べる → どちらも索引が意味を失うので `degraded` を立てて
    **照合を諦める** (z は抽出順へフォールバック) ③同一バンドへ候補を敷き詰める →
    `_SEQNO_MAX_SCAN` で 1 クエリの走査量を切る。いずれも「上限に当たったら諦める」
    であって、無限に回らないことが要点である。
    """

    def __init__(self, candidates: List[Tuple[int, Rect]]) -> None:
        self.bands: Dict[int, List[Tuple[int, int, Rect]]] = {}
        self.tall: List[Tuple[int, int, Rect]] = []
        if len(candidates) > _SEQNO_MAX_CANDIDATES:
            # 索引を組むこと自体が候補数に比例する。桁違いなら組まずに諦める。
            self.entries: List[Tuple[int, int, Rect]] = []
            self.degraded = True
            return
        self.entries = [(i, seqno, r) for i, (seqno, r) in enumerate(candidates)]
        for entry in self.entries:
            _idx, _seqno, r = entry
            rng = _band_range(r.y, r.y1)
            if rng is None:
                self.tall.append(entry)
                continue
            for band in range(rng[0], rng[1] + 1):
                self.bands.setdefault(band, []).append(entry)
        self.degraded = len(self.tall) > _SEQNO_MAX_TALL

    def match(self, bbox: Rect, default: Optional[int]) -> Optional[int]:
        if self.degraded:
            return default
        return _best_seqno(bbox, self._nearby(bbox), default, _SEQNO_MAX_SCAN)

    def _nearby(self, bbox: Rect) -> "Iterator[Tuple[int, int, Rect]]":
        """y が重なりうる候補を返す。バンドを先に、`tall` を後に回す
        (走査上限に当たるときは、当たりやすい近傍のほうを見ておきたい)。"""
        rng = _band_range(bbox.y, bbox.y1)
        if rng is None:
            # 非有限・極端に高いクエリはバンドで絞れない。全件を返し、上限で切る。
            yield from self.entries
            return
        for band in range(rng[0], rng[1] + 1):
            found = self.bands.get(band)
            if found:
                yield from found
        yield from self.tall


def _render_background(
    page: "pymupdf.Page", budget: "RasterBudget | None" = None
) -> "RasterBackground | None":
    """スキャンページ全面を PNG にラスタ化して背景要素にする (倍率 `_SCAN_RENDER_SCALE`)。

    ページ寸法は攻撃者が書ける値なので、**確保の直前**に目標ピクセル数を見て倍率を
    下げる。`_MIN_RENDER_SCALE` まで下げても上限を超えるページ、および文書全体の予算を
    使い切った以降のページは背景を作らず ``None`` を返す (通知経路は `_extract_page` の注記)。
    """
    r = page.rect
    scale = _SCAN_RENDER_SCALE
    while (
        scale > _MIN_RENDER_SCALE
        and r.width * scale * r.height * scale > MAX_RASTER_PIXELS
    ):
        scale /= 2
    pixels = int(r.width * scale * r.height * scale)
    if pixels > MAX_RASTER_PIXELS:
        return None
    if budget is not None and not budget.take(pixels):
        return None
    mat = pymupdf.Matrix(scale, scale)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    png = pix.tobytes("png")
    return RasterBackground(png_bytes=png, rect=Rect(0, 0, r.width, r.height))


# `char_flags` のうち、文字の形で切り抜いて描いたことを示す印。
_CHAR_CLIPPED = 1 << 6


def _text_alpha(span: dict) -> int:
    """文字の不透明度 (0〜255)。描かない文字 (描画モード 3) は 0 で返る。

    模様やグラデーションで塗った文字は、文字の形で切り抜いて描かれ、見えているのに 0 で返る。
    透明とみなすと本物の文字が消えるので、不透明として扱う。
    """
    if span.get("char_flags", 0) & _CHAR_CLIPPED:
        return 255
    return span.get("alpha", 255)


def _text_element(
    span: dict,
    z: int,
    invisible: bool = False,
    rot: "pymupdf.Matrix | None" = None,
    rotation: int = 0,
) -> Optional[TextElement]:
    """get_text("dict") の span 1 個を TextElement へ変換する。空白のみは None。
    フォントは同梱 2 書体へマッピングし、ウェイトは名前優先 + bold フラグで補正。

    ``invisible`` は文字を描かない描画モード (3 / 7) で出力された span か。``rot`` は
    ページの回転行列 (回転の無いページは None)、``rotation`` は行ごとに決めた文字の向き
    (`_text_rotation`)。
    """
    raw, bbox, origin = _span_text_box(span)
    text = sanitize_text(raw)
    if text == "" or text.isspace():
        return None
    flags = span.get("flags", 0)
    raw_font = _clean_font(span.get("font", "sans-serif"))
    mapped = fonts.map_font(raw_font, text)
    # 戻した文字は、記号のフォントなら書体だけ差し替える (`_symbol_family`)。
    family = span.get(_FAMILY_KEY) or mapped.family
    # ウェイトはフォント名由来 (Light/Regular/Medium/Bold) を尊重し、名前に重み指定が
    # 無く PyMuPDF の bold フラグだけ立つ場合に限り太字へ持ち上げる。
    weight = mapped.weight
    if (flags & _FLAG_BOLD) and weight < fonts.BOLD_MIN_WEIGHT:
        weight = 700
    bbox = _map_xyxy(bbox, rot)
    if rot is not None:
        origin = tuple(_to_display(pymupdf.Point(origin), rot))
    alpha = _text_alpha(span)
    return TextElement(
        bbox=Rect.from_xyxy(*bbox),
        z=z,
        text=text,
        font_family=family,
        font_size=float(span.get("size", 12.0)),
        weight=weight,
        italic=bool(flags & _FLAG_ITALIC) or mapped.italic,
        color=with_opacity(int_to_hex(span.get("color", 0)), alpha / 255),
        origin_x=origin[0],
        origin_y=origin[1],
        # 透明度で隠した OCR の文字も、描かない文字と同じに扱う (置き換えたときに見えるように)
        invisible=invisible or alpha == 0,
        rotation=rotation,
    )


# span を別の要素へ分ける、続けて並ぶ空白の文字数の下限。単語の間の空白 1 つでは分けない。
_SPLIT_SPACE_RUN = 2


# 戻した文字を描く書体を、span の写しに持たせる鍵 (rawdict には無い名前)。
_FAMILY_KEY = "_restored_family"


def _repair_span(span: dict, repair: Optional["_Repair"]) -> Tuple[dict, bool]:
    """ToUnicode の無いフォントの span の文字を、`repair` の GID の表で Unicode へ戻した写しにする。

    返すのは (差し替えた span の写し, 戻せない文字があったか)。`repair` が `None` (戻す元が無い)
    なら span はそのままで真を返す。表に無い GID の文字は元のままにして真を返す。MuPDF が字間に
    差し込む合成の空白 (`synthetic`) は GID ではないので触らず、戻せない文字にも数えない。
    1 文字でも戻し、`repair.family` があれば、写しの `_FAMILY_KEY` にその書体を入れる
    (`_split_span` で分けた写しにも残る)。表は共有のキャッシュなので書き換えない。
    """
    chars = span.get("chars")
    if repair is None:
        return span, True
    if not chars:
        return span, False
    unreadable = False
    restored = False
    fixed = []
    for c in chars:
        if c.get("synthetic"):
            fixed.append(c)
            continue
        code = repair.table.get(ord(c["c"]))
        if code is None:
            unreadable = True
            fixed.append(c)
            continue
        restored = True
        fixed.append({**c, "c": chr(code)})
    result = {**span, "chars": fixed}
    if "text" in span:
        result["text"] = "".join(c["c"] for c in fixed)
    if restored and repair.family:
        result[_FAMILY_KEY] = repair.family
    return result, unreadable


def _split_span(span: dict) -> List[dict]:
    """rawdict の span を、空白が `_SPLIT_SPACE_RUN` 個以上続く所で span の写しに分ける。

    財務諸表などでは、1 つの span の中で列の間を空白で埋めて揃えた行がある:

        span:   [5,624,978 _ _ _ _ - _ _ _ _ - _ _ _ _ 5,624,978]
        parts:  [5,624,978]      [-]      [-]      [5,624,978]

    SVG は連続した空白を 1 つに詰めて描くため、1 要素のままだと詰まった文字列が span の幅へ
    `textLength` で横に引き伸ばされ、列の位置も失われる。写しの bbox と基準位置はその部分の
    文字から取り直す (前後の空白は `_span_text_box` が外す)。分ける所の無い span は
    そのまま返す。
    """
    chars = span.get("chars")
    if not chars:
        return [span]
    groups: List[list] = []
    current: list = []
    blanks: list = []
    for c in chars:
        if c["c"].isspace():
            blanks.append(c)
            continue
        if len(blanks) >= _SPLIT_SPACE_RUN and current:
            groups.append(current)
            current = []
        current.extend(blanks)
        blanks = []
        current.append(c)
    if len(groups) == 0:
        return [span]
    groups.append(current)
    return [_sub_span(span, g) for g in groups]


def _sub_span(span: dict, chars: list) -> dict:
    """`chars` だけを持つ span の写し。bbox は文字の箱の和集合、基準位置は先頭の文字。"""
    box = (
        min(c["bbox"][0] for c in chars),
        min(c["bbox"][1] for c in chars),
        max(c["bbox"][2] for c in chars),
        max(c["bbox"][3] for c in chars),
    )
    return {**span, "chars": chars, "bbox": box, "origin": tuple(chars[0]["origin"])}


def _span_text_box(span: dict) -> Tuple[str, tuple, tuple]:
    """rawdict の span から (前後の空白を外した文字列, その bbox, その基準位置) を返す。

    財務諸表などでは金額を空白で右寄せにした span がある:

        span bbox:   [ _ _ _ _ _ _ 3 6 0 , 1 6 5 _ ]
        kept chars:                [3 6 0 , 1 6 5]  <- bbox / origin

    span の bbox は空白の分まで広いが、SVG は描画時に前後の空白を落とす。広い bbox の幅で
    `textLength` を掛けると、残った数字が横に数倍へ引き伸ばされる。そこで残す文字の箱の
    和集合と、先頭に残る文字の基準位置へ縮める。前後に空白が無い span は span の値を
    そのまま返す。
    """
    bbox = tuple(span["bbox"])
    origin = tuple(span.get("origin", (bbox[0], bbox[3])))
    chars = span.get("chars")
    if chars is None:
        return span.get("text", ""), bbox, origin
    text = "".join(c["c"] for c in chars)
    if text == text.strip():
        return text, bbox, origin
    kept = [i for i, c in enumerate(chars) if not c["c"].isspace()]
    if not kept:
        return text, bbox, origin
    body = chars[kept[0] : kept[-1] + 1]
    box = (
        min(c["bbox"][0] for c in body),
        min(c["bbox"][1] for c in body),
        max(c["bbox"][2] for c in body),
        max(c["bbox"][3] for c in body),
    )
    return "".join(c["c"] for c in body), box, tuple(body[0]["origin"])


def _clean_font(font: str) -> str:
    """埋め込みフォント名 ("ABCDEF+NotoSansJP") からサブセット接頭辞を除去。"""
    if "+" in font and len(font.split("+", 1)[0]) == 6:
        font = font.split("+", 1)[1]
    return font


# ── ToUnicode の無いフォントの文字の戻し方 ──
# ToUnicode を持たない Type0 / Identity の TrueType フォントでは、MuPDF は文字を引けず、
# texttrace の ucs が U+FFFD になり、rawdict の文字 `c` は `chr(GID)` になる。CID と GID が
# 同じ (CIDToGIDMap が無いか /Identity) なら、GID → Unicode の表で本当の文字へ戻せる。
_UNREADABLE_UCS = 0xFFFD  # MuPDF が文字を引けなかったときの ucs
_IDENTITY_ENCODINGS = frozenset({"Identity-H", "Identity-V"})
_TRUETYPE_CID = "/CIDFontType2"
_IDENTITY_ORDERING = "Identity"
_IDENTITY_CID_MAP = "/Identity"
_WIDTH_TOL = 1.0  # PDF の幅とシステムのフォントの送り幅の許容差 (1000 単位)
# `/W` に載る幅の種類がこれ未満だと、同名の別フォントでも幅が偶然そろいうる。そのときは
# 字形の輪郭まで一致することを確かめる (`sys_fonts.outlines_match`)。
_MIN_DISTINCT_WIDTHS = 8
# 記号フォントの文字コード (cmap (3,0) の値 - 0xF000) を Unicode へ直す表。システムのフォントの
# PostScript 名で選ぶ。ここに無い記号フォントの文字は戻せない。
_SYMBOL_CHARTS: Dict[str, Dict[int, int]] = {
    "SymbolMT": symbol_maps.SYMBOL,
    "Wingdings-Regular": symbol_maps.WINGDINGS,
}
_MAX_W_ENTRIES = 65_536  # `/W` が指す CID の件数の合計の上限
_MAX_CID = 0xFFFF
_DEFAULT_DW = 1000.0  # `/DW` が無いときの既定の幅 (PDF の仕様)
_W_TOKEN = re.compile(r"\s*(\[|\]|-?\d+(?:\.\d+)?)")
_REF = re.compile(r"(\d+)\s+\d+\s+R")
_NAME_ESCAPE = re.compile(r"#([0-9A-Fa-f]{2})")
# MuPDF のフォント名は接頭辞 `ABCDEF+` 込みで 31 文字に切られ、接頭辞を外して返る。
# この長さ以上の名前は切られている可能性があるので、前方一致でも結び付ける。
_TRUNCATED_LEN = sys_fonts.MAX_NAME_LEN - len("ABCDEF+")

# 記号のフォントの文字を戻したときに描く書体。名前の照合 (`model/fonts.py`) では替えず、
# 戻した文字にだけ使う (ToUnicode を持つ普通の PDF の出力は変えない)。
_SYMBOL_FAMILY = "Segoe UI Symbol"
_MATH_FONT_KEY = (
    "cambriamath"  # 名前の正規形がこれで始まるフォント (`CambriaMath,Bold` も)
)


class _Repair(NamedTuple):
    """1 つのフォントの文字の戻し方。"""

    table: Dict[
        int, int
    ]  # GID → Unicode (フォントの表のキャッシュと共有。読むだけにする)
    family: Optional[str]  # 戻した文字を描く書体。`None` は名前で選んだ書体のまま


# 1 つのフォント (xref) の判定。(対象か, 戻し方)。対象外は戻さず印も立てない。
_Verdict = Tuple[bool, Optional[_Repair]]
_UNTOUCHED: _Verdict = (False, None)
_UNRESTORABLE: _Verdict = (True, None)


def _page_repairs(
    page: "pymupdf.Page", traces: List[dict]
) -> Dict[str, Optional[_Repair]]:
    """ページで文字が壊れているフォントごとの戻し方。戻せないフォントは `None`。

    鍵は texttrace のフォント名そのまま (rawdict の span の `font` と同じ文字列)。壊れていない
    フォントは入れない。名前から xref へ結び付けられないとき、同じ名前の xref どうしで判定が
    食い違うときは、どれを戻すか決められないので `None` にする。MuPDF はフォント名から
    サブセット接頭辞を外して返すので、接頭辞だけが違う 2 つのフォントは名前では分けられない。
    判定の途中で例外が出たら、壊れたフォントをすべて `None` (戻さず印を立てる) にする。
    壊れたフォント名を集める `_broken_gids` の例外は呼び出し元へそのまま返す。
    """
    broken = _broken_gids(traces)
    if not broken:
        return {}
    try:
        return _repairs_for(page, broken)
    except Exception:  # noqa: BLE001 - 判定の失敗でページを白紙にしない
        _log.warning(
            "ページ %d: 読み取れない文字の戻し方を決められなかった",
            page.number + 1,
            exc_info=True,
        )
        return dict.fromkeys(broken)


def _repairs_for(
    page: "pymupdf.Page", broken: Dict[str, Set[int]]
) -> Dict[str, Optional[_Repair]]:
    doc = page.parent
    page_fonts = _page_font_names(doc, page)
    verdicts: Dict[int, _Verdict] = {}
    repairs: Dict[str, Optional[_Repair]] = {}
    for name, gids in broken.items():
        xrefs = _bind_font(name, page_fonts)
        if not xrefs:
            repairs[name] = None
            continue
        found = []
        for xref in xrefs:
            if xref not in verdicts:
                verdicts[xref] = _font_verdict(doc, xref, page_fonts[xref], gids)
            found.append(verdicts[xref])
        if any(v != found[0] for v in found[1:]):
            repairs[name] = None
        elif found[0][0]:
            repairs[name] = found[0][1]
    return repairs


def _broken_gids(traces: List[dict]) -> Dict[str, Set[int]]:
    """文字を引けなかったフォント名 → そのフォント名で使われた GID の集合。"""
    used: Dict[str, Set[int]] = {}
    broken: Set[str] = set()
    for trace in traces:
        name = trace.get("font") or ""
        gids = used.setdefault(name, set())
        for ch in trace.get("chars", ()):
            ucs, gid = ch[0], ch[1]
            if 0 <= gid <= _MAX_CID:
                gids.add(gid)
            if ucs == _UNREADABLE_UCS and gid != _UNREADABLE_UCS:
                broken.add(name)
    return {name: used[name] for name in broken}


def _pdf_name(value: str) -> str:
    """`/ABC#20Def` の形の名前を `ABC Def` に戻す。"""
    return _NAME_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), value.lstrip("/"))


def _descendant(doc: "pymupdf.Document", xref: int) -> Optional[int]:
    kind, value = doc.xref_get_key(xref, "DescendantFonts")
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]), compressed=True)
    m = _REF.search(value) if kind in ("array", "xref") else None
    return int(m.group(1)) if m else None


def _page_font_names(doc: "pymupdf.Document", page: "pymupdf.Page") -> Dict[int, tuple]:
    """xref → (get_fonts の 1 行, 照合に使う名前の一覧)。子孫フォントの BaseFont も名前に入れる
    (MuPDF はどちらかの名前を texttrace に出す)。"""
    found: Dict[int, tuple] = {}
    for entry in page.get_fonts(full=True):
        xref = entry[0]
        if xref in found:
            continue
        names = [entry[3]]
        try:
            desc = _descendant(doc, xref)
            if desc is not None:
                kind, value = doc.xref_get_key(desc, "BaseFont")
                if kind == "name":
                    names.append(_pdf_name(value))
        except (RuntimeError, ValueError):
            pass  # 子孫を読めなくても Type0 の名前で結び付けられる
        found[xref] = (entry, names)
    return found


def _bind_font(name: str, page_fonts: Dict[int, tuple]) -> List[int]:
    """texttrace のフォント名に当たる xref。完全な鍵で無ければ、切られた名前に限り前方一致で引く。"""
    keys = sys_fonts.font_keys(name)
    if not keys:
        return []
    exact = [
        xref
        for xref, (_, names) in page_fonts.items()
        if any(keys & sys_fonts.font_keys(n) for n in names)
    ]
    if exact or len(name) < _TRUNCATED_LEN:
        return exact
    head = max(keys, key=len)
    return [
        xref
        for xref, (_, names) in page_fonts.items()
        if any(k.startswith(head) for n in names for k in sys_fonts.font_keys(n))
    ]


def _font_verdict(
    doc: "pymupdf.Document", xref: int, font: tuple, gids: Set[int]
) -> _Verdict:
    try:
        return _judge_font(doc, xref, font, gids)
    except (RuntimeError, ValueError):
        return _UNRESTORABLE  # 辞書を読めないフォントは戻さず印を立てる


def _judge_font(
    doc: "pymupdf.Document", xref: int, font: tuple, gids: Set[int]
) -> _Verdict:
    """1 つのフォントが戻す対象か、戻すならどの表で戻すかを決める。"""
    entry, names = font
    if entry[2] != "Type0" or entry[5] not in _IDENTITY_ENCODINGS:
        return _UNTOUCHED
    if doc.xref_get_key(xref, "ToUnicode")[0] != "null":
        return _UNTOUCHED
    desc = _descendant(doc, xref)
    if desc is None:
        return _UNRESTORABLE
    # CFF の子孫は CID → GID が charset 経由になり、Identity 以外の Ordering は MuPDF が
    # 自分で文字を引く。どちらも GID からは戻さない。
    if doc.xref_get_key(desc, "Subtype")[1] != _TRUETYPE_CID:
        return _UNTOUCHED
    if doc.xref_get_key(desc, "CIDSystemInfo/Ordering")[1] != _IDENTITY_ORDERING:
        return _UNTOUCHED
    kind, value = doc.xref_get_key(desc, "CIDToGIDMap")
    if kind != "null" and value != _IDENTITY_CID_MAP:
        return _UNRESTORABLE  # CID と GID が食い違いうる
    widths = _pdf_widths(doc, xref)
    if widths is None:
        return _UNRESTORABLE

    font_bytes = doc.extract_font(xref)[3]
    embedded = sys_fonts.table_from_bytes(font_bytes)
    if embedded is not None and embedded.to_unicode:
        # 同じフォントなので幅を比べなくてよい
        return _restorable(embedded.to_unicode, _symbol_family(names, ""))
    for name in names:
        table = sys_fonts.find_system(name)
        if table is None:
            continue
        if not _widths_agree(widths, table, gids):
            return _UNRESTORABLE
        listed = {cid for cid in widths if cid is not None}
        if not _many_widths(widths) and not sys_fonts.outlines_match(
            font_bytes, name, listed | gids
        ):
            return _UNRESTORABLE
        return _restorable(_unicode_map(table), _symbol_family(names, table.ps_name))
    return _UNRESTORABLE


def _restorable(table: Optional[Dict[int, int]], family: Optional[str]) -> _Verdict:
    return (True, _Repair(table, family) if table else None)


def _symbol_family(names: List[str], ps_name: str) -> Optional[str]:
    """戻した文字を描く書体。記号の対応表で戻したシステムのフォント (`ps_name` で選ぶ) と、
    名前が CambriaMath のフォントは `_SYMBOL_FAMILY`、ほかは `None` (名前で選んだ書体のまま)。"""
    if ps_name in _SYMBOL_CHARTS:
        return _SYMBOL_FAMILY
    if any(sys_fonts.normalize_name(n).startswith(_MATH_FONT_KEY) for n in names):
        return _SYMBOL_FAMILY
    return None


def _many_widths(widths: Dict[Optional[int], float]) -> bool:
    """`/W` の幅の種類が、幅だけで同じフォントとみなせるほど多いか。"""
    return (
        len({w for cid, w in widths.items() if cid is not None}) >= _MIN_DISTINCT_WIDTHS
    )


def _unicode_map(table: "sys_fonts.GlyphTable") -> Optional[Dict[int, int]]:
    """システムのフォントの表から GID → Unicode の表を作る。記号フォントは文字コードを
    PostScript 名で選んだ対応表で直して足す (Unicode の cmap に載る GID はそちらを優先)。"""
    chart = _SYMBOL_CHARTS.get(table.ps_name)
    if chart is None or not table.symbol_codes:
        return table.to_unicode or None
    merged = {
        gid: chart[code] for gid, code in table.symbol_codes.items() if code in chart
    }
    merged.update(table.to_unicode)
    return merged or None


def _widths_agree(
    widths: Dict[Optional[int], float], table: "sys_fonts.GlyphTable", gids: Set[int]
) -> bool:
    """`/W` の全項目と使った GID のすべてで、PDF の幅とシステムのフォントの送り幅が許容差に
    収まるか。"""
    listed = {cid: w for cid, w in widths.items() if cid is not None}
    default = widths.get(None, _DEFAULT_DW)
    for cid in set(listed) | gids:
        advance = table.widths.get(cid)
        if advance is None or abs(listed.get(cid, default) - advance) > _WIDTH_TOL:
            return False
    return True


def _pdf_widths(
    doc: "pymupdf.Document", xref: int
) -> Optional[Dict[Optional[int], float]]:
    """Type0 フォントの子孫の `/W` → {CID: 幅}。`/DW` は鍵 `None` に入れる。

    `/W` は信頼できない入力なので、形が崩れているか件数が上限を超えるときは `None` を返す。
    """
    desc = _descendant(doc, xref)
    if desc is None:
        return None
    kind, value = doc.xref_get_key(desc, "DW")
    widths: Dict[Optional[int], float] = {
        None: float(value) if kind in ("int", "float") else _DEFAULT_DW
    }
    kind, value = doc.xref_get_key(desc, "W")
    if kind == "null":
        return widths
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "array":
        return None
    listed = _parse_w(value)
    if listed is None:
        return None
    widths.update(listed)
    return widths


def _w_tokens(text: str) -> Optional[List[str]]:
    tokens = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        m = _W_TOKEN.match(text, pos)
        if m is None:
            return None
        tokens.append(m.group(1))
        pos = m.end()
    return tokens


def _cid_token(token: str) -> Optional[int]:
    if token in ("[", "]") or "." in token or token.startswith("-"):
        return None
    return int(token)


def _parse_w(text: str) -> Optional[Dict[int, float]]:
    """`/W` の配列を読む。形は `c [w1 w2 ...]` (c から順に) と `c_first c_last w` の並び。

        [ 3 [500 600]  10 20 1000 ]  ->  {3: 500, 4: 600, 10..20: 1000}

    入れ子の配列・参照・末尾の欠けは `None`。CID 0 から 0xFFFF の外は読み飛ばす。
    """
    tokens = _w_tokens(text)
    if not tokens or tokens[0] != "[" or tokens[-1] != "]":
        return None
    tokens = tokens[1:-1]
    widths: Dict[int, float] = {}
    budget = _MAX_W_ENTRIES
    i = 0
    while i < len(tokens):
        first = _cid_token(tokens[i])
        if first is None or i + 1 >= len(tokens):
            return None
        if tokens[i + 1] == "[":
            try:
                end = tokens.index("]", i + 2)
            except ValueError:
                return None
            run = tokens[i + 2 : end]
            # 空の配列も 1 件と数える (数えないと `0 []` の繰り返しが上限をすり抜ける)。
            budget -= max(len(run), 1)
            if "[" in run or budget < 0:
                return None
            for offset, width in enumerate(run):
                if first + offset <= _MAX_CID:
                    widths[first + offset] = float(width)
            i = end + 1
            continue
        if i + 2 >= len(tokens) or tokens[i + 2] in ("[", "]"):
            return None
        last = _cid_token(tokens[i + 1])
        if last is None or last < first:
            return None
        budget -= last - first + 1
        if budget < 0:
            return None
        for cid in range(first, min(last, _MAX_CID) + 1):
            widths[cid] = float(tokens[i + 2])
        i += 3
    return widths


# 描いた順番を取る `get_bboxlog` の種類。マスク (`/ImageMask`) は別の種類で返る。
_IMAGE_LOG_KINDS = ("fill-image", "fill-shade")
_MASK_LOG_KIND = "fill-imgmask"
# マスクの色が分からないときの色。PDF の塗りの色の既定値 (黒・不透明)。
_MASK_DEFAULT_PAINT = (0, 0, 0, 255)


def _is_stencil(block: dict) -> bool:
    """rawdict の塊が、1 ビットのマスク (`/ImageMask`) の画像か。マスクは色空間を持たない
    (`colorspace` が 0)。1 ビットの白黒の画像は色空間 1 (DeviceGray) なので当たらない。"""
    return (
        block.get("type") == 1
        and block.get("colorspace") == 0
        and block.get("bpc") == 1
    )


class _ImageOrder:
    """画像の塊の描いた順番 (seqno) と、マスクを塗る色。

    普通の画像は `get_bboxlog` の画像の位置と重なりの割合で結ぶ。マスクは同じ場所に色違いで重なる
    ことがあり、重なりの割合では区別できない (どちらも 1 枚目に結ばれる)。そこで rawdict のマスク
    の塊・`get_bboxlog` のマスク・`_MaskColors` の色の 3 つの数がそろうページでは、k 番目どうしを
    結ぶ (どれも描いた順に並ぶ)。そろわないページは重なりの割合で結び、色は既定の黒にする。
    """

    def __init__(self, page: "pymupdf.Page", stencils: int) -> None:
        log = [
            (i, kind, Rect.from_xyxy(*r))
            for i, (kind, r) in enumerate(page.get_bboxlog())
        ]
        self._images = _SeqnoIndex([(i, r) for i, k, r in log if k in _IMAGE_LOG_KINDS])
        masks = [(i, r) for i, k, r in log if k == _MASK_LOG_KIND]
        self._masks = _SeqnoIndex(masks)
        self._mask_seqnos = [i for i, _r in masks]
        self._paints = _mask_colors(page) if stencils else []
        self._in_order = stencils == len(masks) == len(self._paints)
        self._next_mask = 0

    def image(self, bbox: Rect) -> int:
        return self._images.match(bbox, -1)  # 照合できない画像は、下敷きとみなす

    def mask(self, bbox: Rect) -> Tuple[int, Tuple[int, int, int, int]]:
        """次のマスクの塊の (seqno, 塗る色 RGBA)。塊は rawdict の順に 1 回ずつ呼ぶ。"""
        k = self._next_mask
        self._next_mask += 1
        if not self._in_order:
            return self._masks.match(bbox, -1), _MASK_DEFAULT_PAINT
        return self._mask_seqnos[k], self._paints[k] or _MASK_DEFAULT_PAINT


_RGB = pymupdf.mupdf.FzColorspace(pymupdf.mupdf.FzColorspace.Fixed_RGB)
_COLOR_PARAMS = pymupdf.mupdf.FzColorParams()


class _MaskColors(pymupdf.mupdf.FzDevice2):
    """マスクの画像を塗る色を、描いた順に集める MuPDF の device。

    塗りの色は描画命令の流れ (グラフィックス状態の入れ子・Form XObject・色空間) で決まり、PyMuPDF の
    どの取り出しにも載らない。MuPDF にページを描かせ、マスクを塗る命令だけを受け取る (ほかの命令は
    何もしない既定のまま)。色は RGBA (0〜255) にする。読めなかった色は `None` にして数をそろえる。
    """

    def __init__(self) -> None:
        super().__init__()
        self.use_virtual_fill_image_mask()
        self.paints: List[Optional[Tuple[int, int, int, int]]] = []

    def fill_image_mask(self, _ctx, _image, _ctm, colorspace, color, alpha, _params):
        # ここで例外を出すと MuPDF の描画ごと止まるので、自分で受け止める
        try:
            rgb = pymupdf.mupdf.ll_fz_convert_color(
                colorspace, color, _RGB.m_internal, None, _COLOR_PARAMS.internal()
            )[:3]
            self.paints.append(tuple(round(_BYTE_MAX * v) for v in (*rgb, alpha)))
        except Exception:  # noqa: BLE001 - 色が読めなくても、マスクは既定の黒で描く
            self.paints.append(None)


def _mask_colors(page: "pymupdf.Page") -> List[Optional[Tuple[int, int, int, int]]]:
    """ページのマスクを塗る色を、描いた順に返す。描けなければ空 (呼び手は既定の黒にする)。"""
    device = _MaskColors()
    try:
        pymupdf.mupdf.fz_run_page(
            page.this, device, pymupdf.mupdf.FzMatrix(), pymupdf.mupdf.FzCookie()
        )
        pymupdf.mupdf.fz_close_device(device)
    except Exception:  # noqa: BLE001 - 色が取れなくてもページは出す
        _log.warning(
            "ページ %d: マスクの色を読めなかった", page.number + 1, exc_info=True
        )
        return []
    return device.paints


class _ImageReader:
    """画像の塊を要素にする。表示できない画像があれば `Page.unshown_images` を立てる。"""

    def __init__(
        self, page: Page, clips: dict, rot: "pymupdf.Matrix | None" = None
    ) -> None:
        self._page = page
        self._clips = clips  # `_clip_index` の索引
        self._rot = rot
        self._pixels_left = _MAX_CONVERTED_PIXELS

    def element(
        self, block: dict, z: int, paint: Optional[Tuple[int, int, int, int]] = None
    ) -> Optional[ImageElement]:
        """画像の塊 1 個の要素。バイト列を持たない塊は `None`。`paint` はマスクを塗る色。"""
        if not block.get("image"):
            return None
        # rawdict の bbox は、画像を置いた箱を紙と切り抜きで切った残り (見える所)。
        # 紙の外や空の切り抜きの中の画像は、幅か高さが 0 以下になる。描画順と
        # マスクの色の対応は呼び手で済んでいるので、ここで飛ばしてもずれない。
        x0, y0, x1, y1 = block["bbox"]
        if x1 <= x0 or y1 <= y0:
            return None
        data, ext = self._shown(block, paint)
        box = Rect.from_xyxy(*block["bbox"])
        clip_d, clip_even_odd = _clip_path_for(self._clips, box, self._rot)
        placed = _placed_box(block)
        shown = _map_xyxy(block["bbox"], self._rot)
        if not clip_d and placed != tuple(block["bbox"]):
            # 画像は元の大きさで置き、見える所の矩形で切る (見える所へ押し縮めない)
            clip_d = rect_d(*shown)
        return ImageElement(
            bbox=Rect.from_xyxy(*shown),
            z=z,
            rect=Rect.from_xyxy(*_map_xyxy(placed, self._rot)),
            img_bytes=data,
            ext=ext,
            clip_d=clip_d,
            clip_even_odd=clip_even_odd,
            orient=_image_orient(block.get("transform"), self._rot),
        )

    def _shown(
        self, block: dict, paint: Optional[Tuple[int, int, int, int]]
    ) -> Tuple[bytes, str]:
        """表示できる形にした画像。できなければ元のまま返す。"""
        data, ext, mask = block["image"], block.get("ext", "png"), block.get("mask")
        if paint is None and not image_bytes.needs_conversion(ext, mask):
            return data, ext
        w, h = image_bytes.converted_size((block["width"], block["height"]), mask)
        pixels = w * h
        shown = None
        if pixels <= min(self._pixels_left, MAX_RASTER_PIXELS):
            self._pixels_left -= pixels
            if paint is None:
                shown = image_bytes.displayable(data, ext, mask)
            else:
                png = image_bytes.painted_mask(data, paint)
                shown = None if png is None else (png, "png")
        if shown is None:
            self._page.unshown_images = True
            return data, ext
        return shown


# `_image_orient` で成分を 0 と見なす相対の大きさ (軸の長さに対する比)。
_ORIENT_EPS = 1e-3


def _orient_axis(x: float, y: float) -> Optional[Tuple[int, int]]:
    """軸ベクトル (x, y) を符号へ正規化する。縦横どちらか一方だけに伸びていなければ None。"""
    length = math.hypot(x, y)
    if not math.isfinite(length) or length == 0:
        return None
    sx = 0 if abs(x) < length * _ORIENT_EPS else (1 if x > 0 else -1)
    sy = 0 if abs(y) < length * _ORIENT_EPS else (1 if y > 0 else -1)
    if (sx == 0) == (sy == 0):
        return None
    return sx, sy


def _placed_box(block: dict) -> tuple:
    """画像を置いた箱 (回転前の空間)。`transform` で単位正方形を写した 4 隅を囲む箱。

    PyMuPDF に計算させる (MuPDF は 32 ビットの小数で計算するので、Python で書くと下位の桁が
    変わり、切り抜かれていない画像でも見える箱と一致しなくなる)。`transform` が無いか退化して
    いれば、見える箱を返す。
    """
    transform = block.get("transform")
    if transform:
        placed = pymupdf.Rect(0, 0, 1, 1) * pymupdf.Matrix(transform)
        if not placed.is_empty:
            return tuple(placed)
    return tuple(block["bbox"])


def _image_orient(
    transform: Optional[Sequence[float]], rot: "pymupdf.Matrix | None"
) -> Tuple[int, int, int, int]:
    """画像ブロックの ``transform`` から、画素空間 → 表示上の向き (`ImageElement.orient`)。

    PyMuPDF の画像ブロックの ``transform`` は、画素空間 (x 右・y 下、0〜1 に正規化) を回転前の
    ページ空間 (y 下) へ写す (`insert_image(..., rotate=...)` と `/Rotate` の組合せを描画して
    実測した。画素の y 下はページの y 下へそのまま対応し、上下の反転は挟まない)。これに ``rot``
    を合成した線形部分が 90° 単位の回転・反転のどれかなら、その符号を返す。斜めの配置や
    退化した行列は既定の向き (書き出しは軸に揃った箱へ貼るだけ) にする。
    """
    if not transform:
        return UPRIGHT_ORIENT
    m = pymupdf.Matrix(transform)
    if rot is not None:
        m = m * rot
    u = _orient_axis(m.a, m.b)
    v = _orient_axis(m.c, m.d)
    if u is None or v is None or (u[0] == 0) == (v[0] == 0):
        return UPRIGHT_ORIENT
    return (u[0], u[1], v[0], v[1])


# 破線として読む数の並びの長さの上限。超えるものは実線にする。
_MAX_DASH_ITEMS = 32
_DASHES = re.compile(r"^\s*\[([^\]]*)\]\s*(\S+)\s*$")


def _dash_of(drawing: dict) -> Optional[Dash]:
    """破線の形。`dashes` は `"[ 6 2 ] 2"` のように返る。実線と、読めない値は `None`。"""
    found = _DASHES.match(drawing.get("dashes") or "")
    if found is None:
        return None
    try:
        pattern = tuple(float(v) for v in found.group(1).split())
        offset = float(found.group(2))
    except ValueError:
        return None
    if len(pattern) > _MAX_DASH_ITEMS or not all(0 <= v < math.inf for v in pattern):
        return None
    if sum(pattern) == 0 or not math.isfinite(offset):
        return None
    # `lineCap` は (線の始め, 切れ目, 線の終わり) の形
    cap = (drawing.get("lineCap") or (0, 0, 0))[1]
    return Dash(pattern, offset, int(cap))


def _drawing_elements(
    drawing: dict,
    z: int,
    rot: "pymupdf.Matrix | None" = None,
    opacity: float = 1.0,
) -> List[Element]:
    """get_cdrawings() の 1 描画を要素へ変換する。単一の線/矩形は編集しやすい
    専用要素 (Line/Rect) に、それ以外は path d 文字列の PathElement に落とす。
    ``rot`` はページの回転行列で、座標はすべて表示上へ写す。``opacity`` は図形自身の不透明度に
    掛ける値 (`_Shape`)。"""
    dtype = drawing.get("type", "s")  # "s" stroke / "f" fill / "fs" both
    stroke = rgbf_to_hex(drawing.get("color")) if dtype in ("s", "fs") else None
    fill = rgbf_to_hex(drawing.get("fill")) if dtype in ("f", "fs") else None
    stroke = with_opacity(stroke, _times(drawing.get("stroke_opacity"), opacity))
    fill = with_opacity(fill, _times(drawing.get("fill_opacity"), opacity))
    dash = _dash_of(drawing) if stroke else None
    width = float(drawing.get("width", 1.0) or 1.0)
    items = drawing.get("items", [])
    rect_b = drawing.get("rect")
    # 全部 0 の箱は「箱が無い」とみなし、写さない (写すと回転で平行移動した箱になる)
    bbox = (
        Rect.from_xyxy(*_map_xyxy(rect_b, rot))
        if rect_b and any(rect_b)
        else Rect(0, 0, 0, 0)
    )

    # 単純形状は専用要素に (選択・編集しやすい)
    if len(items) == 1:
        it = items[0]
        if it[0] == "l":
            p0, p1 = _xy(it[1], rot), _xy(it[2], rot)
            return [
                LineElement(
                    bbox=bbox,
                    z=z,
                    x0=p0[0],
                    y0=p0[1],
                    x1=p1[0],
                    y1=p1[1],
                    width=width,
                    color=stroke or "#000000",
                    dash=dash,
                )
            ]
        if it[0] == "re":
            return [
                RectElement(
                    bbox=bbox,
                    z=z,
                    rect=Rect.from_xyxy(*_rect_item(it[1], rot)),
                    stroke=stroke,
                    fill=fill,
                    stroke_width=width,
                    dash=dash,
                )
            ]

    d = _items_to_path_d(items, bool(drawing.get("closePath")), rot)
    if not d:
        return []
    return [
        PathElement(
            bbox=bbox,
            z=z,
            d=d,
            stroke=stroke,
            fill=fill,
            stroke_width=width,
            dash=dash,
            even_odd=bool(drawing.get("even_odd")),
        )
    ]


def _times(own: Optional[float], opacity: float) -> float:
    return (1.0 if own is None else own) * opacity


def _items_to_path_d(
    items: list, close: bool, rot: "pymupdf.Matrix | None" = None
) -> str:
    """描画 items (l/c/re/qu) を SVG path の d 文字列へ直列化する。連続セグメントは
    始点一致なら M を挟まず繋ぎ、re/qu は独立サブパスとして出力する。

    ``rot`` はページの回転行列で、出力する点だけを表示上へ写す (始点一致の判定は写す前の
    点どうしで行う)。回転は 90 度単位なので、写した矩形も軸に揃い `H`/`V` で書ける。
    """
    parts: List[str] = []
    last = None

    def moveto(p):
        nonlocal last
        parts.append(f"M{_pt(_xy(p, rot))}")
        last = p

    for it in items:
        op = it[0]
        if op == "l":
            p0, p1 = it[1], it[2]
            if last is None or last != p0:
                moveto(p0)
            parts.append(f"L{_pt(_xy(p1, rot))}")
            last = p1
        elif op == "c":
            p0, c1, c2, p1 = it[1], it[2], it[3], it[4]
            if last is None or last != p0:
                moveto(p0)
            c1, c2, end = (_xy(p, rot) for p in (c1, c2, p1))
            parts.append(f"C{_pt(c1)} {_pt(c2)} {_pt(end)}")
            last = p1
        elif op == "re":
            parts.append(rect_d(*_rect_item(it[1], rot)))
            last = None
        elif op == "qu":
            ul, ur, ll, lr = _quad_item(it[1], rot)
            parts.append(f"M{_pt(ul)}L{_pt(ur)}L{_pt(lr)}L{_pt(ll)}Z")
            last = None

    d = " ".join(parts)
    if close and d:
        d += " Z"
    return d


def _clip_index(drawings: list) -> dict:
    """`get_cdrawings(extended=True)` の `type="clip"` を scissor 矩形で索引する。

    画像ブロック (`get_text("dict")`) はクリップ形状を持たないので、bbox が一致する
    clip を引き当てて紐づける。キーは座標を小数第 1 位で丸めた 4 つ組で、線形走査
    (画像数 × clip 数) を避ける — どちらの件数も PDF 作成者が決めるため、総当たりは
    O(n^2) が素通りする (`_SeqnoIndex` と同じ理由)。

    items が矩形 1 個だけの clip は索引へ入れない。ページ全体の既定クリップがこの形で、
    拾うと無意味な `<clipPath>` が画像の数だけ増えるからである。矩形で切り抜いた画像は、
    `_ImageReader.element` が見える箱の矩形で切る。items が空の clip も同じ理由で入れない
    (切り抜く形が無いので索引に載せる意味が無い)。
    """
    index: dict = {}
    for drw in drawings:
        if drw.get("type") != "clip":
            continue
        items = drw.get("items") or []
        if not items:
            continue
        if len(items) == 1 and items[0][0] == "re":
            continue
        scissor = drw.get("scissor")
        if scissor is None:
            continue
        key = tuple(round(v, 1) for v in scissor)
        index.setdefault(key, []).append(drw)
    return index


def _clip_path_for(
    index: dict, bbox: Rect, rot: "pymupdf.Matrix | None" = None
) -> Tuple[str, bool]:
    """画像 bbox に一致するクリップの SVG path `d` と、重なった所を穴にするかを返す。
    無ければ空文字列。

    ``bbox`` と索引は回転前の空間で引き当て、返す `d` だけを ``rot`` で表示上へ写す。

    候補は最も内側 (`level` が大きい) を優先する。SVG の `<clipPath>` はサブパスを
    足すと**和集合**になり、入れ子クリップの交差にはならないため、複数を 1 個へ畳むと
    切り抜きが広がってしまう (最内だけを採るほうが、広げるより安全側)。

    level 降順に走査し、**最初に非空の `d` を返した候補**を採る。level 最大の 1 個だけを
    選んでから上限判定すると、選ばれた候補が item 数上限超のとき、同じ scissor に有効な
    下位候補があってもクリップが落ちる。落ちた結果は不透明な矩形が下の図形を覆い隠す
    状態で、この機能が直したバグ (螺旋切り抜きの消失) の無言の再発になる。どの候補も
    使えなければクリップ無しで貼る。

    形が画像の見える箱 (``bbox``) からはみ出す候補も飛ばす。外の切り抜きが小さい矩形で、
    内の切り抜きが大きい形の入れ子では、両方の scissor が同じ (交わり) になり、内の形だけで
    切ると見えないはずの所まで描いてしまう。
    """
    key = (round(bbox.x, 1), round(bbox.y, 1), round(bbox.x1, 1), round(bbox.y1, 1))
    cands = index.get(key)
    if not cands:
        return "", False
    for cand in sorted(cands, key=lambda c: c.get("level") or 0, reverse=True):
        items = cand.get("items") or []
        if len(items) > MAX_CLIP_ITEMS or not _within(items, bbox):
            continue
        d = _items_to_path_d(items, True, rot)
        if d:
            return d, bool(cand.get("even_odd"))
    return "", False


# 切り抜きの形が、画像の見える箱からはみ出してよい幅 (pt)。索引の丸め (小数第 1 位) と同じ。
_CLIP_SLACK = 0.1


def _within(items: list, bbox: Rect) -> bool:
    """`get_cdrawings` の items の点が、すべて ``bbox`` の中 (`_CLIP_SLACK` まで) にあるか。

    曲線は制御点で見る (曲線そのものより外に出うるので、はみ出すと見る側に倒れる)。
    """
    for it in items:
        if it[0] == "re":
            x0, y0, x1, y1 = it[1]
            points = ((x0, y0), (x1, y1))
        elif it[0] == "qu":
            points = it[1]
        else:
            points = it[1:]
        for x, y in points:
            if not (
                bbox.x - _CLIP_SLACK <= x <= bbox.x1 + _CLIP_SLACK
                and bbox.y - _CLIP_SLACK <= y <= bbox.y1 + _CLIP_SLACK
            ):
                return False
    return True


# --- 描画命令 (`model.pdf_ops`) から PDF を書く ---------------------------------------------

_FontBytes = Callable[[FontFace], bytes]
# 書体の名前ごとの「字形番号 -> 書いた文字の ToUnicode の宛先 (16 進)」。
_Written = Dict[str, Dict[int, str]]
_RIGHT_ANGLE = 90
# 墨 (K) の段階: 0〜100 % を 1 % 刻みで持つ。
_K_STEPS = 100
_BYTE_MAX = 255
# 墨の画像を作る画素数の上限。`export/grayscale.MAX_GRAY_IMAGE_PIXELS` と同じ値
# (このモジュールは `export/` を読まないので複製する)。
_MAX_K_IMAGE_PIXELS = 40_000_000
# これより大きい墨の画像は、途中の TIFF を圧縮する。時間は倍になるが、A4 の 600dpi で
# メモリの増え方が約 540MB から 350MB に減る。
_K_PACK_OVER_PIXELS = 16_000_000


class PdfWriter:
    """描画命令のページを 1 つの PDF に書く。文書を開いたまま `add_pages` で何回かに分けて
    ページを足し、`finish` で 1 回だけフォントをサブセットして保存する。

    `ink` が "k" なら、色 (書き出し側でグレーにしたもの) を墨 (K) だけの CMYK で書く
    (`_device`・`_SpecPage._k_image`)。"rgb" (既定) は RGB のまま書く。

    書体は `FontFace` ごとに 1 個だけ PyMuPDF のフォントにする (バイト列は `font_bytes` から
    受け取る。このモジュールは `export/` を読まない)。同じ書体は何ページに使っても PDF の
    書体 1 組に畳まれる。

    スレッド安全ではない。1 つの書き手は 1 つのスレッドだけが使う (大域の状態は持たない)。
    """

    def __init__(self, font_bytes: _FontBytes, *, ink: Ink = "rgb") -> None:
        self._font_bytes = font_bytes
        self._ink: Ink = ink
        self._fonts: Dict[FontFace, "pymupdf.Font"] = {}
        self._doc: "pymupdf.Document" = pymupdf.open()
        self._written: _Written = {}
        self._noted: Dict[str, Set[str]] = {}

    def add_pages(self, specs: Sequence[PdfPageSpec]) -> None:
        """`specs` を順にページとして足す。"""
        for spec in specs:
            _SpecPage(self, spec).draw()

    def finish(self, path: Path) -> int:
        """使った字だけにフォントを絞って `path` へ書き、ページ数を返す。"""
        self._doc.subset_fonts()
        _fix_tounicode(self._doc, self._written)
        self._doc.save(str(path), garbage=3, deflate=True)
        return self._doc.page_count

    def close(self) -> None:
        self._doc.close()

    def _note(self, font: "pymupdf.Font", text: str) -> None:
        """書いた文字を書体の名前・字形番号ごとに覚える (`finish` で ToUnicode を直すため)。

        同じ字形に 2 種類の文字が来たら先に書いた方を採る。名前で束ねるので、同じ名前になる
        可変フォントのインスタンス (太さ違い) の記録は合わさる (字形番号は共通)。
        """
        glyphs = self._written.setdefault(font.name, {})
        noted = self._noted.setdefault(font.name, set())
        for ch in text:
            if ch in noted:
                continue
            noted.add(ch)
            gid = font.has_glyph(ord(ch))
            if gid:
                glyphs.setdefault(gid, _unicode_hex(ch))

    def _font(self, face: FontFace) -> "pymupdf.Font":
        font = self._fonts.get(face)
        if font is None:
            font = pymupdf.Font(fontbuffer=self._font_bytes(face))
            self._fonts[face] = font
        return font


class _SpecPage:
    """1 ページ分の命令を描く。

    命令を続けて描ける組 (`_groups`) に分け、**後ろの組から**ページの内容の先頭へ差し込む
    (`overlay=False`)。先頭へ足していくので重なりの順は命令の順のままになる。末尾へ足す
    (`overlay=True`) と PyMuPDF が足すたびにページの内容全体を走査して q/Q の釣り合いを
    確かめ、密なページで時間が命令数の二乗で伸びるため。

    命令の座標はページ座標なので、`origin` を引いて PDF のページ (左上原点・y 下向き) へ
    置く。内容ストリームへ直接書くクリップだけは PDF の空間 (y 上向き) へ写す。
    """

    def __init__(self, writer: PdfWriter, spec: PdfPageSpec) -> None:
        self._writer = writer
        self._spec = spec
        self._page = writer._doc.new_page(width=spec.width, height=spec.height)

    def draw(self) -> None:
        for group in reversed(_groups(self._spec.ops)):
            first = group[0]
            if isinstance(first, TextOp):
                self._texts(group)
            elif isinstance(first, ImageOp):
                self._image(first)
            else:
                self._shapes(group)
        # 組ごとに足した内容ストリームを 1 本にまとめる (密なページで数千本になり、
        # 1 本ずつのオブジェクトの分だけファイルが数倍に膨らむ)。
        self._page.clean_contents()

    def _at(self, x: float, y: float) -> "pymupdf.Point":
        ox, oy = self._spec.origin
        return pymupdf.Point(x - ox, y - oy)

    def _shapes(self, ops: List[Op]) -> None:
        """続く図形を 1 つの `Shape` に描いて確定させる。"""
        shape = self._page.new_shape()
        ink = self._writer._ink
        for op in ops:
            if isinstance(op, LineOp):
                shape.draw_line(self._at(op.x0, op.y0), self._at(op.x1, op.y1))
                _finish(shape, None, op.color, op.width, op.dash, ink, closePath=False)
            elif isinstance(op, RectOp):
                r = op.rect
                shape.draw_rect(pymupdf.Rect(self._at(r.x, r.y), self._at(r.x1, r.y1)))
                _finish(
                    shape,
                    op.fill,
                    op.stroke,
                    op.stroke_width,
                    op.dash,
                    ink,
                    closePath=True,
                )
            elif isinstance(op, PathOp):
                self._path(shape, op.segments)
                _finish(
                    shape,
                    op.fill,
                    op.stroke,
                    op.stroke_width,
                    op.dash,
                    ink,
                    closePath=False,
                    even_odd=op.even_odd,
                )
        shape.commit(overlay=False)

    def _path(self, shape: "pymupdf.Shape", segments: Segments) -> None:
        """M/L/C/Z の列を `shape` へ描く。Z は始点へ線を戻してから閉じる (`h`)。"""
        start = cur = None
        for cmd, v in segments:
            if cmd == "M":
                start = cur = self._at(v[0], v[1])
            elif cmd == "L" and cur is not None:
                cur = shape.draw_line(cur, self._at(v[0], v[1]))
            elif cmd == "C" and cur is not None:
                c1, c2, end = (self._at(v[k], v[k + 1]) for k in (0, 2, 4))
                cur = shape.draw_bezier(cur, c1, c2, end)
            elif cmd == "Z" and start is not None and cur is not None:
                if shape.last_point is not None:
                    if cur != start:
                        shape.draw_line(cur, start)
                    shape.draw_cont += "h\n"
                cur = start

    def _texts(self, ops: List[TextOp]) -> None:
        """縮め率・回転・色の同じ行の組を、TextWriter 1 個と `write_text` 1 回で書く。

        `morph` は 1 つの支点 P を中心に縮め S と回転 R を掛ける。行ごとの描き方は「起点 o を
        基点に縮め、支点 p の周りに回す」なので、各行の起点を次の o' へ置き直して書くと、
        P の周りの S・R で行ごとの描き方と同じ位置に来る:

            o' = P + S^-1 (o - p + R^-1 (p - P))

        (P = p なら o' = p + (o - p) / scale_x)。回転の向きは `morph` が PDF の空間 (y 上向き)
        で掛かるので SVG と逆の符号にする。
        """
        first = ops[0]
        if first.scale_x <= 0:
            return
        big_p = self._at(*first.pivot)
        rad = math.radians(first.rotation)
        cos, sin = math.cos(rad), math.sin(rad)
        tw = pymupdf.TextWriter(self._page.rect)
        for op in ops:
            p = self._at(*op.pivot)
            o = self._at(op.x, op.y)
            # R^-1 (p - P): 時計回り (y 下向き) の回転を戻す
            dx, dy = p.x - big_p.x, p.y - big_p.y
            ux, uy = dx * cos + dy * sin, -dx * sin + dy * cos
            pos = pymupdf.Point(
                big_p.x + (o.x - p.x + ux) / op.scale_x, big_p.y + (o.y - p.y + uy)
            )
            for text, face in op.runs:
                font = self._writer._font(face)
                self._writer._note(font, text)
                _rect, pos = tw.append(pos, text, font=font, fontsize=op.size)
        mat = pymupdf.Matrix(first.scale_x, 1) * pymupdf.Matrix(-first.rotation)
        # `write_text` は最後に、`used_fonts` (等幅フラグの立った書体だけが入る) の書体へ
        # `repair_mono_font` を掛け、`/W` を「全字が空白の幅」で上書きする。MS ゴシックの
        # ような等幅フラグの和文書体では漢字の字送りが半分になるので、空にして掛けさせない
        # (`used_fonts` を読むのはこの修理だけ)。
        tw.used_fonts.clear()
        tw.write_text(
            self._page,
            color=_device(first.color, self._writer._ink),
            opacity=_opacity(first.color),
            morph=(big_p, mat),
            overlay=False,
        )

    def _image(self, op: ImageOp) -> None:
        """画像を貼る。`insert_image` の `rotate` は反時計回りなので符号を返す。クリップは
        `insert_image` が足した内容ストリームを `q <パス> W n ... Q` で包んで掛ける。"""
        r = op.rect
        rect = pymupdf.Rect(self._at(r.x, r.y), self._at(r.x1, r.y1))
        before = set(self._page.get_contents())
        rotate = -op.rotate % (4 * _RIGHT_ANGLE)
        k_image = _k_image_streams(op.data) if self._writer._ink == "k" else None
        if k_image is not None:
            self._k_image(rect, k_image, rotate)
        else:
            self._page.insert_image(
                rect,
                stream=op.data,
                rotate=rotate,
                keep_proportion=False,
                overlay=False,
            )
        if op.clip is None:
            return
        added = [x for x in self._page.get_contents() if x not in before]
        clip = self._clip_ops(op.clip) + (b" W* n\n" if op.clip_even_odd else b" W n\n")
        doc = self._writer._doc
        for xref in added:
            body = doc.xref_stream(xref)
            doc.update_stream(xref, b"q\n" + clip + body + b"\nQ\n")

    def _k_image(self, rect: "pymupdf.Rect", k_image: "_KImage", rotate: int) -> None:
        """`_k_image_streams` が作った墨の画像を貼る。貼った画像の色空間は ICCBased になるので、
        DeviceCMYK へ書き換える (ICC のままだと印刷側で 4 色に分かれうるため)。"""
        cmyk, mask = k_image
        xref = self._page.insert_image(
            rect,
            stream=cmyk,
            mask=mask,
            rotate=rotate,
            keep_proportion=False,
            overlay=False,
        )
        self._writer._doc.xref_set_key(xref, "ColorSpace", "/DeviceCMYK")

    def _clip_ops(self, segments: Segments) -> bytes:
        """パスを内容ストリームの命令 (PDF の空間) にする。"""
        ox, oy = self._spec.origin
        h = self._spec.height

        def pt(x: float, y: float) -> str:
            return f"{fmt_num(x - ox)} {fmt_num(h - (y - oy))}"

        parts: List[str] = []
        for cmd, v in segments:
            if cmd == "M":
                parts.append(f"{pt(v[0], v[1])} m")
            elif cmd == "L":
                parts.append(f"{pt(v[0], v[1])} l")
            elif cmd == "C":
                parts.append(f"{pt(v[0], v[1])} {pt(v[2], v[3])} {pt(v[4], v[5])} c")
            elif cmd == "Z":
                parts.append("h")
        return "\n".join(parts).encode("ascii")


def _text_key(op: TextOp) -> tuple:
    return (op.scale_x, op.rotation, op.color)


def _groups(ops: Sequence[Op]) -> List[List[Op]]:
    """命令を続けて描ける組に分ける: 続く図形、縮め率・回転・色の同じ続く文字、画像 1 枚。"""
    groups: List[List[Op]] = []
    for op in ops:
        last = groups[-1][-1] if groups else None
        if isinstance(op, TextOp):
            same = isinstance(last, TextOp) and _text_key(last) == _text_key(op)
        else:
            same = _is_shape(op) and last is not None and _is_shape(last)
        if same:
            groups[-1].append(op)
        else:
            groups.append([op])
    return groups


def _is_shape(op: Op) -> bool:
    return isinstance(op, (LineOp, RectOp, PathOp))


def _opacity(color: Rgba) -> float:
    return color[3] if color[3] < 1 else -1


def _luma(r: int, g: int, b: int) -> int:
    # Pillow の convert("L") と同じ固定小数点式 (ITU-R 601-2)。`export/grayscale.luma` と同じ式で、
    # このモジュールは `export/` を読まないので複製して置く。
    return (r * 19595 + g * 38470 + b * 7471 + 0x8000) >> 16


@functools.lru_cache(maxsize=None)
def _k_table() -> Tuple[float, ...]:
    """墨 K = 0〜100 % の各値を、PyMuPDF が RGB にしたときの輝度の表 (添字が K の %)。

    K100 は RGB で (35, 31, 32) になり黒 (0) ではないので、RGB の明るさから K を逆算するには
    単純な 1 - 輝度 ではなくこの表を引く (K100 の黒が K87 に薄まらないように)。
    """
    lumas = []
    for step in range(_K_STEPS + 1):
        pm = pymupdf.Pixmap(pymupdf.csCMYK, pymupdf.IRect(0, 0, 1, 1), False)
        pm.set_pixel(0, 0, (0, 0, 0, round(step * _BYTE_MAX / _K_STEPS)))
        lumas.append(float(_luma(*pymupdf.Pixmap(pymupdf.csRGB, pm).pixel(0, 0))))
    return tuple(lumas)


def _k_of_luma(luma: float) -> float:
    """輝度に最も近い表の K (0〜1、1/100 刻み)。"""
    table = _k_table()
    step = min(range(len(table)), key=lambda i: abs(table[i] - luma))
    return step / _K_STEPS


def _k_from_rgb(r: float, g: float, b: float) -> float:
    """RGB (各 0〜1) の色を、同じ明るさに見える墨 K (0〜1) にする。"""
    return _k_of_luma(_luma(*(round(v * _BYTE_MAX) for v in (r, g, b))))


@functools.lru_cache(maxsize=None)
def _k_lut() -> Tuple[int, ...]:
    """灰色の画素 (0〜255) を K の画素 (0〜255) にする `Image.point` の表。"""
    return tuple(round(_k_of_luma(v) * _BYTE_MAX) for v in range(_BYTE_MAX + 1))


def _device(color: Rgba, ink: Ink) -> tuple:
    """`Shape.finish`・`write_text` に渡す色。"rgb" は (R, G, B)、"k" は (0, 0, 0, K)。"""
    if ink == "rgb":
        return color[:3]
    return (0, 0, 0, _k_from_rgb(*color[:3]))


# 墨の画像: (K だけの CMYK の TIFF, アルファの PNG か None)。
_KImage = Tuple[bytes, Optional[bytes]]


def _k_image_streams(data: bytes) -> Optional[_KImage]:
    """画像を墨 (K) だけの CMYK の TIFF と、透明度のマスクの PNG にする。

    PyMuPDF の CMYK の Pixmap はアルファを乗算済みで要し、`insert_image` は `pixmap=` と
    `mask=` を併用できないので、Pillow で 2 つのバイト列に分けて作る。
    作れないとき (Pillow が開けない・変換で失敗する・画素数が上限を超える) は `None` を返し、
    呼び手はその 1 枚だけ元の画像のまま貼る。1 枚の画像で書き出し全体を止めないため
    (`export/grayscale.to_gray_image` も同じ画像を原本のまま渡してくる)。上限はデコードの
    前に寸法で切る (`Image.open` はヘッダしか読まない)。
    """
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > _MAX_K_IMAGE_PIXELS:
                return None
            mask = None
            src = im
            if _has_alpha(im):
                src = im.convert("RGBA")
                mask = _png(src.getchannel("A"))
            k = src.convert("L").point(_k_lut())
        del src, im  # 元の画素を持ったまま CMYK を作らない
        zero = Image.new("L", k.size, 0)
        packing = "tiff_lzw" if k.width * k.height > _K_PACK_OVER_PIXELS else None
        buf = io.BytesIO()
        Image.merge("CMYK", (zero, zero, zero, k)).save(
            buf, format="TIFF", compression=packing
        )
        return buf.getvalue(), mask
    except Exception:  # noqa: BLE001 - 作れない画像は元の画像のまま貼る (上記 docstring)
        return None


def _has_alpha(im: "Image.Image") -> bool:
    # `export/grayscale.has_alpha_channel` と同じ判定 (このモジュールは `export/` を読まない)。
    return im.mode in ("RGBA", "LA", "PA") or (
        im.mode == "P" and "transparency" in im.info
    )


def _png(im: "Image.Image") -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _finish(
    shape: "pymupdf.Shape",
    fill: Optional[Rgba],
    stroke: Optional[Rgba],
    width: float,
    dash: Optional[Dash],
    ink: Ink,
    **how,
) -> None:
    """描いた形を塗る・線を引く。`how` は `Shape.finish` へそのまま渡す。

    どちらも無い (線の幅が 0 以下を含む) なら何も描かない (`finish` は色が無くても既定の黒で線を
    引くため、描いた分を捨てる)。
    """
    if stroke is not None and width <= 0:
        stroke = None
    if fill is None and stroke is None:
        shape.draw_cont = ""
        shape.last_point = None
        return
    shape.finish(
        width=width if stroke is not None else 0,
        color=_device(stroke, ink) if stroke is not None else None,
        fill=_device(fill, ink) if fill is not None else None,
        dashes=_dash_text(dash),
        lineCap=dash.cap if dash is not None else 0,
        fill_opacity=fill[3] if fill is not None else 1,
        stroke_opacity=stroke[3] if stroke is not None else 1,
        **how,
    )


def _dash_text(dash: Optional[Dash]) -> Optional[str]:
    if dash is None:
        return None
    return f"[{' '.join(fmt_num(v) for v in dash.pattern)}] {fmt_num(dash.offset)}"


# ToUnicode (CMap) の bfchar / bfrange の区画と、その中の 1 項目。
_BFCHAR = re.compile(r"beginbfchar(.*?)endbfchar", re.S)
_BFRANGE = re.compile(r"beginbfrange(.*?)endbfrange", re.S)
_CHAR_ENTRY = re.compile(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_RANGE_ENTRY = re.compile(
    r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]+>|\[[^\]]*\])"
)
_HEX_ITEM = re.compile(r"<([0-9A-Fa-f]+)>")


def _unicode_hex(ch: str) -> str:
    """ToUnicode の宛先に書く 1 字の 16 進 (UTF-16BE。基本多言語面の外はサロゲート対)。"""
    return ch.encode("utf-16-be").hex()


def _fix_tounicode(doc: "pymupdf.Document", written: _Written) -> None:
    """書いた文字が別の文字として読まれないよう、各書体の ToUnicode を直す。

    MuPDF は書体を埋め込むとき、字形番号から Unicode を逆に引いて ToUnicode を作る。いくつか
    の文字が 1 つの字形を共有する書体では、書いた文字でない方が選ばれうる (空白 -> NBSP、
    `-` -> U+2011、`金` -> 互換漢字 U+F90A など)。そのままではコピー・検索で別の文字になる
    ので、書いた字形の CID (Identity-H なので元の書体の字形番号) の宛先を書いた文字にする:

        <000e> <2011>   ->   <000e> <002d>

    書体は BaseFont の `+` より後ろ (サブセットの印を除いた名前) で `written` と引き当てる。
    """
    seen: Set[int] = set()
    for page in doc:
        for xref, _ext, _kind, basefont, *_rest in page.get_fonts(full=True):
            if xref in seen:
                continue
            seen.add(xref)
            wanted = written.get(basefont.split("+", 1)[-1])
            if not wanted:
                continue
            kind, ref = doc.xref_get_key(xref, "ToUnicode")
            if kind != "xref":
                continue
            cmap_xref = int(ref.split()[0])
            text = doc.xref_stream(cmap_xref).decode("latin-1")
            fixed = _remap_cmap(text, wanted)
            if fixed != text:
                doc.update_stream(cmap_xref, fixed.encode("latin-1"))


def _remap_cmap(text: str, wanted: Dict[int, str]) -> str:
    """ToUnicode の本文で、`wanted` の CID の宛先を `wanted` の値 (16 進) にした本文を返す。

    宛先の違う CID を含む bfrange は配列の形に開いて、その字だけを替える (行数は変えない
    ので、区画の先頭の件数を直さずに済む)。
    """
    cids = sorted(wanted)

    def char_fix(m: "re.Match[str]") -> str:
        dst = wanted.get(int(m.group(1), 16))
        if dst is None or dst == m.group(2).lower():
            return m.group(0)
        return f"<{m.group(1)}> <{dst}>"

    def range_fix(m: "re.Match[str]") -> str:
        lo, hi = int(m.group(1), 16), int(m.group(2), 16)
        k = bisect.bisect_left(cids, lo)
        if k == len(cids) or cids[k] > hi:
            return m.group(0)
        raws = _range_raw(m.group(3), hi - lo + 1)
        items = [
            f"<{wanted[lo + i]}>" if lo + i in wanted else raw
            for i, raw in enumerate(raws)
        ]
        if [x.lower() for x in items] == [x.lower() for x in raws]:
            return m.group(0)
        return f"<{m.group(1)}> <{m.group(2)}> [{' '.join(items)}]"

    text = _BFCHAR.sub(lambda m: _CHAR_ENTRY.sub(char_fix, m.group(0)), text)
    return _BFRANGE.sub(lambda m: _RANGE_ENTRY.sub(range_fix, m.group(0)), text)


def _range_raw(dst: str, n: int) -> List[str]:
    """bfrange の宛先を各 CID の `<hex>` の列にする。"""
    if dst.startswith("["):
        return [f"<{h}>" for h in _HEX_ITEM.findall(dst)]
    start = int(dst[1:-1], 16)
    return [f"<{start + i:04x}>" for i in range(n)]
