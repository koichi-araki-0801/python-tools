"""90 度の回転: ページを中身ごと回す (`RotatePageCommand`) か、選んだ要素だけを回す (`RotateCommand`)。

どちらもモデルの座標と文字・画像の向きを書き換える。表示や書き出しは、書き換えた座標を読むだけで
よい。1 回で時計回りに 90 度だけ回し、180 度と左回りは繰り返して作る。
"""

from __future__ import annotations

from typing import Optional, Sequence

from model.document import Page
from model.elements import (
    Element,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from model.geometry_ops import QuarterTurn

from web.commands import ChangeCommand, fit_move

_FIT_SLACK_PT = 0.5  # 紙と同じ長さの罫線を、計算の誤差で断らないための余裕


class RotateCommand(ChangeCommand):
    """要素を `q` で回す。隠した後続行と、「戻す」で書き戻す控えも一緒に回す。"""

    def __init__(self, page: Page, elements: Sequence[Element], q: QuarterTurn):
        super().__init__(page)
        by_id = {e.id: e for e in page.elements}
        targets = {e.id: e for e in elements}
        for el in elements:
            info = el.dict_revert if isinstance(el, TextElement) else None
            if info is not None:
                x, y = q.point(info.origin_x, info.origin_y)
                self._set(info, bbox=q.rect(info.bbox), origin_x=x, origin_y=y)
                hidden = (by_id[i] for i in info.extra_ids if i in by_id)
                targets.update((e.id, e) for e in hidden)
        for el in targets.values():
            self._turn(el, q)

    def _turn(self, el: Element, q: QuarterTurn) -> None:
        self._set(el, bbox=q.rect(el.bbox))
        if isinstance(el, TextElement):
            x, y = q.point(el.origin_x, el.origin_y)
            turned = (el.rotation + 90) % 360
            self._set(el, origin_x=x, origin_y=y, rotation=turned)
        elif isinstance(el, LineElement):
            (x0, y0), (x1, y1) = q.point(el.x0, el.y0), q.point(el.x1, el.y1)
            self._set(el, x0=x0, y0=y0, x1=x1, y1=y1)
        elif isinstance(el, RectElement):
            self._set(el, rect=q.rect(el.rect))
        elif isinstance(el, PathElement):
            self._set(el, d=q.path_d(el.d))
        elif isinstance(el, ImageElement):
            a, b, c, d = el.orient
            self._set(el, rect=q.rect(el.rect), orient=(-b, a, -d, c))
            self._set(el, clip_d=q.path_d(el.clip_d))


class RotatePageCommand(RotateCommand):
    """ページを中身ごと回し、紙の縦と横を入れ替える。消した要素も、後で戻せるように回す。"""

    def __init__(self, page: Page):
        super().__init__(page, page.elements, QuarterTurn(page.height_pt, 0.0))
        self._set(page, width_pt=page.height_pt, height_pt=page.width_pt)
        self._set(page, turn=(page.turn + 90) % 360)


def picked_turn(page: Page, box: Rect) -> Optional[QuarterTurn]:
    """箱 `box` を真ん中で回し、紙からはみ出す分を中へ寄せる回し方。紙に収まらなければ `None`。"""
    if box.h > page.width_pt + _FIT_SLACK_PT or box.w > page.height_pt + _FIT_SLACK_PT:
        return None
    cx, cy = box.x + box.w / 2, box.y + box.h / 2
    turned = Rect(cx - box.h / 2, cy - box.w / 2, box.h, box.w)
    dx, dy = fit_move(turned, page, 0.0, 0.0)
    return QuarterTurn(cx + cy + dx, cy - cx + dy)
