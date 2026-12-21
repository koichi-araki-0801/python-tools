"""手で編集した文字の「描く値」(書体・大きさ・太さ) を決める純関数。

SVG / PDF の書き出しと編集 UI が同じ値を見るよう、ここに集める。
"""

from __future__ import annotations

from typing import Optional

from model.elements import TextElement
from model.fonts import edit_font


def draw_family(el: TextElement) -> str:
    ms = el.manual_style
    if ms is not None and ms.family is not None:
        return ms.family
    return el.font_family


# 太字の無い書体で描くときの太さ (PDF に太字の書体ファイルが無く、SVG だけ擬似太字になるのを防ぐ)
_REGULAR_WEIGHT = 400


def draw_weight(el: TextElement) -> int:
    """描く太さ。手の書体が太字の無い書体なら 400 に抑える (手の値は書き換えないので、
    太字のある書体へ戻せば元の太さに戻る)。「元のまま」は元の PDF の見た目なので抑えない。"""
    ms = el.manual_style
    weight = ms.weight if ms is not None and ms.weight is not None else el.weight
    if ms is None or ms.family is None:
        return weight
    f = edit_font(ms.family)
    if f is not None and not f.has_bold:
        return min(weight, _REGULAR_WEIGHT)
    return weight


def fixed_size(el: TextElement) -> Optional[float]:
    """手で固定した大きさ。自動なら None。"""
    ms = el.manual_style
    return ms.size if ms is not None else None


def draw_size(el: TextElement) -> float:
    size = fixed_size(el)
    return size if size is not None else el.font_size


def draw_pitch(el: TextElement) -> Optional[float]:
    """折返し各行の間隔。大きさを固定したときは字の大きさに比例させる。"""
    if el.line_pitch is None:
        return None
    size = fixed_size(el)
    if size is None or el.font_size <= 0:
        return el.line_pitch
    return el.line_pitch * size / el.font_size


def is_hand_edited(el: TextElement) -> bool:
    return el.manual_style is not None


def is_drawn_edited(el: TextElement) -> bool:
    """書き出しで「編集済み」の描き方をするか (文言が変わった、または手の値がある)。"""
    return el.text != el.original_text or is_hand_edited(el)


def is_edit_target(el: TextElement) -> bool:
    """「文字の編集」の対象か (未削除の、辞書置換した文字か上書き)。"""
    return not el.deleted and (el.manual_cover or el.dict_match is not None)


def allows_bold(el: TextElement, family: Optional[str]) -> bool:
    """太字を選べるか。表に無い書体 (元の PDF 由来) は可とする。"""
    if family is None:
        ms = el.manual_style
        family = ms.family if ms is not None and ms.family else el.font_family
    f = edit_font(family)
    return True if f is None else f.has_bold
