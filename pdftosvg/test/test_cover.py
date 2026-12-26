"""文字を隠す矩形の色と、その上の文字の色を画像から決める (`export/cover.py`)。

いちばん多い色を背景、次に多い色を文字の色にする。色を採れないときは白と黒にする。
"""

import math

import pytest
from export import cover
from export.grayscale import to_gray_image
from model.elements import Rect
from model.geometry_ops import path_contains
from PIL import Image

from .builders import png

_BOX = Rect(0, 0, 8, 8)
_DARK = (10, 20, 30)
_FALLBACK = cover.CoverColors("#ffffff", "#000000", True)


def _image(w, h, color, mark_box=None, mark=(0, 0, 0), mode="RGB") -> Image.Image:
    """1 色の画像。`mark_box` (左, 上, 右, 下) の中だけを `mark` の色にする。"""
    im = Image.new(mode, (w, h), color)
    if mark_box:
        im.paste(mark, mark_box)
    return im


@pytest.mark.parametrize(
    "image, box, background, foreground",
    [
        (_image(8, 8, (200, 220, 240), (3, 5, 8, 6)), _BOX, "#c8dcf0", "#000000"),
        # 色が 1 つなら、文字は明るさで黒か白にする
        (_image(8, 8, (255, 255, 255)), _BOX, "#ffffff", "#000000"),
        (_image(8, 8, (240, 240, 240)), _BOX, "#f0f0f0", "#000000"),
        (_image(8, 8, (20, 30, 40)), _BOX, "#141e28", "#ffffff"),
        # 2 番目の色が背景に近ければ、文字の色に使わない
        (
            _image(8, 8, (200, 200, 200), (0, 2, 4, 3), (215, 215, 215)),
            _BOX,
            "#c8c8c8",
            "#000000",
        ),
        # 同じ数なら、値の小さい色を背景にする
        (_image(8, 8, (255, 255, 255), (0, 0, 4, 8)), _BOX, "#000000", "#ffffff"),
        # 箱が画像からはみ出していれば、内側だけを見る (最後は 1 画素)
        (_image(8, 8, _DARK), Rect(4, 0, 8, 8), "#0a141e", "#ffffff"),
        (_image(8, 8, _DARK), Rect(7, 7, 8, 8), "#0a141e", "#ffffff"),
        # 16 画素の画像を 8pt に貼ったときは、箱を 2 倍して画素を見る
        (
            _image(16, 16, (255, 255, 255), (8, 0, 16, 16)),
            Rect(0, 0, 4, 8),
            "#ffffff",
            "#000000",
        ),
        (
            _image(16, 16, (255, 255, 255), (8, 0, 16, 16)),
            Rect(4, 0, 4, 8),
            "#000000",
            "#ffffff",
        ),
    ],
)
def test_sample_colors(image, box, background, foreground):
    got = cover.sample_colors(image, _BOX, box)
    assert got == cover.CoverColors(background, foreground, False)


@pytest.mark.parametrize(
    "image_box, box",
    [
        (_BOX, Rect(50, 50, 4, 4)),  # 画像の外
        (Rect(0, 0, math.inf, 8), _BOX),
        (Rect(0, 0, 8, math.inf), _BOX),
        (Rect(0, 0, math.nan, 8), _BOX),
        (Rect(math.nan, 0, 8, 8), _BOX),
        (_BOX, Rect(0, 0, math.inf, 4)),
        (_BOX, Rect(0, 0, 4, math.nan)),
        (_BOX, Rect(math.inf, math.inf, 4, 4)),
    ],
)
def test_unusable_box_falls_back_to_black_on_white(image_box, box):
    assert cover.sample_colors(_image(8, 8, _DARK), image_box, box) == _FALLBACK
    assert cover.sample_colors(None, _BOX, _BOX) == _FALLBACK


def test_sample_colors_follows_the_image_orientation():
    # 上半分が赤・下半分が青の画像を、時計回りに 90 度回して貼る。赤は表示上の右に来る。
    im = _image(20, 20, (0, 0, 255), (0, 0, 20, 10), (255, 0, 0))
    orient = (0, 1, -1, 0)
    whole = Rect(0, 0, 20, 20)
    right = cover.sample_colors(im, whole, Rect(12, 2, 6, 16), orient)
    left = cover.sample_colors(im, whole, Rect(2, 2, 6, 16), orient)
    assert (right.background, left.background) == ("#ff0000", "#0000ff")


def test_decode_image_rejects_broken_and_oversized(monkeypatch):
    im = cover.decode_image(png(_image(4, 4, (1, 2, 3))))
    assert (im.mode, im.size) == ("RGB", (4, 4))
    assert cover.decode_image(b"\x89PNG broken") is None
    monkeypatch.setattr(cover, "MAX_GRAY_IMAGE_PIXELS", 8)
    assert cover.decode_image(png(_image(4, 4, (0, 0, 0)))) is None


def _see_through(color) -> bytes:
    """左上の 2x2 だけが不透明な、8x8 の画像。"""
    im = _image(8, 8, (*color, 0), (0, 0, 2, 2), (*color, 255), mode="RGBA")
    return png(im)


def _see_through_palette() -> bytes:
    im = Image.new("P", (8, 8), 0)
    im.putpalette([255, 0, 0] + [0, 0, 0] * 255)
    im.info["transparency"] = 0
    im.paste(1, (0, 0, 2, 2))
    return png(im)


@pytest.mark.parametrize(
    "data",
    [
        _see_through((0, 0, 0)),
        _see_through_palette(),
        to_gray_image(_see_through((200, 30, 30)), "png")[
            0
        ],  # グレーの書き出しで通る形
    ],
    ids=["RGBA", "palette", "LA"],
)
def test_transparent_pixels_become_white(data):
    """透明な画素を元の値のまま数えると、黒い矩形で隠してしまう。"""
    im = cover.decode_image(data)
    assert im.mode == "RGB"
    assert im.getpixel((7, 7)) == (255, 255, 255)
    assert im.getpixel((0, 0)) != (255, 255, 255)
    assert cover.sample_colors(im, _BOX, _BOX).background == "#ffffff"


@pytest.mark.parametrize("even_odd, inside", [(False, True), (True, False)])
def test_hole_of_an_even_odd_path(even_odd, inside):
    """穴の中の点は、塗りの上とみなさない (四角の色を、穴の下にあるものから採る)。"""
    ring = "M0,0 H30 V30 H0 Z M10,10 H20 V20 H10 Z"
    assert path_contains(ring, 15, 15, even_odd=even_odd) == inside
    assert path_contains(ring, 5, 5, even_odd=even_odd)
