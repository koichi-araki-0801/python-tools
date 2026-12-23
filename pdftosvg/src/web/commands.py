"""編集操作のコマンド群。モデル (Page/Element) を直接更新する。

:class:`web.undo_stack.UndoStack` が push のときに ``redo()`` を実行し、``undo()`` /
``redo()`` で戻す・やり直す。
"""

from __future__ import annotations

import copy
import dataclasses
from typing import List, Optional, Sequence, Tuple

from model.document import Page
from model.elements import (
    DictMatch,
    DictRevertInfo,
    Element,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    cover_origin,
    revert_info_of,
)
from model.geometry_ops import AxisMap, map_path_d

# 書き換えの 1 件: (対象, 項目名, 前の値, 後の値)
_Change = Tuple[object, str, object, object]


class ChangeCommand:
    """値の書き換えだけでできている操作の土台。

    作るときに `_set` で「どの項目を何にするか」を並べておけば、やり直しと取り消しはここが
    まとめて行う。操作を足すときや、要素に項目を足すときに、取り消しの処理を別に書かなくてよい。
    `pages` は、取り消したときに画面が「ページ n の操作を取り消しました」と知らせるページ。
    """

    def __init__(self, *pages: Page):
        self.pages: tuple = pages
        self._changes: List[_Change] = []

    def _set(self, obj: object, **values) -> None:
        for name, value in values.items():
            self._changes.append((obj, name, getattr(obj, name), value))

    def redo(self) -> None:
        _apply(self._changes)

    def undo(self) -> None:
        for obj, name, before, _after in reversed(self._changes):
            setattr(obj, name, before)


def _apply(changes: List[_Change]) -> None:
    for obj, name, _before, after in changes:
        setattr(obj, name, after)


class DeleteCommand(ChangeCommand):
    """要素を消す (リストには残し、``deleted`` を立てる)。"""

    def __init__(self, elements: Sequence[Element]):
        super().__init__()
        for el in elements:
            self._set(el, deleted=True)


class RestoreCommand(ChangeCommand):
    """消した要素を再び出す。一覧の行ごとの「戻す」が使い、指定した要素だけを対象にする。"""

    def __init__(self, elements: Sequence[Element]):
        super().__init__()
        for el in elements:
            self._set(el, deleted=False)


class AddElementCommand:
    """要素を 1 つページに追加する (枠線など)。取り消しはリストに残したまま ``deleted`` を立てる。"""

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


class ReplaceTextCommand(ChangeCommand):
    """辞書の語に置き換える。

    折り返した行をまとめて置き換えるときは、後続行 `extras` を隠し、先頭の行に `layout`
    (`dictionary/apply.py` の `wrap_fields`) を書いて全行の範囲へ据え直す。
    """

    def __init__(
        self,
        el: TextElement,
        match: DictMatch,
        extras: Sequence[TextElement] = (),
        layout: Optional[dict] = None,
    ):
        super().__init__()
        self._set(el, text=match.target, dict_match=match, **(layout or {}))
        # 既に復元情報があるなら上書きしない。A→B→C と辞書が連鎖したとき、上書きすると
        # 「戻す」の行き先が途中の B になり、原文 A にも、隠した後続行にも戻れなくなる。
        if el.dict_revert is None:
            self._set(el, dict_revert=revert_info_of(el, extras))
        for ex in extras:
            self._set(ex, deleted=True)


class RevertDictMatchCommand(ChangeCommand):
    """1 か所だけ、置き換える前 (行をつないだ文字なら、つなぐ前) へ戻す。

    戻す先は要素の `dict_revert`。`extras` は一緒に隠していた後続行で、再び表示する。
    """

    def __init__(self, el: TextElement, extras: Sequence[TextElement]):
        super().__init__()
        if el.dict_revert is None:
            raise ValueError("dict_revert が無い要素は戻せない")
        self._set(el, dict_match=None, dict_revert=None, **el.dict_revert.values())
        for ex in extras:
            self._set(ex, deleted=False)


class EditTextCommand(ChangeCommand):
    """文字の文言と、手で決めた値 (書体・大きさ・太さ・背景の四角) を変える。

    「このページの同じ文字に適用」も 1 つのコマンドにまとめ、Undo 1 回で全部戻す。`edits` は
    (要素, 書く項目) の列で、値は呼び手 (`_rpc_editText`) が要素ごとに求める。
    """

    def __init__(self, page: Page, edits: Sequence[Tuple[TextElement, dict]]):
        super().__init__(page)
        for el, values in edits:
            self._set(el, **values)


class UpdateCoverCommand(ChangeCommand):
    """「文字追加」で置いた文字の範囲・文言を変える。

    ``rect`` を渡すと、箱とベースライン原点 (`cover_origin`) を据え直し、拡大縮小で付いた伸び率を
    1 に戻す (字の大きさだけ作り直して横の伸びが残らないように)。四角と文字の色は、書き出すときに
    新しい箱の下から採り直すので、ここでは持たない。
    """

    def __init__(
        self, el: TextElement, rect: Optional[Rect], text: Optional[str], size: float
    ):
        super().__init__()
        self._set(el, font_size=size)
        if rect is not None:
            x, y = cover_origin(rect, el.rotation)
            self._set(el, bbox=rect, origin_x=x, origin_y=y, stretch_x=1.0)
        if text is not None:
            match = DictMatch(source="", target=text)
            self._set(el, text=text, original_text=text, dict_match=match)


class UpdateBorderCommand(ChangeCommand):
    """利用者が置いた枠線の位置・大きさ・色・太さを変える。None の項目は変えない。

    枠線は外枠 (`bbox`) と描く矩形 (`rect`) が常に同じ値なので、必ず対で書き換える
    (片方だけだと、見た目と範囲削除の判定が食い違う)。
    """

    def __init__(
        self,
        el: RectElement,
        rect: Optional[Rect],
        color: Optional[str],
        width: Optional[float],
    ):
        super().__init__()
        if rect is not None:
            self._set(el, bbox=rect, rect=rect)
        if color is not None:
            self._set(el, stroke=color)
        if width is not None:
            self._set(el, stroke_width=width)


def _plan_map(
    picked: Sequence[Element], page_elements: Sequence[Element], m: AxisMap
) -> List[_Change]:
    """要素と、折返し置換の復元情報・削除済みの後続行を `m` で写す変更表を作る。

    移動 (`MoveCommand` / `TransferCommand` / `clone_for_paste`) と拡大縮小
    (`ScaleCommand`) が共有する。z は含めない (動かし方が呼び出し元ごとに違うため)。
    Path / Image の座標列が写せなければ ValueError を投げる (何も書き換えない)。
    """
    changes: List[_Change] = []
    by_id = {e.id: e for e in page_elements}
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
    if el.reflow_size is not None:
        _add(changes, el, "reflow_size", el.reflow_size * across)
    if el.line_pitch is not None:
        _add(changes, el, "line_pitch", el.line_pitch * across)
    for owner in (
        el,
        el.dict_revert,
    ):  # 「戻す」で書き戻す控えの大きさも、同じ比で変える
        ms = owner.manual_style if owner is not None else None
        if ms is not None and ms.size is not None:
            new = dataclasses.replace(ms, size=ms.size * across)
            _add(changes, owner, "manual_style", new)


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


class MoveCommand(ChangeCommand):
    """選んだ要素を (dx, dy) だけ平行移動し、最前面へ上げる。

    座標そのものを書き換えるので、範囲削除・選択・辞書照合・書き出しは何も変えずに
    動いた先の位置を読む。折返し置換の「戻す」が原文の行を元の位置へ出さないよう、
    `dict_revert` の座標と、隠した後続行 (`extra_ids`) も同じ量だけ動かす。
    1 つでも動かせない要素があれば ValueError を投げる (何も書き換えない)。
    """

    def __init__(self, page: Page, elements: Sequence[Element], dx: float, dy: float):
        super().__init__(page)
        picked = sorted(elements, key=lambda e: e.z)
        self._changes = _plan_map(picked, page.elements, AxisMap(tx=dx, ty=dy))
        top = max((e.z for e in page.elements), default=0)
        for i, el in enumerate(picked, start=1):
            self._set(el, z=top + i)


class ScaleCommand(ChangeCommand):
    """選んだ要素を、点 (ox, oy) を動かさずに横 sx 倍・縦 sy 倍にする。

    移動と同じく座標と字の大きさそのものを書き換える。線の太さと重なり順は変えない。
    """

    def __init__(
        self,
        page: Page,
        elements: Sequence[Element],
        ox: float,
        oy: float,
        sx: float,
        sy: float,
    ):
        super().__init__(page)
        m = AxisMap.scale_about(ox, oy, sx, sy)
        self._changes = _plan_map(elements, page.elements, m)


class TransferCommand(ChangeCommand):
    """要素を別のページへ移す (切り取り + 貼り付け)。(dx, dy) だけ動かし、dst の最前面へ置く。

    折返し置換の削除済み後続行 (`dict_revert.extra_ids`) も一緒に移す。置き去りにすると
    「戻す」が元のページの存在しない行を探してしまうため。undo は src の元の添字へ
    挿し戻すので、並び (描画順) も元どおりになる。
    """

    def __init__(
        self, src: Page, dst: Page, elements: List[Element], dx: float, dy: float
    ):
        super().__init__(src, dst)
        self._src = src
        self._dst = dst
        picked = sorted(elements, key=lambda e: e.z)
        self._changes = _plan_map(picked, src.elements, AxisMap(tx=dx, ty=dy))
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
            self._set(el, z=top + i)

    def redo(self) -> None:
        gone = {id(e) for e in self._moved}
        self._src.elements[:] = [e for e in self._src.elements if id(e) not in gone]
        self._dst.elements.extend(self._moved)
        super().redo()

    def undo(self) -> None:
        gone = {id(e) for e in self._moved}
        self._dst.elements[:] = [e for e in self._dst.elements if id(e) not in gone]
        for i, e in self._src_index:  # 添字の昇順に挿すと元の位置へ戻る
            self._src.elements.insert(i, e)
        super().undo()


class PasteCopyCommand:
    """複製した要素 (`clone_for_paste` の結果) を dst の末尾へ足す。undo で取り除く。"""

    def __init__(self, dst: Page, clones: List[Element]):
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
    _apply(_plan_map(clones, (), AxisMap(tx=dx, ty=dy)))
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
