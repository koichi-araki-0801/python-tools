# =============================================================================
# test_grapheditor_leader_geom_js.py — resources/web/lib/leader_geom.cjs の単体テスト
# =============================================================================
import pytest
from grapheditor_js_harness import js, load_classic

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def geom(edge_page, web_root_url):
    if not edge_page.evaluate("typeof window.LeaderGeom !== 'undefined'"):
        load_classic(edge_page, web_root_url + "/lib/leader_geom.cjs")
    return edge_page


# 式 -> 結果。`G` は LeaderGeom、`BOX` は左上 (0, 0)・右下 (10, 4) の箱 (y は下が大きい)。
_CASES = {
    # 箱の外の点は、いちばん近い辺か角へ寄せる
    "clamp left": ("G.clampPointToBox({x:-5,y:2},BOX)", {"x": 0, "y": 2}),
    "clamp right": ("G.clampPointToBox({x:99,y:1},BOX)", {"x": 10, "y": 1}),
    "clamp top": ("G.clampPointToBox({x:5,y:-3},BOX)", {"x": 5, "y": 0}),
    "clamp bottom": ("G.clampPointToBox({x:5,y:50},BOX)", {"x": 5, "y": 4}),
    "clamp top left": ("G.clampPointToBox({x:-1,y:-1},BOX)", {"x": 0, "y": 0}),
    "clamp bottom right": ("G.clampPointToBox({x:100,y:100},BOX)", {"x": 10, "y": 4}),
    "clamp inside": ("G.clampPointToBox({x:3,y:2},BOX)", {"x": 3, "y": 2}),
    # 線の点の並びを読む・書く
    "parse path": (
        "G.parsePath('M1,2 L3,4 L5,6')",
        [{"x": 1, "y": 2}, {"x": 3, "y": 4}, {"x": 5, "y": 6}],
    ),
    "build path": ("G.buildPath([{x:1,y:2},{x:3,y:4}])", "M1,2 L3,4"),
    "path roundtrip": (
        "G.buildPath(G.parsePath('M10,20 L-3.5,4 L0,0'))",
        "M10,20 L-3.5,4 L0,0",
    ),
    "path exponent": ("G.parsePath('M-1.5,2e1')", [{"x": -1.5, "y": 20}]),
    "path empty": ("G.parsePath('')", []),
    "path no numbers": ("G.parsePath('Z')", []),
    "path odd count": ("G.parsePath('M1,2 L3')", [{"x": 1, "y": 2}]),
    # translate(x, y) を読む。読めなければ (0, 0)
    "translate": ("G.parseTranslate('translate(3,4)')", {"x": 3, "y": 4}),
    "translate spaces": (
        "G.parseTranslate('translate( -2.5 , 6 )')",
        {"x": -2.5, "y": 6},
    ),
    "translate leading dot": (
        "G.parseTranslate('translate(.5,-.25)')",
        {"x": 0.5, "y": -0.25},
    ),
    "translate one value": ("G.parseTranslate('translate(5)')", {"x": 5, "y": 0}),
    "translate exponent": (
        "G.parseTranslate('translate(1e1,-2.5e-1)')",
        {"x": 10, "y": -0.25},
    ),
    "translate empty": ("G.parseTranslate('')", {"x": 0, "y": 0}),
    "translate null": ("G.parseTranslate(null)", {"x": 0, "y": 0}),
    "translate other": ("G.parseTranslate('rotate(10)')", {"x": 0, "y": 0}),
    # 色の書き方をそろえる
    "white": ("G.normColor('white')", "#ffffff"),
    "short white": ("G.normColor('#FFF')", "#ffffff"),
    "black": ("G.normColor('black')", "#000000"),
    "short black": ("G.normColor('#000')", "#000000"),
    "color spaces": ("G.normColor('  #AB12Cd  ')", "#ab12cd"),
    "color null": ("G.normColor(null)", None),
}


@pytest.mark.parametrize("expr,want", _CASES.values(), ids=_CASES.keys())
def test_leader_geom(geom, expr, want):
    scope = "const G = window.LeaderGeom, BOX = {left:0,top:0,right:10,bottom:4};"
    assert js(geom, f"(() => {{ {scope} return {expr}; }})()") == want


def test_parsetranslate_redos_guard_returns_immediately(geom):
    """閉じ括弧の無い長い数字列でも、正規表現の後戻りで固まらない。"""
    expr = """(() => {
      const run = "9".repeat(50000);
      const evil = `translate(${run} ${run}x`;
      const t0 = Date.now();
      const r = window.LeaderGeom.parseTranslate(evil);
      return { r, elapsed: Date.now() - t0 };
    })()"""
    result = js(geom, expr)
    assert result["r"] == {"x": 0, "y": 0}
    assert result["elapsed"] < 2000
