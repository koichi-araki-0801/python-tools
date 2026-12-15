# =============================================================================
# test_pdftosvg_move_js.py — resources/web/move.js の純粋関数の単体テスト
# =============================================================================
# 移動量の丸め (`clampDelta`) と矢印キーの移動量 (`arrowDelta`) を実ブラウザで確かめる。
import pytest

from .pdftosvg_js_harness import js

pytestmark = pytest.mark.browser

# ページ 300 x 200 の中に置いた外接矩形 (左 10・上 20・右 60・下 50)
_BBOX = "{x:10,y:20,w:50,h:30}"


@pytest.fixture(scope="module")
def mv(edge_page):
    edge_page.evaluate("import('/move.js').then(m => { window.__mv = m; })")
    edge_page.wait_for_function("() => !!window.__mv")
    return edge_page


def test_clampdelta_passes_a_move_that_stays_inside(mv):
    assert js(mv, f"window.__mv.clampDelta({_BBOX}, 5, -5, 300, 200)") == {
        "dx": 5,
        "dy": -5,
    }


def test_clampdelta_stops_at_the_right_edge(mv):
    assert js(mv, f"window.__mv.clampDelta({_BBOX}, 1000, 0, 300, 200)") == {
        "dx": 240,
        "dy": 0,
    }


def test_clampdelta_stops_at_the_bottom_edge(mv):
    assert js(mv, f"window.__mv.clampDelta({_BBOX}, 0, 1000, 300, 200)") == {
        "dx": 0,
        "dy": 150,
    }


def test_clampdelta_stops_at_the_left_edge(mv):
    assert js(mv, f"window.__mv.clampDelta({_BBOX}, -1000, 0, 300, 200)") == {
        "dx": -10,
        "dy": 0,
    }


def test_clampdelta_stops_at_the_top_edge(mv):
    assert js(mv, f"window.__mv.clampDelta({_BBOX}, 0, -1000, 300, 200)") == {
        "dx": 0,
        "dy": -20,
    }


def test_arrowdelta_left_is_one_point(mv):
    assert js(mv, "window.__mv.arrowDelta('ArrowLeft', false)") == {"dx": -1, "dy": 0}


def test_arrowdelta_each_direction(mv):
    assert js(mv, "window.__mv.arrowDelta('ArrowRight', false)") == {"dx": 1, "dy": 0}
    assert js(mv, "window.__mv.arrowDelta('ArrowUp', false)") == {"dx": 0, "dy": -1}
    assert js(mv, "window.__mv.arrowDelta('ArrowDown', false)") == {"dx": 0, "dy": 1}


def test_arrowdelta_shift_is_ten_points(mv):
    assert js(mv, "window.__mv.arrowDelta('ArrowLeft', true)") == {"dx": -10, "dy": 0}
    assert js(mv, "window.__mv.arrowDelta('ArrowDown', true)") == {"dx": 0, "dy": 10}


def test_arrowdelta_other_keys_are_null(mv):
    assert js(mv, "window.__mv.arrowDelta('a', false)") is None


def test_move_step_constants(mv):
    assert js(mv, "[window.__mv.MOVE_STEP_PT, window.__mv.MOVE_STEP_SHIFT_PT]") == [
        1,
        10,
    ]
