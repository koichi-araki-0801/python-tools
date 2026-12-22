# =============================================================================
# test_pdftosvg_scale_js.py — 拡大縮小の計算 (`geometry.js` の scaleLimit / scaleFromCorner)
# =============================================================================
# ページに収める丸めはサーバ (`rpc_methods._clamp_scale`) と同じ式を画面でも持つ (プレビューと
# 確定後をそろえるため)。片方だけ変わらないよう、サーバのテストと同じ表を流す。
import pytest

from .pdftosvg_js_harness import js
from .test_scale_command import SCALE_LIMIT_CASES

pytestmark = pytest.mark.browser

_SIZE = {"w": 200, "h": 100}
_FRAME = {"x": 20, "y": 10, "w": 40, "h": 20}


@pytest.fixture(scope="module")
def geo(edge_page):
    edge_page.evaluate("import('/geometry.js').then(m => { window.__geo = m; })")
    edge_page.wait_for_function("() => !!window.__geo")
    return edge_page


def _corner(page, corner, x, y, free=False, frame=_FRAME, limit=None):
    return js(
        page,
        "([f, l, c, p, free, s]) => window.__geo.scaleFromCorner(f, l, c, p, free, s)",
        [frame, limit or frame, corner, {"x": x, "y": y}, free, _SIZE],
    )


@pytest.mark.parametrize("box,origin,want,got", SCALE_LIMIT_CASES)
def test_scale_limit_matches_the_server(geo, box, origin, want, got):
    r = js(
        geo,
        "([l, ox, oy, sx, sy, s]) => window.__geo.scaleLimit(l, ox, oy, sx, sy, s)",
        [dict(zip("xywh", box)), *origin, *want, _SIZE],
    )
    assert (r["sx"], r["sy"]) == pytest.approx(got)


@pytest.mark.parametrize(
    "corner,p,origin",
    [
        ("se", (100, 50), (20, 10)),
        ("nw", (0, 0), (60, 30)),
        ("ne", (100, 0), (20, 30)),
        ("sw", (0, 50), (60, 10)),
    ],
)
def test_opposite_corner_is_fixed(geo, corner, p, origin):
    r = _corner(geo, corner, *p)
    assert (r["ox"], r["oy"]) == origin
    assert r["sx"] == r["sy"] > 1


def test_free_scales_each_axis(geo):
    r = _corner(geo, "se", 100, 20, free=True)
    assert (r["sx"], r["sy"]) == pytest.approx((2, 0.5))


def test_does_not_flip_past_the_anchor(geo):
    r = _corner(geo, "se", 0, 11, free=True)
    assert (r["sx"], r["sy"]) == pytest.approx((0.1, 0.2))


def test_flat_frame_stays_finite(geo):
    flat = {"x": 20, "y": 10, "w": 40, "h": 0}
    for free in (False, True):
        r = _corner(geo, "se", 100, 50, free=free, frame=flat)
        assert r["sx"] == pytest.approx(2)
        assert r["sy"] == pytest.approx(1 if free else 2)


def test_limit_box_wider_than_the_frame_stops_earlier(geo):
    """短い訳語は、描かれた枠より広いモデルの箱がページに届いた所で止まる。"""
    limit = {"x": 20, "y": 10, "w": 90, "h": 20}
    r = _corner(geo, "se", 200, 100, limit=limit)
    assert r["sx"] == pytest.approx(2)
