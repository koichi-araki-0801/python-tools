# =============================================================================
# test_pdftosvg_scale_js.py — 拡大縮小の計算 (`geometry.js` の scaleLimit / scaleFromHandle)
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


def _handle(page, handle, x, y, frame=_FRAME, limit=None):
    return js(
        page,
        "([f, l, h, p, s]) => window.__geo.scaleFromHandle(f, l, h, p, s)",
        [frame, limit or frame, handle, {"x": x, "y": y}, _SIZE],
    )


@pytest.mark.parametrize(
    "box,origin,want,got",
    [c for c in SCALE_LIMIT_CASES if c[2][0] != c[2][1]],  # 同じ比の丸めは % の欄だけ
)
def test_scale_limit_matches_the_server(geo, box, origin, want, got):
    r = js(
        geo,
        "([l, ox, oy, sx, sy, s]) => window.__geo.scaleLimit(l, ox, oy, sx, sy, s)",
        [dict(zip("xywh", box)), *origin, *want, _SIZE],
    )
    assert (r["sx"], r["sy"]) == pytest.approx(got)


@pytest.mark.parametrize(
    "handle,p,origin,ratio",
    [
        ("se", (100, 20), (20, 10), (2, 0.5)),
        ("nw", (40, 0), (60, 30), (0.5, 1.5)),
        ("ne", (100, 0), (20, 30), (2, 1.5)),
        ("sw", (0, 50), (60, 10), (1.5, 2)),
        ("e", (100, 99), (20, None), (2, 1)),
        ("w", (0, 0), (60, None), (1.5, 1)),
        ("s", (99, 50), (None, 10), (1, 2)),
        ("n", (0, 0), (None, 30), (1, 1.5)),
    ],
)
def test_handle_scales_its_own_axes_from_the_opposite_side(
    geo, handle, p, origin, ratio
):
    """角は縦横を別々に、辺はその向きだけを変える。反対の角・反対の辺は動かない。"""
    r = _handle(geo, handle, *p)
    assert (r["sx"], r["sy"]) == pytest.approx(ratio)
    for got, want in zip((r["ox"], r["oy"]), origin):
        assert want is None or got == want


@pytest.mark.parametrize("handle,ratio", [("se", (0.1, 0.2)), ("e", (0.1, 1))])
def test_does_not_flip_past_the_anchor(geo, handle, ratio):
    r = _handle(geo, handle, 0, 9)
    assert (r["sx"], r["sy"]) == pytest.approx(ratio)


@pytest.mark.parametrize("handle,ratio", [("se", (2, 1)), ("e", (2, 1)), ("s", (1, 1))])
def test_flat_frame_stays_finite(geo, handle, ratio):
    flat = {"x": 20, "y": 10, "w": 40, "h": 0}
    r = _handle(geo, handle, 100, 50, frame=flat)
    assert (r["sx"], r["sy"]) == pytest.approx(ratio)


def test_limit_box_wider_than_the_frame_stops_earlier(geo):
    """短い訳語は、描かれた枠より広いモデルの箱がページに届いた所で止まる。"""
    limit = {"x": 20, "y": 10, "w": 90, "h": 20}
    for handle in ("se", "e"):
        assert _handle(geo, handle, 200, 100, limit=limit)["sx"] == pytest.approx(2)
