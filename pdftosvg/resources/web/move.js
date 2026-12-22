// =============================================================================
// move.js — 手順 3「移動」ツール (範囲で選んだ要素をドラッグ・矢印キーで動かす)
// =============================================================================
// 何もない所からのドラッグ (ラバーバンドは `app.js` の範囲削除と共有) で `selectRegion` を引き、
// 範囲に完全に入った要素の外接矩形に選択枠を出す。選択枠の中をドラッグする間は、選んだ要素の
// SVG ノード (`data-el`) に `transform` を付けて見た目だけ動かし、サーバは呼ばない。指を離した
// 1 回だけ `moveElements` を送り、`afterEdit` の再描画でサーバの結果に置き換える。モデルを正と
// する流儀は `rect-overlay.js` と同じだが、選ぶ対象が「置いた矩形 1 つ」ではなく「要素の集まり」で
// 一覧 RPC も角ハンドルも持たないので、`createRectOverlay` には載せず別に持つ。
//
// 選択 (`S.moveSel`) はどのページで選んだかを `selKey` で覚え、表示ページが変わったら捨てる。
// ページ送りの経路 (レール・ページ移動・前後ボタン) は `S.page` を書き換えて `render()` を呼ぶ
// だけなので、各経路で解除を足すより、選択を読む所 (`currentSel`) で突き合わせる方が漏れない。
//
// 選択は矩形を 2 つ持つ。`bbox` は画面に描かれた大きさで、選択枠の位置に使う。`limit` はモデルの
// 箱の和で、ページ内へ収める丸めに使う (サーバと同じ箱で丸めないと、プレビューと確定後がずれる)。
// 短い訳語に置換した文字は元の文字列の箱を持ち続けるので、2 つは一致しないことがある。
//
// 切り取り・コピー・貼り付けの置き場はサーバに 1 つだけあり、画面は `state` の `clipboard` の
// 写し (`S.clipboard`) で貼り付けボタンの可否と切り取り待ちの印を決める。印はページの SVG の
// ノードに付けるクラスなので、SVG を描き直すたびに `paintCutMarks` で付け直す。
import { clientToPage, pageSizeOf, placeRect, JITTER_EPS_PT } from "./geometry.js";
import { S, pkey } from "./state.js";

var MOVE_STEP_PT = 1;        // 矢印キー 1 回の移動量 (pt)
var MOVE_STEP_SHIFT_PT = 10; // Shift+矢印キー 1 回の移動量 (pt)
var NO_ELEMENTS_MSG = "範囲に完全に入る要素がありません";
var CUT_MARK_CLASS = "cut-pending"; // 切り取り待ちの要素の SVG ノードに付けるクラス

// 置き場へ入れる 2 種類 → RPC の名前と、失敗したときの既定の文言
var CLIP_KINDS = Object.freeze({
  cut: { method: "cutElements", failMsg: "切り取れませんでした" },
  copy: { method: "copyElements", failMsg: "コピーできませんでした" },
});

// 矢印キー → 向き (x, y の符号)
var ARROW_DIRS = Object.freeze({
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, -1],
  ArrowDown: [0, 1],
});

let ui = null;     // { rpc, afterEdit, toast, host } を app.js が注入する
let selKey = null; // `S.moveSel` を選んだページのキー (`pkey()`)
let drag = null;   // 選択枠のドラッグ中の状態 { origin, nodes, box, delta }
// 矢印キーの移動を 1 本ずつ順に送るための待ち行列。押しっぱなしで RPC が重なると、前の移動の
// 結果 (ずらした選択枠) を待たずに次を送り、選択枠と実際の位置が食い違う。
let keyQueue = Promise.resolve();

/** 外接矩形 `bbox` がページ (`pageW` x `pageH`) の中に収まる量へ dx / dy を丸める。
 *  サーバの `_clamp_move` と同じ式で、もとからはみ出している向きへ押し戻しはしない
 *  (上下限に 0 を含める)。ドラッグ中のプレビューを確定後の位置とそろえるために使う。 */
function clampDelta(bbox, dx, dy, pageW, pageH) {
  return {
    dx: Math.max(Math.min(-bbox.x, 0), Math.min(Math.max(pageW - bbox.x - bbox.w, 0), dx)),
    dy: Math.max(Math.min(-bbox.y, 0), Math.min(Math.max(pageH - bbox.y - bbox.h, 0), dy)),
  };
}

/** 矢印キー 1 回の移動量。矢印以外のキーは `null` */
function arrowDelta(key, shift) {
  if (!Object.prototype.hasOwnProperty.call(ARROW_DIRS, key)) { return null; }
  var dir = ARROW_DIRS[key];
  var step = shift ? MOVE_STEP_SHIFT_PT : MOVE_STEP_PT;
  return { dx: dir[0] * step, dy: dir[1] * step };
}

function initMove(deps) { ui = deps; }

/** 今のページの選択。別のページで選んだものなら捨てて `null` を返す */
function currentSel() {
  if (S.moveSel && selKey !== pkey()) { S.moveSel = null; }
  return S.moveSel;
}

/** 選択を解き、選択枠を消す (ツール切替・空白クリック・Esc・Undo など) */
function clearMoveSel() {
  // ドラッグ中 (Esc など) に解くときは、付けたプレビューの transform を先に戻す。戻さないと
  // 続く mouseup は `drag` が無いので何もせず、要素は次の再描画までずれて見えたままになる
  if (drag) { resetPreview(drag); }
  S.moveSel = null;
  selKey = null;
  drag = null;
  if (ui) { ui.host.querySelectorAll(".move-box").forEach(function (b) { b.remove(); }); }
  syncClipButtons();
}

/** 「切り取り」「コピー」は移動の選択があるときだけ、「貼り付け」は置き場があるときだけ押せる */
function syncClipButtons() {
  var noSel = !currentSel();
  [["btn-cut", noSel], ["btn-copy", noSel], ["btn-paste", !S.clipboard]].forEach(function (pair) {
    var b = document.getElementById(pair[0]);
    if (b) { b.disabled = pair[1]; }
  });
}

function isMoveActive() { return S.phase === 3 && S.tool === "move"; }

/** 移動ツールの間だけ、選択中の外接矩形に選択枠を重ねる。呼ぶたびに描き直す */
function drawMoveOverlay() {
  var host = ui.host;
  host.querySelectorAll(".move-box").forEach(function (b) { b.remove(); });
  if (!isMoveActive()) { S.moveSel = null; syncClipButtons(); return; }
  var sel = currentSel();
  var svgEl = host.querySelector("svg");
  syncClipButtons();
  if (!sel || !svgEl) { return; }
  // 枠は描き直すたびに SVG のノードから測る (貼り付けた直後の選択はまだ `bbox` を持たない)
  sel.bbox = nodesBBox(svgEl, sel.elIds);
  if (!sel.bbox) { clearMoveSel(); return; }
  var box = document.createElement("div");
  box.className = "move-box";
  placeRect(box, sel.bbox, svgEl, host);
  box.addEventListener("mousedown", function (e) {
    e.stopPropagation(); e.preventDefault();
    startDrag(e, box, svgEl);
  });
  box.addEventListener("click", function (e) { e.stopPropagation(); });
  host.appendChild(box);
}

/** `elIds` の SVG ノードを合わせた外接矩形 (ページ座標)。ノードが 1 つも無ければ `null` */
function nodesBBox(svgEl, elIds) {
  var box = null;
  elIds.forEach(function (id) {
    var n = svgEl.querySelector('[data-el="' + id + '"]');
    if (!n) { return; }
    var r = n.getBoundingClientRect();
    if (!box) { box = { l: r.left, t: r.top, r: r.right, b: r.bottom }; return; }
    box = { l: Math.min(box.l, r.left), t: Math.min(box.t, r.top), r: Math.max(box.r, r.right), b: Math.max(box.b, r.bottom) };
  });
  if (!box) { return null; }
  var a = clientToPage(svgEl, box.l, box.t), b = clientToPage(svgEl, box.r, box.b);
  return { x: a.x, y: a.y, w: b.x - a.x, h: b.y - a.y };
}

/** 描かれた大きさがページ座標の矩形 `rect` に完全に入る要素の id。大きさの無いノードは除く */
function drawnIdsInRect(svgEl, rect) {
  var ids = [];
  svgEl.querySelectorAll("[data-el]").forEach(function (n) {
    var r = n.getBoundingClientRect();
    if (!r.width && !r.height) { return; }
    var a = clientToPage(svgEl, r.left, r.top), b = clientToPage(svgEl, r.right, r.bottom);
    if (a.x >= rect.x && a.y >= rect.y && b.x <= rect.x + rect.w && b.y <= rect.y + rect.h) {
      ids.push(+n.getAttribute("data-el"));
    }
  });
  return ids;
}

/** ラバーバンドで引いた範囲 (ページ座標) に、見た目かモデルの箱が完全に入る要素を選ぶ */
async function selectInRegion(rect) {
  var pg = S.PAGES[S.page];
  var key = pkey();
  var res;
  try {
    var drawn = drawnIdsInRect(ui.host.querySelector("svg"), rect);
    res = await ui.rpc("selectRegion", { fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, rect: rect, drawnIds: drawn });
  } catch (err) {
    ui.toast(String((err && err.message) || "範囲を選べませんでした"), "error");
    return;
  }
  if (key !== pkey() || !isMoveActive()) { return; } // 取得中にページかツールが変わった
  if (!res.elIds.length) { ui.toast(NO_ELEMENTS_MSG); return; }
  S.moveSel = { elIds: res.elIds, bbox: null, limit: res.bbox };
  selKey = key;
  drawMoveOverlay();
}

// 選択枠の mousedown。選んだ要素の SVG ノードと、それが元から持つ `transform` を覚えておく
// (プレビューの平行移動は元の変換の外側に足し、離したら元へ戻す)。
function startDrag(e, box, svgEl) {
  var sel = currentSel(); if (!sel) { return; }
  var nodes = [];
  sel.elIds.forEach(function (id) {
    var el = svgEl.querySelector('[data-el="' + id + '"]');
    if (el) { nodes.push({ el: el, orig: el.getAttribute("transform") }); }
  });
  drag = { origin: { x: e.clientX, y: e.clientY }, nodes: nodes, box: box, svgEl: svgEl, delta: { dx: 0, dy: 0 } };
}

function previewDelta(d, delta) {
  d.nodes.forEach(function (n) {
    var t = "translate(" + delta.dx + "," + delta.dy + ")";
    n.el.setAttribute("transform", n.orig ? t + " " + n.orig : t);
  });
}

function resetPreview(d) {
  d.nodes.forEach(function (n) {
    if (n.orig === null) { n.el.removeAttribute("transform"); } else { n.el.setAttribute("transform", n.orig); }
  });
}

/** `moveElements` を送り、実際に動いた量だけ選択枠をずらして再描画する。
 *  動いたら true。失敗・量が 0 のときは false (呼び出し側がプレビューを戻す)。 */
async function commitMove(dx, dy) {
  var sel = currentSel(); if (!sel) { return false; }
  var pg = S.PAGES[S.page];
  var res;
  try {
    res = await ui.rpc("moveElements", { fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elIds: sel.elIds, dx: dx, dy: dy });
  } catch (err) {
    ui.toast(String((err && err.message) || "移動できませんでした"), "error");
    // 選んでいた要素が消えた等で送れない選択を持ち続けると、次の移動も同じ理由で失敗する
    clearMoveSel();
    return false;
  }
  if (!res.dx && !res.dy) { return false; }
  // 待つ間に選択が解かれていなければ、選択を保ったまま枠を動いた先へ
  if (S.moveSel === sel) {
    sel.limit = { x: sel.limit.x + res.dx, y: sel.limit.y + res.dy, w: sel.limit.w, h: sel.limit.h };
  }
  await ui.afterEdit();
  return true;
}

/** 選択枠のドラッグ。起動時に一度だけ張る (多重登録防止) */
function installMoveDrag() {
  window.addEventListener("mousemove", function (e) {
    if (!drag || !S.moveSel) { return; }
    var a = clientToPage(drag.svgEl, drag.origin.x, drag.origin.y);
    var b = clientToPage(drag.svgEl, e.clientX, e.clientY);
    var sz = pageSizeOf(drag.svgEl);
    var bb = S.moveSel.bbox;
    drag.delta = clampDelta(S.moveSel.limit, b.x - a.x, b.y - a.y, sz.w, sz.h);
    S.dragMoved = true;
    previewDelta(drag, drag.delta);
    placeRect(drag.box, { x: bb.x + drag.delta.dx, y: bb.y + drag.delta.dy, w: bb.w, h: bb.h }, drag.svgEl, ui.host);
  });
  window.addEventListener("mouseup", async function () {
    var d = drag; if (!d) { return; }
    drag = null;
    // 手ブレ程度の動きはクリック扱い。送ると変化の小さい 1 段が Undo に積まれ、次の Ctrl+Z が
    // 何も起きないように見える (`rect-overlay.js` と同じしきい値)。
    if (Math.abs(d.delta.dx) < JITTER_EPS_PT && Math.abs(d.delta.dy) < JITTER_EPS_PT) {
      resetPreview(d);
      drawMoveOverlay();
      return;
    }
    if (!(await commitMove(d.delta.dx, d.delta.dy))) {
      resetPreview(d);
      drawMoveOverlay();
    }
  });
}

/** 選択中の要素を置き場へ入れる (`kind`: "cut" | "copy")。サーバの置き場は 1 つなので、前に
 *  入れたものは置き換わる。切り取りはこの時点では要素を動かさず、貼ったときに移す。 */
async function putOnClipboard(kind) {
  var sel = currentSel(); if (!sel) { return; }
  var pg = S.PAGES[S.page];
  var spec = CLIP_KINDS[kind];
  try {
    await ui.rpc(spec.method, { fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elIds: sel.elIds });
  } catch (err) {
    ui.toast(String((err && err.message) || spec.failMsg), "error");
    return;
  }
  // サーバの `state.clipboard` と同じ形の写しを持つ (取り直すと SVG を描き直すことになる)
  S.clipboard = { kind: kind, fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elIds: sel.elIds.slice() };
  paintCutMarks(ui.host.querySelector("svg"));
  syncClipButtons();
}

function cutSel() { return putOnClipboard("cut"); }
function copySel() { return putOnClipboard("copy"); }

/** 置き場の要素を表示中のページへ貼り、貼った要素を移動の選択にする (すぐ動かせるように)。
 *  外接矩形は描き直した SVG から測る (`drawMoveOverlay`)。 */
async function pasteHere() {
  if (!S.clipboard) { return; }
  var pg = S.PAGES[S.page];
  var key = pkey();
  var res;
  try {
    res = await ui.rpc("pasteElements", { fileIndex: pg.fileIndex, pageInFile: pg.pageInFile });
  } catch (err) {
    ui.toast(String((err && err.message) || "貼り付けられませんでした"), "error");
    // 元の要素が消えていたときはサーバが置き場を消しているので、`state` を取り直して合わせる
    await ui.afterEdit();
    return;
  }
  clearMoveSel();
  if (res.elIds.length && key === pkey()) {
    S.moveSel = { elIds: res.elIds, bbox: null, limit: res.bbox };
    selKey = key;
  }
  await ui.afterEdit();
}

/** 置き場を空にする (切り取り待ちの Esc・手順 3 を離れる・カラーとグレーの切り替え)。サーバの応答は待たない
 *  (RPC はサーバで 1 本ずつ処理されるので、後に送る `state` は空の置き場を返す)。 */
function dropClipboard() {
  if (!S.clipboard) { return; }
  S.clipboard = null;
  if (!ui) { return; }
  paintCutMarks(ui.host.querySelector("svg"));
  syncClipButtons();
  ui.rpc("clearClipboard").catch(function (err) {
    ui.toast(String((err && err.message) || "置き場を空にできませんでした"), "error");
  });
}

/** 表示中のページの切り取り待ちの要素に印 (`.cut-pending`) を付け、それ以外から外す */
function paintCutMarks(svgEl) {
  if (!svgEl) { return; }
  svgEl.querySelectorAll("." + CUT_MARK_CLASS).forEach(function (n) { n.classList.remove(CUT_MARK_CLASS); });
  var c = S.clipboard, pg = S.PAGES[S.page];
  if (!c || c.kind !== "cut" || !pg || c.fileIndex !== pg.fileIndex || c.pageInFile !== pg.pageInFile) { return; }
  c.elIds.forEach(function (id) {
    var n = svgEl.querySelector('[data-el="' + id + '"]');
    if (n) { n.classList.add(CUT_MARK_CLASS); }
  });
}

/** 移動ツールの Ctrl+X / Ctrl+C / Ctrl+V (`key` は小文字の "x" | "c" | "v")。扱ったら true。
 *  選択や置き場が無いときは扱わず、ブラウザ標準のコピー・貼り付けに任せる。 */
function handleClipKey(key) {
  if (!isMoveActive()) { return false; }
  if ((key === "x" || key === "c") && currentSel()) {
    putOnClipboard(key === "x" ? "cut" : "copy");
    return true;
  }
  if (key === "v" && S.clipboard) { pasteHere(); return true; }
  return false;
}

/** Esc: 移動の選択を外し、切り取り待ちの置き場も消す。コピーの置き場は残す (何度でも貼れる
 *  ので、Esc で選択を外しても次のページで貼れるようにする)。どちらも無ければ扱わない */
function escapeMove() {
  var handled = false;
  if (currentSel()) { clearMoveSel(); handled = true; }
  if (S.clipboard && S.clipboard.kind === "cut") { dropClipboard(); handled = true; }
  return handled;
}

/** 移動ツールのキー操作 (矢印キー・Esc)。扱ったら true (呼び出し側が既定動作を止める)。
 *  入力欄にフォーカスがあるかの判定は呼び出し側 (`app.js`) が先に済ませる。 */
function handleMoveKey(e) {
  if (!isMoveActive()) { return false; }
  if (e.ctrlKey || e.altKey || e.metaKey) { return false; } // Alt+← (戻る) などブラウザの操作を奪わない
  // Esc は選択が無くても切り取り待ちを消すのに使う (ページを移ると選択は外れるが、置き場は残る)
  if (e.key === "Escape") { return escapeMove(); }
  var sel = currentSel();
  // 貼り付け直後は外接矩形がまだ無い (描き直しで測る)。その間の矢印キーは何もしない
  if (!sel || !sel.bbox) { return false; }
  var d = arrowDelta(e.key, e.shiftKey);
  if (!d) { return false; }
  // ドラッグ中の矢印キーは握り潰す。送ると再描画が入り、続く mouseup が古いノードと古い
  // 外接矩形を前提にもう 1 回移動を送ってしまう
  if (drag) { return true; }
  // 前の 1 回が失敗しても後続を止めない (catch で鎖をつなぎ直してから足す)
  keyQueue = keyQueue.catch(function () {}).then(function () { return commitMove(d.dx, d.dy); });
  return true;
}

export {
  MOVE_STEP_PT, MOVE_STEP_SHIFT_PT, clampDelta, arrowDelta,
  initMove, drawMoveOverlay, installMoveDrag, selectInRegion, clearMoveSel, handleMoveKey,
  cutSel, copySel, pasteHere, dropClipboard, paintCutMarks, handleClipKey,
};
