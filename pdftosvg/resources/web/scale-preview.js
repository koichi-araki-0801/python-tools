// =============================================================================
// scale-preview.js — 拡大縮小のドラッグ中に、選んだ要素の SVG ノードを見た目だけ変える
// =============================================================================
// サーバの `ScaleCommand` と同じ見た目にするのが役目。文字と画像は行列を元の変換の外側に
// 掛ければ足りるが、線と矩形に行列を掛けると線の太さまで伸びるので、座標の属性を書き換える。
// 罫線とみなす細い塗り矩形は太さを変えずに中心だけ動かす。パスは行列を掛け、線の太さが
// 一緒に伸びないよう `non-scaling-stroke` にする。

// 罫線とみなす塗り矩形の条件。サーバの `model/cell_frame.py` の `RULE_*` と `commands.py` の `_RULE_*` と
// 同じ値 (違うとテストが落ちる)
var RULE_MAX_THICKNESS = 2;
var RULE_MIN_ASPECT = 4;
var RULE_PACK_RANGE = 10;
var RULE_PACK_COUNT = 3;
var RULE_SCAN_MAX = 200;

var SAVED_ATTRS = ["transform", "x", "y", "width", "height", "x1", "y1", "x2", "y2", "stroke-width", "stroke-dasharray", "vector-effect"];

function num(n, attr) { return parseFloat(n.getAttribute(attr)); }

/** 塗りだけの細い矩形か */
function isThinFill(n) {
  if (n.tagName.toLowerCase() !== "rect") { return false; }
  if (n.getAttribute("stroke") !== "none" || n.getAttribute("fill") === "none") { return false; }
  var w = num(n, "width"), h = num(n, "height");
  return Math.min(w, h) <= RULE_MAX_THICKNESS && Math.max(w, h) >= Math.min(w, h) * RULE_MIN_ASPECT;
}

/** 並び `spans` の i 番目の近くに、長辺が半分以上重なる矩形が何本も並んでいるか */
function isPacked(spans, i) {
  var s = spans[i], count = 0;
  for (var step = -1; step <= 1; step += 2) {
    for (var n = 1; n <= RULE_SCAN_MAX; n++) {
      var t = spans[i + step * n];
      if (!t || Math.abs(t.c - s.c) > RULE_PACK_RANGE) { break; }
      if (Math.min(s.hi, t.hi) - Math.max(s.lo, t.lo) >= Math.min(s.hi - s.lo, t.hi - t.lo) / 2) { count++; }
      if (count >= RULE_PACK_COUNT) { return true; }
    }
  }
  return false;
}

/** 控えたノードのうち罫線とみなすものに `rule` を付ける。バーコードや帯を積んだ塗りのように
 *  狭い間隔で並ぶものは除く (サーバの `commands.py` の `_rule_ids` と同じ条件) */
function findRules(nodes) {
  var thin = nodes.filter(function (n) { return isThinFill(n.el); });
  [false, true].forEach(function (vertical) {
    var spans = [];
    thin.forEach(function (n) {
      var x = num(n.el, "x"), y = num(n.el, "y"), w = num(n.el, "width"), h = num(n.el, "height");
      if ((w < h) !== vertical) { return; }
      spans.push(vertical ? { c: x + w / 2, lo: y, hi: y + h, n: n } : { c: y + h / 2, lo: x, hi: x + w, n: n });
    });
    spans.sort(function (a, b) { return a.c - b.c; });
    spans.forEach(function (s, i) { s.n.rule = !isPacked(spans, i); });
  });
}

/** `elIds` のノードと、書き換える前の属性を控える */
export function snapshotNodes(svgEl, elIds) {
  var out = [];
  elIds.forEach(function (id) {
    var el = svgEl.querySelector('[data-el="' + id + '"]'); if (!el) { return; }
    var attrs = {};
    SAVED_ATTRS.forEach(function (a) { attrs[a] = el.getAttribute(a); });
    out.push({ el: el, attrs: attrs, rule: false });
  });
  findRules(out);
  return out;
}

/** 伸ばせない軸。長さの無い軸と、罫線だけを選んだときの太さの向き (太さを変えないので、
 *  引くと位置だけがずれる)。サーバの `commands.py` の `pinned_axes` と同じ条件 */
export function pinnedAxes(nodes, limit) {
  function rulesOnly(vertical) {
    return nodes.length > 0 && nodes.every(function (n) {
      return n.rule && (num(n.el, "width") < num(n.el, "height")) === vertical;
    });
  }
  return {
    x: !limit.w || (limit.w <= RULE_MAX_THICKNESS && rulesOnly(true)),
    y: !limit.h || (limit.h <= RULE_MAX_THICKNESS && rulesOnly(false)),
  };
}

/** パスの線の太さを、行列で伸びないようにする。この指定の間は値が画面の px で読まれるので、
 *  pt の値を今の表示倍率で写す */
function keepStroke(el) {
  var svgEl = el.ownerSVGElement;
  var k = svgEl.getBoundingClientRect().width / svgEl.viewBox.baseVal.width;
  el.setAttribute("vector-effect", "non-scaling-stroke");
  el.setAttribute("stroke-width", num(el, "stroke-width") * k);
  var dash = el.getAttribute("stroke-dasharray");
  if (dash && dash !== "none") {
    el.setAttribute("stroke-dasharray", dash.split(/[\s,]+/).map(function (v) { return parseFloat(v) * k; }).join(" "));
  }
}

/** 控えた属性へ戻す */
export function restoreNodes(nodes) {
  nodes.forEach(function (n) {
    SAVED_ATTRS.forEach(function (a) {
      if (n.attrs[a] === null) { n.el.removeAttribute(a); } else { n.el.setAttribute(a, n.attrs[a]); }
    });
  });
}

/** 点 (ox, oy) を動かさずに横 sx 倍・縦 sy 倍した見た目にする。毎回、控えた値から作り直す */
export function previewScale(nodes, m) {
  restoreNodes(nodes);
  function px(v) { return m.ox + (v - m.ox) * m.sx; }
  function py(v) { return m.oy + (v - m.oy) * m.sy; }
  nodes.forEach(function (n) {
    var el = n.el, tag = el.tagName.toLowerCase();
    if (tag === "line") {
      ["x1", "x2"].forEach(function (a) { el.setAttribute(a, px(num(el, a))); });
      ["y1", "y2"].forEach(function (a) { el.setAttribute(a, py(num(el, a))); });
      return;
    }
    if (tag === "rect") {
      var w = num(el, "width"), h = num(el, "height"), thin = n.rule;
      var nw = thin && w < h ? w : w * m.sx, nh = thin && w >= h ? h : h * m.sy;
      el.setAttribute("x", px(num(el, "x") + w / 2) - nw / 2);
      el.setAttribute("y", py(num(el, "y") + h / 2) - nh / 2);
      el.setAttribute("width", nw);
      el.setAttribute("height", nh);
      return;
    }
    if (tag === "path" && n.attrs["stroke-width"] !== null) { keepStroke(el); }
    var t = "matrix(" + [m.sx, 0, 0, m.sy, m.ox * (1 - m.sx), m.oy * (1 - m.sy)].join(" ") + ")";
    el.setAttribute("transform", n.attrs.transform ? t + " " + n.attrs.transform : t);
  });
}
