"""取り出した画像を表示できる形にする処理 (`engine/image_bytes.py`) のテスト。"""

import io

import pytest
from engine.image_bytes import displayable, painted_mask
from PIL import Image

from .builders import png


def _bytes(mode: str, color, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (20, 20), color).save(buf, format=fmt)
    return buf.getvalue()


_HALF = png(Image.new("L", (10, 10), 128))
_OPAQUE = png(Image.new("L", (10, 10), 255))
_JPEG = _bytes("RGB", (10, 20, 30), "JPEG")


@pytest.mark.parametrize(
    "data, ext, mask",
    [(_JPEG, "jpeg", None), (_JPEG, "jpeg", _OPAQUE), (b"GIF", "gif", None)],
    ids=["no mask", "opaque mask", "not opened"],
)
def test_image_is_kept_when_it_can_be_shown(data, ext, mask):
    assert displayable(data, ext, mask) == (data, ext)


@pytest.mark.parametrize(
    "data, ext, mask, mode",
    [
        (_bytes("RGB", (10, 20, 30)), "png", _HALF, "RGBA"),
        (_bytes("L", 40), "png", _HALF, "LA"),
        (_bytes("P", 0), "png", _HALF, "RGBA"),
        (_bytes("CMYK", (0, 0, 0, 0), "JPEG"), "jpeg", _HALF, "RGBA"),
        (_bytes("RGB", (10, 20, 30), "TIFF"), "tiff", None, "RGB"),
        (_bytes("RGB", (10, 20, 30), "JPEG2000"), "jpx", _OPAQUE, "RGB"),
    ],
    ids=["rgb", "gray", "palette", "cmyk", "tiff", "jpeg 2000"],
)
def test_image_becomes_png(data, ext, mask, mode):
    out, out_ext = displayable(data, ext, mask)
    with Image.open(io.BytesIO(out)) as im:
        assert (out_ext, im.format, im.mode, im.size) == ("png", "PNG", mode, (20, 20))
        if mask is _HALF:
            assert im.getchannel("A").getextrema() == (128, 128)


@pytest.mark.parametrize("side", [10, 40], ids=["coarse mask", "fine mask"])
def test_larger_size_is_kept(side):
    out, _ext = displayable(_JPEG, "jpeg", png(Image.new("L", (side, side), 128)))
    with Image.open(io.BytesIO(out)) as im:
        assert im.size == (max(20, side),) * 2


@pytest.mark.parametrize(
    "data, ext, mask",
    [
        (b"broken", "jpx", None),
        (_JPEG, "jpeg", b"broken"),
        (_bytes("I;16", 40000), "png", _HALF),
    ],
    ids=["broken image", "broken mask", "16 bit"],
)
def test_unreadable_image_is_reported(data, ext, mask):
    assert displayable(data, ext, mask) is None


@pytest.mark.parametrize(
    "paint, painted, blank",
    [
        ((255, 0, 0, 255), (255, 0, 0, 255), (255, 0, 0, 0)),
        # 塗りの不透明度は、塗る所の透過にも掛ける
        ((255, 0, 0, 128), (255, 0, 0, 128), (255, 0, 0, 0)),
    ],
    ids=["opaque", "half"],
)
def test_mask_is_painted_where_white(paint, painted, blank):
    """マスクは白い所 (PyMuPDF が返す「塗る所」) だけを塗り、ほかは透明にする。"""
    mask = Image.new("L", (2, 1), 0)
    mask.putpixel((1, 0), 255)
    with Image.open(io.BytesIO(painted_mask(png(mask), paint))) as im:
        assert [im.getpixel((x, 0)) for x in (1, 0)] == [painted, blank]
