"""編集操作のコマンド群。モデル (Page/Element) を直接更新する。

旧実装は ``QUndoCommand`` 派生だったが、QtWebEngine 撤廃に伴い素の Python クラスへ。
:class:`web.undo_stack.UndoStack` が push 時に ``redo()`` を実行し、``undo()`` /
``redo()`` で巻き戻す。``redo()`` / ``undo()`` の本体とコンストラクタ・シグネチャは
従来と不変 (rpc_methods 側は無改変)。
"""

from __future__ import annotations

import copy
import dataclasses
from typing import List, Optional, Sequence, Tuple

from dictionary.apply import can_reflow, join_fields
from model.document import Page
from model.elements import (
    DictMatch,
    DictRevertInfo,
    Element,
    ImageElement,
    LineElement,
    ManualStyle,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    cover_origin,
    revert_info_of,
)
from model.geometry_ops import AxisMap, map_path_d


class DeleteCommand:
    def __init__(self, elements: List[Element]):
        self.pages: tuple = ()
        self.elements = list(elements)

    def redo(self) -> None:
        for el in self.elements:
            el.deleted = True

    def undo(self) -> None:
        for el in self.elements:
            el.deleted = False


class RestoreCommand:
    """論理削除した要素を再表示する (``DeleteCommand`` の鏡像)。

    削除一覧の行ごとの「戻す」が使う。全体の Undo と違い、指定した要素だけを対象に
    するので、後から別の要素を削除していても巻き込まない。
    """

    def __init__(self, elements: List[Element]):
        self.pages: tuple = ()
        self.elements = list(elements)

    def redo(self) -> None:
        for el in self.elements:
            el.deleted = False

    def undo(self) -> None:
        for el in self.elements:
            el.deleted = True


class AddElementCommand:
    """要素を 1 つページに追加する (枠線など)。``DeleteCommand`` と対称で、
    redo で可視化・undo で非表示にする (要素はリストに残し ``deleted`` で制御)。"""

    def __init__(self, page: Page, element: Element):
        self.pages = (page,)
        self.page = page
        self.element = element

    def redo(self) -> None:
        if self.element not in self.page.elements:
            self.page.elements.append(self.element)
        self.element.deleted = False

    def undo(self) -> None:
        self.element.deleted = True


class ReplaceTextCommand:
    def __init__(
        self,
        el: TextElement,
        new_text: str,
        dict_match: Optional[DictMatch] = None,
        new_bbox: Optional[Rect] = None,
        wrap_align: Optional[str] = None,
        baseline_y: Optional[float] = None,
        extras: Optional[List[TextElement]] = None,
        line_pitch: Optional[float] = None,
        first_baseline: Optional[float] = None,
        line_count: Optional[int] = None,
    ):
        self.pages: tuple = ()
        self.el = el
        self.new_text = new_text
        self.dict_match = dict_match
        # 折返し畳み込み時に結合テキストを据え直す合成領域と据え方 (`dictionary/apply.py`
        # の `_Replacement.new_bbox` / `align` / `baseline_y`)。None なら変更しない。
        self.new_bbox = new_bbox
        self.wrap_align = wrap_align
        self.baseline_y = baseline_y
        self.line_pitch = line_pitch
        self.first_baseline = first_baseline
        self.line_count = line_count
        self.old_line_info = (el.line_pitch, el.wrap_first_baseline, el.wrap_line_count)
        self.old_text = el.text
        self.old_match = el.dict_match
        self.old_bbox = el.bbox
        self.old_wrap_align = el.wrap_align
        self.old_origin_y = el.origin_y
        self.old_revert = el.dict_revert
        # 箇所単位の「戻す」が復元に使う置換前状態。後続行 (extras) は id で持つ。
        self.revert_info = revert_info_of(el, extras or [])

    def redo(self) -> None:
        self.el.text = self.new_text
        if self.dict_match is not None:
            self.el.dict_match = self.dict_match
        if self.new_bbox is not None:
            self.el.bbox = self.new_bbox
        if self.wrap_align is not None:
            self.el.wrap_align = self.wrap_align
        if self.baseline_y is not None:  # 折返し畳み込みは下揃え (最終行のベースライン)
            self.el.origin_y = self.baseline_y
        if self.line_count is not None:  # 折返しの元の行情報
            self.el.line_pitch = self.line_pitch
            self.el.wrap_first_baseline = self.first_baseline
            self.el.wrap_line_count = self.line_count
        # 既に復元情報があるなら上書きしない。A→B→C と辞書が連鎖したとき、上書きすると
        # 戻し先が中間の置換結果 B になり、原文 A にも畳み込んだ後続行にも戻れなくなる。
        # 「戻す」は常に最初の原文まで一段で戻す。
        if self.el.dict_revert is None:
            self.el.dict_revert = self.revert_info

    def undo(self) -> None:
        self.el.text = self.old_text
        self.el.dict_match = self.old_match
        self.el.bbox = self.old_bbox
        self.el.wrap_align = self.old_wrap_align
        self.el.origin_y = self.old_origin_y
        self.el.line_pitch, self.el.wrap_first_baseline, self.el.wrap_line_count = (
            self.old_line_info
        )
        self.el.dict_revert = self.old_revert


class RevertDictMatchCommand:
    """辞書置換を 1 箇所だけ置換前へ戻す (Undo 可)。

    復元元は要素の `dict_revert` (`ReplaceTextCommand` が書く)。`extras` は折返し
    畳み込みで論理削除した後続行で、戻すときに再表示し、undo で再び畳む。
    """

    def __init__(self, el: TextElement, extras: List[TextElement]):
        self.pages: tuple = ()
        self.el = el
        self.extras = list(extras)
        info = el.dict_revert
        if info is None:
            raise ValueError("dict_revert が無い要素は戻せない")
        self.info = info
        # undo (= 置換状態へ戻す) 用に現在値を握る
        self.cur_text = el.text
        self.cur_match = el.dict_match
        self.cur_bbox = el.bbox
        self.cur_wrap_align = el.wrap_align
        self.cur_origin_y = el.origin_y
        self.cur_line_info = (el.line_pitch, el.wrap_first_baseline, el.wrap_line_count)
        # extras は「折返し畳み込みで削除された後続行」が典型だが、それを redo が
        # 前提してよいとは限らない (extras の由来は呼び出し元の `dict_revert.extra_ids`
        # で、この要素自身が置換の一部として削除したとは限らない)。実測値を控え、
        # undo では強制 True ではなくここへ戻す。
        self.extra_was_deleted = [e.deleted for e in self.extras]
        # 「戻す」は手で直した書体・大きさ・背景の四角も、置換する前の値へ戻す。undo で手の値ごと編集後へ戻す。
        self.cur_style = (el.manual_style, el.cover_box)
        self.cur_reflow = (el.reflow, el.original_text)

    def redo(self) -> None:
        self.el.text = self.info.text
        self.el.bbox = self.info.bbox
        self.el.wrap_align = self.info.wrap_align
        self.el.origin_y = self.info.origin_y
        self.el.line_pitch = self.info.line_pitch
        self.el.wrap_first_baseline = self.info.wrap_first_baseline
        self.el.wrap_line_count = self.info.wrap_line_count
        self.el.dict_match = None
        self.el.dict_revert = None
        self.el.manual_style = self.info.manual_style
        self.el.cover_box = self.info.cover_box
        self.el.reflow = self.info.reflow
        if self.info.original_text is not None:
            self.el.original_text = self.info.original_text
        for ex in self.extras:
            ex.deleted = False

    def undo(self) -> None:
        self.el.text = self.cur_text
        self.el.bbox = self.cur_bbox
        self.el.wrap_align = self.cur_wrap_align
        self.el.origin_y = self.cur_origin_y
        self.el.line_pitch, self.el.wrap_first_baseline, self.el.wrap_line_count = (
            self.cur_line_info
        )
        self.el.dict_match = self.cur_match
        self.el.dict_revert = self.info
        self.el.manual_style, self.el.cover_box = self.cur_style
        self.el.reflow, self.el.original_text = self.cur_reflow
        for ex, was_deleted in zip(self.extras, self.extra_was_deleted):
            ex.deleted = was_deleted


@dataclasses.dataclass(frozen=True)
class TextEdit:
    """「文字の編集」で 1 要素へ書く値一式 (`EditTextCommand` の redo / undo が使う)。"""

    text: str
    original_text: str
    dict_match: Optional[DictMatch]
    font_size: float
    manual_style: Optional[ManualStyle]
    cover_box: Optional[bool] = None

    @staticmethod
    def of(el: TextElement) -> "TextEdit":
        return TextEdit(
            el.text,
            el.original_text,
            el.dict_match,
            el.font_size,
            el.manual_style,
            el.cover_box,
        )

    def write(self, el: TextElement) -> None:
        el.text = self.text
        el.original_text = self.original_text
        el.dict_match = self.dict_match
        el.font_size = self.font_size
        el.manual_style = self.manual_style
        el.cover_box = self.cover_box


class EditTextCommand:
    """文字の文言と手の値 (書体・大きさ・太さ・背景の四角) を変える。

    「このページの同じ語すべて」も 1 つのコマンドにまとめ、Undo 1 回で全部戻す。
    新しい値は呼び手 (`rpc_methods._rpc_editText`) が要素ごとに求めて渡す。
    """

    def __init__(self, page: Page, edits: List[Tuple[TextElement, TextEdit]]):
        self.label = "文字の編集"
        self.pages = (page,)
        self.edits = list(edits)
        self.olds = [TextEdit.of(el) for el, _ in self.edits]

    def redo(self) -> None:
        for el, new in self.edits:
            new.write(el)

    def undo(self) -> None:
        for (el, _), old in zip(self.edits, self.olds):
            old.write(el)


class UpdateCoverCommand:
    """手動の上書き (`TextElement.manual_cover`) の位置・大きさ・置換語を変える。

    ``rect`` を渡すと bbox とベースライン原点 (`cover_origin`。回さないなら左下) を据え直し、
    文字サイズを新しい矩形の文字方向と直交する辺 (回さないなら高さ) から計算し直し、
    拡大縮小で付いた伸び率は 1 に戻す (字の大きさだけ作り直して横の伸びが残らないように)。
    ``text`` を渡すと置換語と `dict_match.target` を変える。矩形色・文字色は
    書き出し時に新しい bbox から採り直されるので、ここでは持たない。
    """

    def __init__(
        self,
        el: TextElement,
        rect: Optional[Rect],
        text: Optional[str],
        font_size: Optional[float],
    ):
        self.label = "上書きの変更"
        self.pages: tuple = ()
        self.el = el
        self.new_bbox = rect
        self.new_font_size = font_size
        self.new_text = text
        self.old_bbox = el.bbox
        self.old_origin = (el.origin_x, el.origin_y)
        self.old_font_size = el.font_size
        self.old_stretch = el.stretch_x
        self.old_text = el.text
        self.old_original_text = el.original_text
        self.old_match = el.dict_match

    def redo(self) -> None:
        if self.new_bbox is not None:
            self.el.bbox = self.new_bbox
            self.el.origin_x, self.el.origin_y = cover_origin(
                self.new_bbox, self.el.rotation
            )
            self.el.stretch_x = 1.0
        if self.new_font_size is not None:
            self.el.font_size = self.new_font_size
        if self.new_text is not None:
            self.el.text = self.new_text
            self.el.original_text = self.new_text
            self.el.dict_match = DictMatch(source="", target=self.new_text)

    def undo(self) -> None:
        self.el.bbox = self.old_bbox
        self.el.origin_x, self.el.origin_y = self.old_origin
        self.el.font_size = self.old_font_size
        self.el.stretch_x = self.old_stretch
        self.el.text = self.old_text
        self.el.original_text = self.old_original_text
        self.el.dict_match = self.old_match


class UpdateBorderCommand:
    """利用者が置いた枠線 (`RectElement.manual_border`) の位置・大きさ・色・太さを変える。

    `RectElement` は外枠 (`bbox`) と描画する矩形 (`rect`) の 2 つを持ち、枠線ではこの 2 つが
    常に同じ値である (`_rpc_addBorder` が同じ `Rect` を両方へ入れる)。片方だけ書き換えると
    書き出しの見た目と、範囲削除の交差判定が食い違うので、必ず対で書き換える。
    """

    def __init__(
        self,
        el: RectElement,
        rect: Optional[Rect],
        color: Optional[str],
        width: Optional[float],
    ):
        self.label = "枠線の変更"
        self.pages: tuple = ()
        self.el = el
        self.new_rect = rect
        self.new_color = color
        self.new_width = width
        self.old_bbox = el.bbox
        self.old_rect = el.rect
        self.old_color = el.stroke
        self.old_width = el.stroke_width

    def redo(self) -> None:
        if self.new_rect is not None:
            self.el.bbox = self.new_rect
            self.el.rect = self.new_rect
        if self.new_color is not None:
            self.el.stroke = self.new_color
        if self.new_width is not None:
            self.el.stroke_width = self.new_width

    def undo(self) -> None:
        self.el.bbox = self.old_bbox
        self.el.rect = self.old_rect
        self.el.stroke = self.old_color
        self.el.stroke_width = self.old_width


_Change = Tuple[object, str, object, object]  # (対象, 属性名, 元の値, 新しい値)


def _plan_map(picked: Sequence[Element], by_id: dict, m: AxisMap) -> List[_Change]:
    """要素と、折返し置換の復元情報・削除済みの後続行を `m` で写す変更表を作る。

    移動 (`MoveCommand` / `TransferCommand` / `clone_for_paste`) と拡大縮小
    (`ScaleCommand`) が共有する。z は含めない (動かし方が呼び出し元ごとに違うため)。
    Path / Image の座標列が写せなければ ValueError を投げる (何も書き換えない)。
    """
    changes: List[_Change] = []
    done: set = set()
    rules = set() if m.sx == m.sy == 1.0 else _rule_ids(picked)
    for el in picked:
        if el.id in rules:
            _plan_rule(changes, el, m, done)
            continue
        _plan_element(changes, el, m, done)
        info = el.dict_revert if isinstance(el, TextElement) else None
        if info is None:
            continue
        _plan_revert(changes, info, m)
        for ex_id in info.extra_ids:
            ex = by_id.get(ex_id)
            if ex is not None:
                _plan_element(changes, ex, m, done)
    return changes


def _add(changes: List[_Change], obj, attr: str, new) -> None:
    changes.append((obj, attr, getattr(obj, attr), new))


def _plan_revert(changes: List[_Change], info: DictRevertInfo, m: AxisMap) -> None:
    """折返し置換の「戻す」先。後続行を持つのは横書きだけなので、行間は縦の比で写す。"""
    _add(changes, info, "bbox", m.rect(info.bbox))
    _add(changes, info, "origin_y", m.y(info.origin_y))
    if info.wrap_first_baseline is not None:
        _add(changes, info, "wrap_first_baseline", m.y(info.wrap_first_baseline))
    if info.line_pitch is not None:
        _add(changes, info, "line_pitch", info.line_pitch * m.sy)


def _plan_element(changes: List[_Change], el: Element, m: AxisMap, done: set) -> None:
    if el.id in done:
        return
    done.add(el.id)
    _add(changes, el, "bbox", m.rect(el.bbox))
    if isinstance(el, TextElement):
        _plan_text(changes, el, m)
    elif isinstance(el, LineElement):
        _add(changes, el, "x0", m.x(el.x0))
        _add(changes, el, "y0", m.y(el.y0))
        _add(changes, el, "x1", m.x(el.x1))
        _add(changes, el, "y1", m.y(el.y1))
    elif isinstance(el, RectElement):
        _add(changes, el, "rect", m.rect(el.rect))
    elif isinstance(el, PathElement):
        _add(changes, el, "d", map_path_d(el.d, m))
    elif isinstance(el, ImageElement):
        _add(changes, el, "rect", m.rect(el.rect))
        if el.clip_d:
            _add(changes, el, "clip_d", map_path_d(el.clip_d, m))
        if m.sx != m.sy:
            _add(changes, el, "stretched", True)


_STRETCH_EPS = 1e-9


def _plan_text(changes: List[_Change], el: TextElement, m: AxisMap) -> None:
    """文字の位置と大きさ。字の大きさ・行間は文字の縦の比で写し、残った横の比を伸び率に持つ。

    90/270 の向きの文字は、画面の横が文字の縦になる。
    """
    _add(changes, el, "origin_x", m.x(el.origin_x))
    _add(changes, el, "origin_y", m.y(el.origin_y))
    if el.wrap_first_baseline is not None:
        _add(changes, el, "wrap_first_baseline", m.y(el.wrap_first_baseline))
    along, across = (m.sy, m.sx) if el.rotation in (90, 270) else (m.sx, m.sy)
    if along != across:
        k = el.stretch_x * along / across
        # 伸ばして元へ戻したときに、計算の誤差で伸び率が残らないようにする
        _add(changes, el, "stretch_x", 1.0 if abs(k - 1.0) < _STRETCH_EPS else k)
    if across == 1.0:
        return
    _add(changes, el, "font_size", el.font_size * across)
    if el.line_pitch is not None:
        _add(changes, el, "line_pitch", el.line_pitch * across)
    ms = el.manual_style
    if ms is not None and ms.size is not None:
        new = dataclasses.replace(ms, size=ms.size * across)
        _add(changes, el, "manual_style", new)


# 罫線を細い塗り矩形で描く PDF がある。短辺がこの太さ (pt) 以下で、長辺が短辺のこの倍率以上の
# 塗りだけの矩形は罫線とみなし、線と同じく拡大縮小で太さを変えない (QR のセルは正方形なので
# 当たらない)。ただし同じ向きのものが狭い間隔で何本も並んでいれば、バーコードや帯を積んだ塗りの
# 一部とみなして普通に伸ばす (太さだけ残すと、間隔との比が変わって形が崩れる)。
# 画面のプレビュー (`scale-preview.js` の `findRules`) と同じ条件に保つ。
_RULE_MAX_THICKNESS = 2.0
_RULE_MIN_ASPECT = 4.0
_RULE_PACK_RANGE = 10.0  # この距離 (pt) の中に
_RULE_PACK_COUNT = 3  # ほかの細い矩形がこの本数以上あれば、並びの一部とみなす
_RULE_SCAN_MAX = 200  # 1 本ごとに見る近所の上限 (矩形の多いページで固まらないように)


def _is_thin_fill(el: Element) -> bool:
    if not isinstance(el, RectElement) or el.stroke not in (None, "none"):
        return False
    if el.fill in (None, "none"):
        return False
    short, long = sorted((el.rect.w, el.rect.h))
    return short <= _RULE_MAX_THICKNESS and long >= short * _RULE_MIN_ASPECT


def _rule_ids(picked: Sequence[Element]) -> set:
    """`picked` のうち、罫線とみなす塗り矩形の id。"""
    ids: set = set()
    thin = [e for e in picked if _is_thin_fill(e)]
    for vertical in (False, True):
        # (短辺方向の中心, 長辺の始まり, 長辺の終わり, id)
        spans = sorted(
            (r.x + r.w / 2, r.y, r.y1, e.id)
            if vertical
            else (r.y + r.h / 2, r.x, r.x1, e.id)
            for e in thin
            for r in (e.rect,)
            if (r.w < r.h) == vertical
        )
        ids.update(s[3] for i, s in enumerate(spans) if not _is_packed(spans, i))
    return ids


def _is_packed(spans: list, i: int) -> bool:
    """i 番目の近くに、長辺が半分以上重なる矩形が `_RULE_PACK_COUNT` 本以上並んでいるか。"""
    center, lo, hi, _id = spans[i]
    count = 0
    for step in (-1, 1):
        for n in range(1, _RULE_SCAN_MAX + 1):
            j = i + step * n
            if not 0 <= j < len(spans):
                break
            c, a, b, _other = spans[j]
            if abs(c - center) > _RULE_PACK_RANGE:
                break
            if min(hi, b) - max(lo, a) >= min(hi - lo, b - a) / 2:
                count += 1
                if count >= _RULE_PACK_COUNT:
                    return True
    return False


def pinned_axes(els: Sequence[Element], u: Rect) -> Tuple[bool, bool]:
    """罫線だけを選んだときの、伸ばせない軸 (横, 縦)。`u` は選んだ要素の箱の和。

    罫線は太さを変えずに中心だけを写すので、太さの向きへ伸ばすと位置だけがずれる。離れた罫線の
    組は間隔が伸びるので当てない。画面の `scale-preview.js` の `pinnedAxes` と同じ条件に保つ。
    """
    if min(u.w, u.h) > _RULE_MAX_THICKNESS:
        return False, False
    rules = _rule_ids(els)
    if any(e.id not in rules for e in els):
        return False, False
    vertical = {e.rect.w < e.rect.h for e in els}
    return (
        vertical == {True} and u.w <= _RULE_MAX_THICKNESS,
        vertical == {False} and u.h <= _RULE_MAX_THICKNESS,
    )


def _plan_rule(changes: List[_Change], el: RectElement, m: AxisMap, done: set) -> None:
    done.add(el.id)
    _add(changes, el, "bbox", _map_rule(el, el.bbox, m))
    _add(changes, el, "rect", _map_rule(el, el.rect, m))


def _map_rule(el: RectElement, r: Rect, m: AxisMap) -> Rect:
    """罫線とみなす矩形を、太さを変えずに中心だけ動かして写す。"""
    out = m.rect(r)
    if el.rect.w < el.rect.h:
        return Rect(out.x + (out.w - r.w) / 2, out.y, r.w, out.h)
    return Rect(out.x, out.y + (out.h - r.h) / 2, out.w, r.h)


def _apply(changes: List[_Change]) -> None:
    for obj, attr, _old, new in changes:
        setattr(obj, attr, new)


def _unapply(changes: List[_Change]) -> None:
    for obj, attr, old, _new in reversed(changes):
        setattr(obj, attr, old)


class MoveCommand:
    """選んだ要素を (dx, dy) だけ平行移動し、最前面へ上げる。

    座標そのものを書き換えるので、範囲削除・選択・辞書照合・書き出しは何も変えずに
    動いた先の位置を読む。折返し置換の「戻す」が原文の行を元の位置へ出さないよう、
    `dict_revert` の座標と、削除済みの後続行 (`extra_ids`) も同じ量だけ動かす。
    Path / Image の座標列は構築時に全部変換し、1 つでも動かせなければ ValueError を
    投げる (何も書き換えず、スタックにも積まれない)。
    """

    def __init__(self, page: Page, elements: List[Element], dx: float, dy: float):
        self.label = "移動"
        self.pages = (page,)
        picked = sorted(elements, key=lambda e: e.z)
        by_id = {e.id: e for e in page.elements}
        self._changes: List[_Change] = _plan_map(picked, by_id, AxisMap(tx=dx, ty=dy))
        top = max((e.z for e in page.elements), default=0)
        for i, el in enumerate(picked, start=1):
            _add(self._changes, el, "z", top + i)

    def redo(self) -> None:
        _apply(self._changes)

    def undo(self) -> None:
        _unapply(self._changes)


class ScaleCommand:
    """選んだ要素を、点 (ox, oy) を動かさずに横 sx 倍・縦 sy 倍にする。

    移動と同じく座標と字の大きさそのものを書き換える。線の太さと重なり順は変えない。
    """

    def __init__(
        self,
        page: Page,
        elements: List[Element],
        ox: float,
        oy: float,
        sx: float,
        sy: float,
    ):
        self.label = "拡大縮小"
        self.pages = (page,)
        by_id = {e.id: e for e in page.elements}
        self._changes = _plan_map(elements, by_id, AxisMap.scale_about(ox, oy, sx, sy))

    def redo(self) -> None:
        _apply(self._changes)

    def undo(self) -> None:
        _unapply(self._changes)


class ReflowCommand:
    """折り返した文字の箱を横 x0〜x1 に引き直し、字を伸ばさずに行を分け直す。

    2 つ以上の元の行を渡すと、先頭の 1 つにつないで後続行を隠す (`head` が残る要素)。先頭の
    `dict_revert` は写さないので、「戻す」では元の行が元の場所に戻る。
    """

    def __init__(self, page: Page, elements: Sequence[Element], x0: float, x1: float):
        if not can_reflow(elements):
            raise ValueError("この選択は行を分け直せません。")
        self.label = "行の分け直し"
        self.pages = (page,)
        self.head = elements[0]
        self.extras: List[Element] = []
        fields: dict = {}
        if len(elements) > 1:
            self.head, extras, fields = join_fields(elements)
            self.extras = list(extras)
        box = fields.get("bbox", self.head.bbox)
        fields.update(bbox=Rect(x0, box.y, x1 - x0, box.h), reflow=True)
        self._changes: List[_Change] = []
        for name, value in fields.items():
            _add(self._changes, self.head, name, value)
        for ex in self.extras:
            _add(self._changes, ex, "deleted", True)

    def redo(self) -> None:
        _apply(self._changes)

    def undo(self) -> None:
        _unapply(self._changes)


class TransferCommand:
    """要素を別のページへ移す (切り取り + 貼り付け)。(dx, dy) だけ動かし、dst の最前面へ置く。

    折返し置換の削除済み後続行 (`dict_revert.extra_ids`) も一緒に移す。置き去りにすると
    「戻す」が元のページの存在しない行を探してしまうため。undo は src の元の添字へ
    挿し戻すので、並び (描画順) も元どおりになる。
    """

    def __init__(
        self, src: Page, dst: Page, elements: List[Element], dx: float, dy: float
    ):
        self.label = "貼り付け"
        self.pages = (src, dst)
        self._src = src
        self._dst = dst
        picked = sorted(elements, key=lambda e: e.z)
        by_id = {e.id: e for e in src.elements}
        self._changes: List[_Change] = _plan_map(picked, by_id, AxisMap(tx=dx, ty=dy))
        # 移す集合 = 選んだ要素 + その後続行 (変更表に出た要素のうち重複を除いた順)
        moved: List[Element] = list(picked)
        for ex in (
            o
            for o, a, _o, _n in self._changes
            if a == "bbox" and isinstance(o, Element)
        ):
            if all(ex is not m for m in moved):
                moved.append(ex)
        self._moved = moved
        pos = {id(e): i for i, e in enumerate(src.elements)}
        self._src_index = sorted((pos[id(e)], e) for e in moved if id(e) in pos)
        top = max((e.z for e in dst.elements), default=0)
        # z は「親 → その後続行」の順に振る (後続行が貼り先の既存要素より下に残らないように)
        followers = {e.id: e for e in moved[len(picked) :]}
        order: List[Element] = []
        for el in picked:
            order.append(el)
            revert = getattr(el, "dict_revert", None)
            for fid in revert.extra_ids if revert else ():
                if fid in followers:
                    order.append(followers.pop(fid))
        order.extend(followers.values())
        for i, el in enumerate(order, start=1):
            _add(self._changes, el, "z", top + i)

    def redo(self) -> None:
        gone = {id(e) for e in self._moved}
        self._src.elements[:] = [e for e in self._src.elements if id(e) not in gone]
        self._dst.elements.extend(self._moved)
        _apply(self._changes)

    def undo(self) -> None:
        gone = {id(e) for e in self._moved}
        self._dst.elements[:] = [e for e in self._dst.elements if id(e) not in gone]
        for i, e in self._src_index:  # 添字の昇順に挿すと元の位置へ戻る
            self._src.elements.insert(i, e)
        _unapply(self._changes)


class PasteCopyCommand:
    """複製した要素 (`clone_for_paste` の結果) を dst の末尾へ足す。undo で取り除く。"""

    def __init__(self, dst: Page, clones: List[Element]):
        self.label = "貼り付け"
        self.pages = (dst,)
        self._dst = dst
        self._clones = list(clones)

    def redo(self) -> None:
        self._dst.elements.extend(self._clones)

    def undo(self) -> None:
        gone = {id(e) for e in self._clones}
        self._dst.elements[:] = [e for e in self._dst.elements if id(e) not in gone]


def clone_for_paste(
    snapshot: Sequence[Element],
    dx: float,
    dy: float,
    top_z: int,
) -> List[Element]:
    """要素を複製して (dx, dy) 動かし、z を ``top_z + 1`` から元の順で振り直す。

    ``dataclasses.replace`` は id を引き継ぐので使わず、id を除いたフィールドで作り直して
    新しい id を振る。折返し置換の復元情報 (`dict_revert`) は複製元の後続行を指すので
    持たせない。``snapshot`` は書き換えない。
    """
    clones: List[Element] = []
    for el in sorted(snapshot, key=lambda e: e.z):
        src = copy.deepcopy(el)
        fields = {
            f.name: getattr(src, f.name)
            for f in dataclasses.fields(src)
            if f.init and f.name != "id"
        }
        clone = type(src)(**fields)
        if isinstance(clone, TextElement):
            clone.dict_revert = None
        clones.append(clone)
    _apply(_plan_map(clones, {}, AxisMap(tx=dx, ty=dy)))
    for i, clone in enumerate(clones, start=1):
        clone.z = top_z + i
    return clones


def fit_move(u: Rect, pg: Page, dx: float, dy: float) -> Tuple[float, float]:
    """``u`` を (dx, dy) 動かした先がページ内に収まるよう補正した移動量を返す。

    ページより大きいときは左上へ寄せる。
    """
    x = min(max(u.x + dx, 0.0), max(0.0, pg.width_pt - u.w))
    y = min(max(u.y + dy, 0.0), max(0.0, pg.height_pt - u.h))
    return x - u.x, y - u.y
