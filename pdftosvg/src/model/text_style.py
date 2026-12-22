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
    """書き出しで「編集済み」の描き方をするか (文言が変わった、または手の値がある)。

    置換していない元の文字は、書体や太さだけを変えたなら未編集の描き方のままにする (原点と
    幅が元のまま残るので、右揃えの数字や行の途中の文字が隣へずれない)。行を分け直した文字は、
    文言が同じでも行を組み直して描く。
    """
    if el.reflow or el.text != el.original_text:
        return True
    if is_raw_text(el):
        return fixed_size(el) is not None
    return is_hand_edited(el)


def is_raw_text(el: TextElement) -> bool:
    """PDF に元からある、辞書で置換していない文字か。"""
    return not el.manual_cover and el.dict_match is None


def is_raw_edited(el: TextElement) -> bool:
    """手で直した元の文字か (一覧・件数・「元の文字に戻す」の対象)。"""
    if not is_raw_text(el):
        return False
    return (
        el.text != el.original_text
        or is_hand_edited(el)
        or el.cover_box is not None
        or is_joined_raw(el)
    )


def is_joined_raw(el: TextElement) -> bool:
    """元の文字の複数行を 1 つにつないだものか (つなぐ前の行へ戻せるもの)。"""
    return is_raw_text(el) and el.dict_revert is not None


def is_hand_worded(el: TextElement) -> bool:
    """辞書の照合から外す文字か。利用者が文言を決めたものと、置換後に手で直したもの。

    書体や太さだけを変えた元の文字は外さない (辞書の候補から黙って消えないように)。
    """
    if is_raw_text(el):
        return el.text != el.original_text
    return is_hand_edited(el)


def is_edit_target(el: TextElement) -> bool:
    """文言や書体を手で直せる文字か。

    置換していない透明な OCR 文字は除く (見えている字は画像なので、文字だけ直しても
    変わらない)。
    """
    return not el.deleted and not (el.invisible and el.dict_match is None)


def has_cover_box(el: TextElement) -> bool:
    """文字の後ろに背景色の四角を描くか。"""
    if el.cover_box is not None:
        return el.cover_box
    return el.invisible and el.dict_match is not None


def is_cover_box_locked(el: TextElement) -> bool:
    """四角を外せない文字か (画像の字の上に描く置換。外すと画像の字と二重に見える)。"""
    return el.invisible and not el.manual_cover


def allows_bold(el: TextElement, family: Optional[str]) -> bool:
    """太字を選べるか。表に無い書体 (元の PDF 由来) は可とする。"""
    if family is None:
        ms = el.manual_style
        family = ms.family if ms is not None and ms.family else el.font_family
    f = edit_font(family)
    return True if f is None else f.has_bold
