"""PDF から取り出した画像を、ブラウザと Office が表示できる形にする。

PyMuPDF は、透過の情報 (マスク) を画像とは別のバイト列で返す。画像だけを使うと、透明な部分が
黒い四角になって下の図形を隠す。また JPEG 2000 や TIFF は、SVG に埋め込んでも表示されない。
"""

from __future__ import annotations

import functools
import io
import logging
from typing import Optional, Tuple

from PIL import Image

_log = logging.getLogger("pdftosvg")

# そのまま SVG に埋め込める形式 (PyMuPDF の呼び名)
_SHOWN_AS_IS = frozenset({"png", "jpeg", "jpg", "gif", "webp", "bmp"})


def needs_conversion(ext: str, mask: Optional[bytes]) -> bool:
    return mask is not None or ext.lower() not in _SHOWN_AS_IS


def converted_size(size: Tuple[int, int], mask: Optional[bytes]) -> Tuple[int, int]:
    """変換した後の寸法。マスクと画像は寸法が違うことがあり、縦横それぞれ大きい方に合わせる
    (粗い色の画像に細かいマスクを掛けて、文字の形を抜く PDF がある)。"""
    if mask is None:
        return size
    try:
        with Image.open(io.BytesIO(mask)) as im:  # 寸法はヘッダだけで分かる
            return max(size[0], im.width), max(size[1], im.height)
    except Exception:  # noqa: BLE001 - 壊れたマスクは `displayable` が知らせる
        return size


@functools.lru_cache(
    maxsize=4
)  # 同じロゴが何ページにも出る。大きな写真を溜めないよう少なくする
def displayable(
    data: bytes, ext: str, mask: Optional[bytes]
) -> Optional[Tuple[bytes, str]]:
    """表示できる形にした (バイト列, 形式)。読めない画像は `None`。

    透過する画像は PNG にする。マスクの全面が不透明なら元の形式のまま返す (写真を PNG にすると
    数倍に膨らむ)。画素数の上限は呼び出し側が見る。
    """
    try:
        alpha = _alpha(mask)
        if not needs_conversion(ext, mask if alpha else None):
            return data, ext
        with Image.open(io.BytesIO(data)) as im:
            if im.mode.startswith("I"):
                return None  # 16 ビットは、8 ビットへ変えると明るい所が白く飛ぶ
            if alpha is not None:
                # パレットのまま透過を付けると PNG に書けない
                size = converted_size(im.size, mask)
                im = im.convert("L" if im.mode in ("1", "L") else "RGB")
                im = im.resize(size, Image.Resampling.BILINEAR)
                im.putalpha(alpha.resize(size, Image.Resampling.BILINEAR))
            elif im.mode == "CMYK":
                im = im.convert("RGB")
            out = io.BytesIO()
            im.save(out, format="PNG")
            return out.getvalue(), "png"
    except Exception:  # noqa: BLE001 - 壊れた画像 1 枚でページ全体を止めない
        _log.warning("画像 (%s) を変換できませんでした", ext, exc_info=True)
        return None


@functools.lru_cache(maxsize=4)  # `displayable` と同じ理由
def painted_mask(data: bytes, rgba: Tuple[int, int, int, int]) -> Optional[bytes]:
    """1 ビットのマスク (`/ImageMask`) の画像を、塗る所だけ `rgba` の色にした PNG にする。

    マスクは色を持たず、描くときの塗りの色で塗る。PyMuPDF は塗る所を白 (255)、塗らない所を黒で
    返す (`Decode` は反映済み) ので、明るさをそのまま不透明度にする。読めなければ `None`。
    """
    try:
        with Image.open(io.BytesIO(data)) as im:
            alpha = im.convert("L")
        if rgba[3] < 255:
            alpha = alpha.point(lambda v: v * rgba[3] // 255)
        painted = Image.new("RGB", alpha.size, rgba[:3])
        painted.putalpha(alpha)
        out = io.BytesIO()
        painted.save(out, format="PNG")
        return out.getvalue()
    except Exception:  # noqa: BLE001 - 壊れた画像 1 枚でページ全体を止めない
        _log.warning("マスクの画像を変換できませんでした", exc_info=True)
        return None


def _alpha(mask: Optional[bytes]) -> Optional[Image.Image]:
    """マスクを 8 ビットの透過情報 (255 = 不透明) にする。全面が不透明なら `None`。"""
    if mask is None:
        return None
    with Image.open(io.BytesIO(mask)) as im:
        alpha = im.convert("L")
    return None if alpha.getextrema()[0] == 255 else alpha
