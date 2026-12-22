"""色と画像を灰色にする (`export/grayscale.py`)。

SVG のフィルタは使わない。Office がフィルタを無視してカラーのまま貼り付き、ブラウザの印刷が
文字を画像にしてしまうため。
"""

import io

import pytest
from export import grayscale
from export.grayscale import to_gray_color, to_gray_image
from PIL import Image

from .builders import png


@pytest.mark.parametrize(
    "color, expected",
    [
        # (R*19595 + G*38470 + B*7471 + 0x8000) >> 16。Pillow が画像に使う式と同じ
        ("#ff0000", "#4c4c4c"),
        ("#00ff00", "#969696"),
        ("#0000ff", "#1d1d1d"),
        ("#ffffff", "#ffffff"),
        ("#000000", "#000000"),
        # 短い書き方・半透明・色の名前
        ("#f00", "#4c4c4c"),
        ("#f008", "#4c4c4c88"),
        ("#ff000080", "#4c4c4c80"),
        ("red", "#4c4c4c"),
        ("White", "#ffffff"),
        ("none", "none"),
        ("currentColor", "currentColor"),
        (None, None),
        # R・G・B の差が 6 までは灰色とみなして変えない
        ("#808184", "#808184"),
        ("#808086", "#808086"),
        ("#808088", "#818181"),
        # 三井住友トラスト・アセットマネジメントの配色は、公式のモノクロ版の色へ替える
        # (同じ図のカラー版とモノクロ版を突き合わせた対応。輝度の式では再現できない)
        ("#009eb4", "#939598"),
        ("#009EB4", "#939598"),
        ("#009eb480", "#93959880"),
        ("#3e8d60", "#939598"),
        ("#f15b66", "#231f20"),
        ("#09b26a", "#4d4d4f"),
        ("#faa619", "#6d6e71"),
        ("#b75669", "#808285"),
        ("#bc9632", "#a7a9ac"),
        # モノクロ版の色は変えない
        ("#231f20", "#231f20"),
        ("#4d4d4f", "#4d4d4f"),
        ("#6d6e71", "#6d6e71"),
        ("#808285", "#808285"),
        ("#939598", "#939598"),
        ("#a7a9ac", "#a7a9ac"),
        ("#dcddde", "#dcddde"),
    ],
)
def test_to_gray_color(color, expected):
    assert to_gray_color(color) == expected


@pytest.mark.parametrize("color", ["rgb(0,0,0)", '#000"/><script>'])
def test_rejects_what_sanitize_color_rejects(color):
    with pytest.raises(ValueError):
        to_gray_color(color)


def _image(mode, color, size=(2, 2)) -> bytes:
    return png(Image.new(mode, size, color))


def _gray_pixel(data) -> tuple:
    """灰色にした画像の (モード, 左上の画素)。"""
    gray, ext = to_gray_image(data, "png")
    assert ext == "png"
    with Image.open(io.BytesIO(gray)) as im:
        return im.mode, im.getpixel((0, 0))


@pytest.mark.parametrize(
    "rgb", [(255, 0, 0), (0, 255, 0), (0, 0, 255), (51, 51, 204), (200, 100, 30)]
)
def test_color_image_is_brightened(rgb):
    """画像は、色と同じ輝度の式に明るさの補正を掛ける (公式のモノクロ版に近づける)。"""
    luma = int(to_gray_color("#%02x%02x%02x" % rgb)[1:3], 16)
    assert _gray_pixel(_image("RGB", rgb)) == ("L", grayscale.tone_curve(luma))
    assert grayscale.tone_curve(luma) > luma


def test_tone_curve_keeps_endpoints():
    assert (grayscale.tone_curve(0), grayscale.tone_curve(255)) == (0, 255)


@pytest.mark.parametrize(
    "mode, color, expected",
    [
        ("RGBA", (0, 255, 0, 128), ("LA", (grayscale.tone_curve(150), 128))),
        # もともと灰色の画像は明るくしない
        ("RGBA", (128, 128, 128, 255), ("LA", (128, 255))),
        ("L", 100, ("L", 100)),
    ],
)
def test_gray_image(mode, color, expected):
    assert _gray_pixel(_image(mode, color)) == expected


def test_jpeg_is_written_as_png():
    out = io.BytesIO()
    Image.new("RGB", (2, 2), (0, 0, 255)).save(out, format="JPEG")
    data, ext = to_gray_image(out.getvalue(), "jpeg")
    assert ext == "png" and data[:8] == b"\x89PNG\r\n\x1a\n"


def test_unreadable_and_oversized_images_are_kept(monkeypatch):
    junk = b"not an image at all"
    assert to_gray_image(junk, "png") == (junk, "png")
    monkeypatch.setattr(grayscale, "MAX_GRAY_IMAGE_PIXELS", 3)
    data = _image("RGB", (10, 20, 30))
    assert to_gray_image(data, "png") == (data, "png")


def test_conversion_is_cached():
    data = _image("RGB", (1, 2, 3), size=(3, 3))
    to_gray_image.cache_clear()
    to_gray_image(data, "png")
    to_gray_image(data, "png")
    assert to_gray_image.cache_info().hits == 1
