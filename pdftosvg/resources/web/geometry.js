// =============================================================================
// geometry.js — PdfToSvg のページ座標・矩形操作・ページ範囲指定のヘルパ
// =============================================================================
// 画面の状態 (`state.js` の `S`) には依存しない。DOM は読む (`clientToPage` /
// `pageSizeOf` が `viewBox` と要素の実寸を見る) し、`placeRect` は箱の `style` を書くが、
// どれも「渡された引数だけで決まる」ので手順 3 のオーバーレイ (`rect-overlay.js`) と手順 4 の
// 採用矩形 (`figure.js`) が同じ実装を共有できる。
// `CORNER_HANDLES_HTML` (引数を取らない角ハンドルのマークアップ定数) もここに置く。
// `data-corner` の綴りが `resizeByCorner` の契約そのものなので、両者を離さない。

// クライアント座標 → SVG `viewBox` 座標 (ページ pt)。
export function clientToPage(svgEl, clientX, clientY) {
  var r = svgEl.getBoundingClientRect();
  var vb = svgEl.viewBox.baseVal;
  return {
    x: vb.x + ((clientX - r.left) / r.width) * vb.width,
    y: vb.y + ((clientY - r.top) / r.height) * vb.height,
  };
}

/** ページ座標 (pt) の矩形を host 相対の px に置く */
export function placeRect(box, r, svgEl, host) {
  var sr = svgEl.getBoundingClientRect(), hb = host.getBoundingClientRect(), vb = svgEl.viewBox.baseVal;
  var sx = sr.width / vb.width, sy = sr.height / vb.height;
  box.style.left = ((r.x - vb.x) * sx + sr.left - hb.left) + "px";
  box.style.top = ((r.y - vb.y) * sy + sr.top - hb.top) + "px";
  box.style.width = (r.w * sx) + "px";
  box.style.height = (r.h * sy) + "px";
}

export var MIN_SIZE_PT = 4; // これ未満の矩形は誤クリックとみなして作らない
// ジッター判定のしきい値 (ページ座標 pt)。通常の表示倍率ではおおむね画面 1px 相当で、
// 意図した伸縮・移動 (数 pt 以上動く) までは無視しない。矩形オーバーレイと「選んで編集」が共有する。
export var JITTER_EPS_PT = 1;

export function copyRect(r) { return { x: r.x, y: r.y, w: r.w, h: r.h }; }

// ページ外へはみ出した矩形をページ内へ収める (サーバの clip 検証は「ページ内・正の寸法」を要求する)
export function clampToPage(r, w, h) {
  var x0 = Math.max(0, Math.min(r.x, w)), y0 = Math.max(0, Math.min(r.y, h));
  var x1 = Math.max(0, Math.min(r.x + r.w, w)), y1 = Math.max(0, Math.min(r.y + r.h, h));
  return { x: x0, y: y0, w: Math.max(0, x1 - x0), h: Math.max(0, y1 - y0) };
}

// ページ幅・高さ (pt)。viewBox の原点は常に 0,0 (書き出し矩形はページ全体) なので width/height だけ見る
export function pageSizeOf(svgEl) {
  var vb = svgEl.viewBox.baseVal;
  return { w: vb.width, h: vb.height };
}

/** ドラッグの 2 点からページ内の矩形を作る。引いた向きを正規化し、ページ内へ収め、
 *  収めた結果が `MIN_SIZE_PT` 未満なら `null`（誤クリックとして捨てる）。
 *  ページ外まで引いた矩形をそのままサーバへ送ると、矩形をページ内で検査する RPC
 *  (`addCover`) が拒否し、呼び出し側に受け止めが無いと利用者には何も起きないように見える。 */
export function rectFromDrag(a, b, size) {
  var raw = {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    w: Math.abs(a.x - b.x),
    h: Math.abs(a.y - b.y),
  };
  var r = clampToPage(raw, size.w, size.h);
  return r.w < MIN_SIZE_PT || r.h < MIN_SIZE_PT ? null : r;
}

/** 掴んだ角 `corner` を点 `p` へ動かしたときの矩形。反対の角は固定し、`MIN_SIZE_PT` より小さくしない。 */
export function resizeByCorner(orig, corner, p) {
  var left = corner.indexOf("w") >= 0 ? p.x : orig.x;
  var right = corner.indexOf("e") >= 0 ? p.x : orig.x + orig.w;
  var top = corner.indexOf("n") >= 0 ? p.y : orig.y;
  var bottom = corner.indexOf("s") >= 0 ? p.y : orig.y + orig.h;
  return {
    x: Math.min(left, right),
    y: Math.min(top, bottom),
    w: Math.max(MIN_SIZE_PT, Math.abs(right - left)),
    h: Math.max(MIN_SIZE_PT, Math.abs(bottom - top)),
  };
}

/** 角ハンドルのドラッグ中に、掴んだ点から新しい矩形を出す。点はページ内へ収める
 *  (`clientToPage` はページの外へも線形に外挿するため、そのまま使うと枠外の矩形になる)。 */
export function resizeFromPointer(svgEl, drag, clientX, clientY) {
  var p = clientToPage(svgEl, clientX, clientY);
  var sz = pageSizeOf(svgEl);
  p.x = Math.max(0, Math.min(p.x, sz.w));
  p.y = Math.max(0, Math.min(p.y, sz.h));
  return resizeByCorner(drag.orig, drag.corner, p);
}

// 区間 lo〜hi を点 o のまわりに s 倍しても 0〜size に収まる最大の s (1 以上)。もとから
// はみ出している端は数えない。
function axisCap(lo, hi, o, size) {
  var cap = Infinity;
  if (hi > o && hi <= size) { cap = Math.min(cap, (size - o) / (hi - o)); }
  if (lo < o && lo >= 0) { cap = Math.min(cap, o / (o - lo)); }
  return Math.max(cap, 1);
}

function axisFloor(len) { return len > 0 ? Math.min(1, MIN_SIZE_PT / len) : 1; }

/** 箱 `limit` を点 (ox, oy) のまわりに拡大縮小する比を、ページに収まり小さくなりすぎない値へ
 *  軸ごとに丸める。サーバの `_clamp_scale` の、縦横が別々の比のときと同じ式 (プレビューと確定後を
 *  そろえるため)。同じ比のまま丸める方は % の欄だけが使うので、ここには持たない (つまみで使うと、
 *  縦横の比がたまたま揃った瞬間に大きさが跳ぶ)。 */
export function scaleLimit(limit, ox, oy, sx, sy, pageSize) {
  var capX = axisCap(limit.x, limit.x + limit.w, ox, pageSize.w);
  var capY = axisCap(limit.y, limit.y + limit.h, oy, pageSize.h);
  return {
    sx: limit.w > 0 ? Math.max(axisFloor(limit.w), Math.min(capX, sx)) : 1,
    sy: limit.h > 0 ? Math.max(axisFloor(limit.h), Math.min(capY, sy)) : 1,
  };
}

/** 選択枠 `frame` のつまみ `handle` を点 `p` へ引いたときの基準点と比。角 ("nw" など) は縦横を
 *  別々に、辺 ("n" / "s" / "e" / "w") はその向きだけを変え、反対の角・反対の辺を動かさない。
 *  基準を越えて引いても反転はしない。 */
export function scaleFromHandle(frame, limit, handle, p, pageSize) {
  var east = handle.indexOf("e") >= 0, west = handle.indexOf("w") >= 0;
  var south = handle.indexOf("s") >= 0, north = handle.indexOf("n") >= 0;
  var ox = west ? frame.x + frame.w : frame.x, oy = north ? frame.y + frame.h : frame.y;
  var sx = (east || west) && frame.w > 0 ? Math.max(0, east ? p.x - ox : ox - p.x) / frame.w : 1;
  var sy = (south || north) && frame.h > 0 ? Math.max(0, south ? p.y - oy : oy - p.y) / frame.h : 1;
  var r = scaleLimit(limit, ox, oy, sx, sy, pageSize);
  return { ox: ox, oy: oy, sx: r.sx, sy: r.sy };
}

// 角ハンドル 4 つのマークアップ。伸縮の当たり判定は `.h` の `data-corner` で拾う。
export var CORNER_HANDLES_HTML =
  '<span class="h nw" data-corner="nw"></span><span class="h ne" data-corner="ne"></span>' +
  '<span class="h sw" data-corner="sw"></span><span class="h se" data-corner="se"></span>';
// 辺の中央のつまみ 4 つ。「選んで編集」の選択枠だけが角と合わせて使う。
export var EDGE_HANDLES_HTML =
  '<span class="h n" data-corner="n"></span><span class="h s" data-corner="s"></span>' +
  '<span class="h w" data-corner="w"></span><span class="h e" data-corner="e"></span>';

// 採用済みと大きく重なる候補は隠す。等値で比べると、採用した枠を伸ばした瞬間に元の候補が現れて、
// 同じ図が 2 回書き出される
const SAME_FIGURE_IOU = 0.5;

/** 図の範囲 a と b を同じ図とみなすか。候補を隠すときと、採用に足すときに使う */
export function isSameFigure(a, b) { return rectIoU(a, b) >= SAME_FIGURE_IOU; }

/** 2 つの矩形 {x,y,w,h} の IoU (重なり面積 / 合併面積)。重ならなければ 0 */
export function rectIoU(a, b) {
  var ix = Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x));
  var iy = Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
  var inter = ix * iy;
  var union = a.w * a.h + b.w * b.h - inter;
  return union > 0 ? inter / union : 0;
}

// "1-5, 8" → [1,2,3,4,5,8] (1始まり・昇順ユニーク・1..max にクランプ)。
export function parseSpec(text, maxPages) {
  var got = {};
  String(text || "")
    .split(",")
    .forEach(function (tok) {
      tok = tok.trim();
      if (!tok) { return; }
      var m = tok.match(/^(\d+)\s*-\s*(\d+)$/);
      var a, b;
      if (m) {
        a = +m[1];
        b = +m[2];
      } else if (/^\d+$/.test(tok)) {
        a = b = +tok;
      } else { return; }
      if (a > b) {
        var t = a;
        a = b;
        b = t;
      }
      a = Math.max(1, a);
      b = Math.min(maxPages, b);
      for (var n = a; n <= b; n++) { got[n] = true; }
    });
  return Object.keys(got)
    .map(Number)
    .sort(function (x, y) {
      return x - y;
    });
}
