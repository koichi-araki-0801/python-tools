// =============================================================================
// move.js — 手順 3「選んで編集」ツール (選んだ要素を動かす・拡大縮小する・切り貼りする)
// =============================================================================
// 何もない所からのドラッグ (ラバーバンドは `app.js` の範囲削除と共有) で `selectRegion` を引き、
// 範囲に完全に入った要素の外接矩形に選択枠を出す。要素のクリックでは、その 1 つを選ぶ
// (Ctrl / Shift で足す・外す)。選んだのが文字 1 つなら、文言や書体の欄 (`text-edit.js`) も出る。選択枠の中をドラッグする間は、選んだ要素の
// SVG ノード (`data-el`) に `transform` を付けて見た目だけ動かし、サーバは呼ばない。指を離した
// 1 回だけ `moveElements` を送り、`afterEdit` の再描画でサーバの結果に置き換える。モデルを正と
// する流儀は `rect-overlay.js` と同じだが、選ぶ対象が「置いた矩形 1 つ」ではなく「要素の集まり」で
// 一覧 RPC も持たないので、`createRectOverlay` には載せず別に持つ。
//
// 拡大縮小は、選択枠の四隅と辺のつまみ (反対の角・辺が基準) か、右のパネルの % の欄 (左上が基準) で行う。
// つまみのドラッグも移動と同じく、離した 1 回だけ `scaleElements` を送る。
//
// 折り返した文字を選んだとき (`reflow`。判定はサーバ) の左右の辺だけは、字を伸ばさずに行を
// 分け直す (`reflowText`)。行の分け方はサーバしか知らないので、引いている間は枠だけを動かす。
//
// 選択 (`S.moveSel`) はどのページで選んだかを `selKey` で覚え、表示ページが変わったら捨てる。
// ページ送りの経路 (レール・ページ移動・前後ボタン) は `S.page` を書き換えて `render()` を呼ぶ
// だけなので、各経路で解除を足すより、選択を読む所 (`currentSel`) で突き合わせる方が漏れない。
//
// 表の中の文字を動かすと、サーバがセルの枠も切り出して一緒に動かし、画面はその枠を選択へ加える
// (`commitMove`)。付いてきた枠の id は `frames` にも覚える (文字の欄の判定 `textFormIds` に使う)。
// Alt を押しながらの移動 (Alt+矢印キー・Alt+ドラッグ) では枠を付けず、前に付いてきた枠も選択から
// 外して、文字だけを動かす。
//
// 囲んで選んだ範囲を通る線は、サーバが範囲の境目で切って一緒に動かす。囲んだ範囲は選択の `areas` に、
// そのときの文字の箱 (`textBox`) は `homes` に覚え、文字がその場所にある間だけ送る (`areasOf`)。
// 動かした・回した後は箱が合わないので送らず、取り消して元の場所へ戻れば、また送る。クリックで
// 選び直したときは持たず、足す・外すときは引き継ぐ。
//
// 選択は矩形を 4 つ持つ (`textBox` は上のとおり)。`bbox` は画面に描かれた大きさで、選択枠の位置に使う。`limit` はモデルの
// 箱の和で、ページ内へ収める丸めに使う (サーバと同じ箱で丸めないと、プレビューと確定後がずれる)。
// 移動だけは、文字に付いて行く線を除いた `moveBox` で丸める (紙の端まで届く線で止まらないように)。
// 短い訳語に置換した文字は元の文字列の箱を持ち続けるので、`bbox` と `limit` は一致しないことがある。
// `reflow` の選択だけは、枠の横を `limit` に合わせる。引く幅が行を分ける幅そのものになるように。
//
// 切り取り・コピー・貼り付けの置き場はサーバに 1 つだけあり、画面は `state` の `clipboard` の
// 写し (`S.clipboard`) で貼り付けボタンの可否と切り取り待ちの印を決める。印はページの SVG の
// ノードに付けるクラスなので、SVG を描き直すたびに `paintCutMarks` で付け直す。
import {
  clientToPage, pageSizeOf, placeRect, scaleFromHandle, CORNER_HANDLES_HTML, EDGE_HANDLES_HTML, JITTER_EPS_PT,
} from "./geometry.js";
import { pinnedAxes, previewScale, restoreNodes, snapshotNodes } from "./scale-preview.js";
import { S, pkey, pageArgs, svgKey } from "./state.js";
import { errText, toast } from "./dom.js";

var MOVE_STEP_PT = 1;        // 矢印キー 1 回の移動量 (pt)
var MOVE_STEP_SHIFT_PT = 10; // Shift+矢印キー 1 回の移動量 (pt)
var NO_ELEMENTS_MSG = "範囲に完全に入る要素がありません";
var BLOCKED_REGION_MSG = "スキャンした画像のページでは、範囲で選択できません。文字をクリックしてください。";
var BLOCKED_TURN_MSG = "スキャンした画像のページは回せません。";
var BLOCKED_CLICK_MSG = "画像の中の文字は直せません。「文字追加」で直してください。";
// 描かれた広さがページのこの割合以上の要素は、クリックと全選択では選ばない。ページ全体を覆う
// 背景を選んでしまうと、枠がページ全面に出て、空白のクリックで選択を解けなくなるため
var BACKDROP_AREA_RATIO = 0.5;
var TOO_LONG_MSG = "回すとページに収まりません。先に縮めるか、上の「ページの向き」でページごと回してください。";
var SAME_BOX_PT = 0.01; // 箱の差がこれより小さければ、同じ場所とみなす
var HANDLE_PX = 12; // つまみの外寸 (`styles.css` の `.move-box .h`)
var SCALING_CLASS = "scaling"; // つまみを掴んでから描き直しが済むまで `ui.host` に付ける印 (見た目は変えない。E2E が確定を待つのに使う)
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

let ui = null;     // { rpc, afterEdit, host, hasPendingText, onSelection, useMoveTool } を app.js が注入する
let selKey = null; // `S.moveSel` を選んだページのキー (`pkey()`)
let drag = null;   // 選択枠のドラッグ中の状態 { origin, nodes, box, delta }
// 送ったが応答待ちの選択の id。続けて Ctrl+クリックしたとき、先のクリックの分を落とさないために使う
let wantedIds = null;
let wantedKey = null; // `wantedIds` を選んだページのキー
let wantedKeep = {};  // `wantedIds` の選択へ引き継ぐもの { areas, homes, frames }
let sending = false;  // `moveElements` の応答を待っているか
let selSeq = 0;    // 選択を引く RPC の通し番号 (古い応答を捨てる)
let scaling = null; // つまみのドラッグ中の状態 { handle, off, nodes, box, svgEl, m, reflow }
let settling = 0;   // 離した移動・拡大縮小のうち、確定の応答を待っている数 (`refitMoveOverlay`)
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

/** `straight` なら、動いた量の大きい向きだけに動かす (Shift を押しながら引いたとき) */
function straightDelta(dx, dy, straight) {
  if (!straight) { return { dx: dx, dy: dy }; }
  return Math.abs(dx) >= Math.abs(dy) ? { dx: dx, dy: 0 } : { dx: 0, dy: dy };
}

/** 矢印キー 1 回の移動量。矢印以外のキーは `null` */
function arrowDelta(key, shift) {
  if (!Object.prototype.hasOwnProperty.call(ARROW_DIRS, key)) { return null; }
  var dir = ARROW_DIRS[key];
  var step = shift ? MOVE_STEP_SHIFT_PT : MOVE_STEP_PT;
  return { dx: dir[0] * step, dy: dir[1] * step };
}

function initMove(deps) { ui = deps; }

/** 表示中のページのデータ (`pageSvg` の応答)。取り直している間は `undefined` */
function pageData() {
  var pg = S.PAGES[S.page];
  return pg && S.svgCache[svgKey(pg.fileIndex, pg.pageInFile)];
}

/** 文言や書体を直せる文字の id。取り直している間は `null` */
function editableTextIds() { var d = pageData(); return d ? d.textIds : null; }

/** 動かせないページ (スキャン・OCR 文字層) か。文字を選んで直すことと削除だけができる */
function isBlockedPage() { return !!S.moveBlocked[S.page]; }

/** 今のページで選んでいる要素の id。前のページの選択は含めない */
function selectedIds() { var s = currentSel(); return s ? s.elIds.slice() : []; }

/** 選ぼうとしている要素の id。応答を待っている選択があればそれ、無ければ今の選択 */
function pendingIds() {
  if (wantedKey !== pkey() || !isMoveActive()) { wantedIds = null; } // 別のページや手順で選びかけたもの
  return wantedIds || selectedIds();
}

/** 選択 `sel` を囲んだ範囲。文字が囲んだときの場所に無ければ空 (元の場所の線を、もう切らないように) */
function areasOf(sel) {
  if (!sel || !sel.textBox) { return []; }
  return sel.homes.some(function (h) { return sameBox(h, sel.textBox); }) ? sel.areas : [];
}

function sameBox(a, b) {
  return ["x", "y", "w", "h"].every(function (k) { return Math.abs(a[k] - b[k]) < SAME_BOX_PT; });
}

/** 選択に足す・外すときに引き継ぐ、囲んだ範囲。文字が囲んだ場所にいるか分からない間 (移動の応答待ち、
 *  取り消しの描き直し待ち) は引き継がない */
function pendingAreas() {
  pendingIds();
  if (wantedIds) { return wantedKeep.homes && !wantedKeep.stays ? [] : wantedKeep.areas || []; }
  return sending ? [] : areasOf(currentSel());
}

/** サーバの応答の箱を選択に入れる。`reflow` は、行を分け直せるか */
function setBoxes(sel, res) {
  sel.limit = res.bbox;
  sel.moveBox = res.moveBox;
  sel.textBox = res.textBox;
  sel.reflow = res.reflow;
}

/** 描き直しをはさんで同じ要素を選び直すときに、引き継ぐもの (`reselect` の `keep`) */
function keptOfSel() {
  pendingIds();
  return wantedIds ? wantedKeep : currentSel() || {};
}

/** 応答を待つ間のキーやクリックが見る、選びかけの id と、引き継ぐもの (`keep`) を覚える */
function reserve(ids, keep) { wantedIds = ids; wantedKeep = keep || {}; wantedKey = pkey(); }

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
  if (scaling) { endScalePreview(scaling); }
  S.moveSel = null;
  selKey = null;
  wantedIds = null;
  selSeq++; // 応答待ちの選択も捨てる
  drag = null;
  scaling = null;
  if (ui) { ui.host.querySelectorAll(".move-box").forEach(function (b) { b.remove(); }); }
  syncClipButtons();
}

/** 上の帯の「貼り付け」「ページの向き」と、% の欄の可否を合わせる。「貼り付け」は置き場があるときだけ出す
 *  (選んだものへの操作は右のパネルにあり、出し分けは `app.js` の `syncPanel` が決める) */
function syncClipButtons() {
  var blocked = S.phase === 3 && isBlockedPage();
  var noSel = !currentSel() || blocked;
  var paste = document.getElementById("btn-paste");
  paste.hidden = !S.clipboard;
  paste.disabled = blocked;
  paste.title = blocked ? "スキャンした画像のページには貼り付けられません。" : "切り取り・コピーした要素をこのページへ貼り付ける（Ctrl+V）";
  var pinned = (currentSel() || {}).pinned || {};
  [["turn-left", "左"], ["turn-right", "右"]].forEach(function (pair) {
    var b = document.getElementById(pair[0]);
    b.disabled = blocked;
    b.title = blocked ? BLOCKED_TURN_MSG : "ページを中身ごと" + pair[1] + "へ 90 度回す";
  });
  document.getElementById("scale-w").disabled = noSel || !!pinned.x;
  document.getElementById("scale-h").disabled = noSel || !!pinned.y;
  if (noSel) { resetPercent(); }
  // 選択が変わる経路はすべてここを通る。「削除」の可否と文字の欄を合わせる
  if (ui) { ui.onSelection(); }
}

/** % の欄を 100 へ戻す (欄は今の大きさに対する比なので、当て終えたら 100 が今の大きさになる) */
function resetPercent() {
  ["scale-w", "scale-h"].forEach(function (id) {
    var i = document.getElementById(id); if (i) { i.value = "100"; }
  });
}

function isMoveActive() { return S.phase === 3 && S.tool === "move"; }

// 書体を読み終えたときの置き直し (`app.js` の `replaceAfterFonts`)。ドラッグや拡大縮小の途中と、
// 離してから確定の応答が届くまで (`settling`) は、つかんでいる枠やプレビューを消さないよう置き直さ
// ない (確定の後の描き直しで正しい位置に置かれる)
function refitMoveOverlay() {
  if (drag || scaling || settling > 0) { return; }
  drawMoveOverlay();
}

/** 「選んで編集」の間だけ、選択中の外接矩形に選択枠を重ねる。呼ぶたびに描き直す */
function drawMoveOverlay() {
  var host = ui.host;
  host.querySelectorAll(".move-box").forEach(function (b) { b.remove(); });
  host.classList.remove(SCALING_CLASS);
  if (!isMoveActive()) { S.moveSel = null; syncClipButtons(); return; }
  var sel = currentSel();
  var svgEl = host.querySelector("svg");
  if (sel && svgEl) { sel.pinned = pinnedAxes(snapshotNodes(svgEl, sel.elIds), sel.limit); }
  syncClipButtons();
  if (!sel || !svgEl) { return; }
  // 枠は描き直すたびに SVG のノードから測る (貼り付けた直後の選択はまだ `bbox` を持たない)
  sel.bbox = nodesBBox(svgEl, sel.elIds);
  if (!sel.bbox) { clearMoveSel(); return; }
  if (sel.reflow) { sel.bbox.x = sel.limit.x; sel.bbox.w = sel.limit.w; }
  var box = document.createElement("div");
  box.className = "move-box";
  box.classList.toggle("fixed", isBlockedPage());
  if (!isBlockedPage()) { addHandles(box, sel.pinned); }
  host.appendChild(box);
  placeBox(box, sel.bbox, svgEl);
  box.addEventListener("mousedown", function (e) {
    e.stopPropagation(); e.preventDefault();
    startDrag(e, box, svgEl);
  });
  box.addEventListener("click", function (e) { e.stopPropagation(); });
  box.querySelectorAll(".h").forEach(function (h) {
    h.addEventListener("mousedown", function (e) {
      e.stopPropagation(); e.preventDefault();
      startScale(e, h.dataset.corner, box, svgEl);
    });
  });
}

/** 選択枠につまみを付ける。伸ばせない軸があれば、伸ばせる向きの辺のつまみだけにする */
function addHandles(box, pinned) {
  box.innerHTML = (pinned.x || pinned.y ? "" : CORNER_HANDLES_HTML) + EDGE_HANDLES_HTML;
  if (pinned.x) { box.querySelectorAll(".h.e, .h.w").forEach(function (h) { h.remove(); }); }
  if (pinned.y) { box.querySelectorAll(".h.n, .h.s").forEach(function (h) { h.remove(); }); }
}

/** 矢印キーの移動が残っていれば、全部済んでから `run` を呼ぶ (途中に入ると、残りが違う位置に当たる)。
 *  前の 1 回が失敗しても続ける */
function afterMoves(run) { keyQueue = keyQueue.catch(function () {}).then(run); return keyQueue; }

/** 右のパネルの「回転」。押すたびに時計回りに 90 度回す */
function turnSel() { afterMoves(commitTurn); }

/** `rotateElements` を送って描き直す。紙に収まらなければ知らせ、選択は残す */
async function commitTurn() {
  var sel = currentSel(); if (!sel) { return; }
  var res = await sendEdit("rotateElements", { elIds: sel.elIds }, "回せませんでした");
  if (!res) { return; }
  if (!res.turned) { toast(TOO_LONG_MSG); return; }
  if (S.moveSel === sel) { setBoxes(sel, res); }
  await ui.afterEdit();
}

/** 選択枠を置く。辺がつまみより短い間は印を付け、まわりの行を覆わないようつまみを減らす
 *  (`styles.css`。引いている間に掴んだつまみが消えないよう、DOM からは外さない)。
 *  線は元から長さの向きの 2 つしか無いので減らさない */
function placeBox(box, rect, svgEl) {
  placeRect(box, rect, svgEl, ui.host);
  var r = box.getBoundingClientRect(), all = !!box.querySelector(".h.se");
  box.classList.toggle("narrow", all && r.width < HANDLE_PX);
  box.classList.toggle("short", all && r.height < HANDLE_PX);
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

/** 描かれた要素のうち、`keep(画面の箱, id)` が真のものの id。大きさの無いノードは除く */
function drawnIds(svgEl, keep) {
  var ids = [];
  svgEl.querySelectorAll("[data-el]").forEach(function (n) {
    var r = n.getBoundingClientRect(), id = +n.getAttribute("data-el");
    if ((r.width || r.height) && keep(r, id)) { ids.push(id); }
  });
  return ids;
}

/** 描かれた大きさがページ座標の矩形 `rect` に完全に入る要素の id */
function drawnIdsInRect(svgEl, rect) {
  return drawnIds(svgEl, function (r) {
    var a = clientToPage(svgEl, r.left, r.top), b = clientToPage(svgEl, r.right, r.bottom);
    return a.x >= rect.x && a.y >= rect.y && b.x <= rect.x + rect.w && b.y <= rect.y + rect.h;
  });
}

/** `selectRegion` を引いて選択にする。0 件なら選択を解いて false。`keep` は引き継ぐもの: `areas`
 *  (囲んだ範囲)、`homes` (囲んだときの文字の箱。省けば今の箱。`stays` が真なら今の箱も足す)、
 *  `frames` (付いてきた枠。引き直した選択に残っている分だけ) */
async function requestSel(args, keep) {
  var pg = S.PAGES[S.page];
  var key = pkey(), seq = ++selSeq;
  var sent = wantedIds;
  var res;
  try {
    res = await ui.rpc("selectRegion", Object.assign(pageArgs(pg), args));
  } catch (err) {
    if (wantedIds === sent) { wantedIds = null; }
    toast(errText(err, "選択できませんでした"), "error");
    return true;
  }
  // 取得中にページかツールが変わったか、別の選択を始めていたら捨てる
  if (seq !== selSeq || key !== pkey() || !isMoveActive()) {
    if (wantedIds === sent) { wantedIds = null; }
    return true;
  }
  if (!res.elIds.length) { clearMoveSel(); return false; }
  if (wantedIds === sent) { wantedIds = null; } // 待つ間に次を予約していたら、その分は残す
  var frames = (keep.frames || []).filter(function (id) { return res.elIds.indexOf(id) >= 0; });
  var homes = keep.homes || [];
  if (!keep.homes || keep.stays) { homes = homes.concat(res.textBox ? [res.textBox] : []); }
  S.moveSel = { elIds: res.elIds, bbox: null, frames: frames, areas: keep.areas || [], homes: homes };
  setBoxes(S.moveSel, res);
  selKey = key;
  drawMoveOverlay();
  return true;
}

/** ラバーバンドで引いた範囲 (ページ座標) に、見た目かモデルの箱が完全に入る要素を選ぶ。
 *  `additive` なら今の選択に足す */
async function selectInRegion(rect, additive) {
  if (isBlockedPage()) { toast(BLOCKED_REGION_MSG); return; }
  var ids = drawnIdsInRect(ui.host.querySelector("svg"), rect);
  var areas = [rect];
  if (additive) { areas = pendingAreas().concat(areas); ids = ids.concat(pendingIds()); }
  if (ids.length) { reserve(ids, { areas: areas }); }
  if (!(await requestSel({ rect: rect, drawnIds: ids }, { areas: areas }))) { toast(NO_ELEMENTS_MSG); }
}

/** 描かれた箱 `r` が、ページ `page` の大半を覆う背景か */
function isBackdrop(r, page) {
  return r.width * r.height >= page.width * page.height * BACKDROP_AREA_RATIO;
}

/** Ctrl+A: 表示中のページの要素を全部選ぶ。適用していない入力があるときは、消さないよう何もしない */
function selectAll() {
  var svgEl = ui.host.querySelector("svg");
  if (!isMoveActive() || !svgEl || ui.hasPendingText()) { return; }
  var page = svgEl.getBoundingClientRect(), texts = editableTextIds() || [];
  var ids = drawnIds(svgEl, function (r, id) {
    return !isBackdrop(r, page) && (!isBlockedPage() || texts.indexOf(id) >= 0);
  });
  if (ids.length) { reselect(ids); }
  else if (isBlockedPage()) { toast(BLOCKED_CLICK_MSG); }
}

/** 画面の点の下にある、クリックで選ぶ要素の id (上から順に見る)。無ければ `null`。
 *  置換した文字などは `<g data-el>` で包まれていて、点に当たるのは中の要素なので祖先をたどる。
 *  動かせないページでは直せる文字を先に選び、無ければ元の要素を選ぶ (消すことだけができる) */
function hitElement(x, y) {
  var svgEl = ui.host.querySelector("svg"); if (!svgEl) { return null; }
  var page = svgEl.getBoundingClientRect();
  var texts = editableTextIds() || [];
  var ids = [];
  document.elementsFromPoint(x, y).forEach(function (hit) {
    var n = svgEl.contains(hit) ? hit.closest("[data-el]") : null;
    if (n && !isBackdrop(n.getBoundingClientRect(), page)) { ids.push(+n.getAttribute("data-el")); }
  });
  if (!ids.length) { return null; }
  var editable = isBlockedPage() ? ids.find(function (id) { return texts.indexOf(id) >= 0; }) : undefined;
  return editable === undefined ? ids[0] : editable;
}

/** 要素 1 つを選び直す。`additive` なら今の選択に足し、入っていれば外す */
function pickElement(id, additive) {
  var ids = [id], areas = [];
  if (additive) {
    var base = pendingIds();
    areas = pendingAreas();
    ids = base.indexOf(id) < 0 ? base.concat(id) : base.filter(function (x) { return x !== id; });
  }
  if (!ids.length) { clearMoveSel(); return; }
  reselect(ids, undefined, { areas: areas });
}

/** 文字の欄 (`text-edit.js`) が見る選択の id。移動で付いてきた枠 (`frames`) は除く。表の文字を
 *  1 つ動かすと選択は文字と枠 4 本になるが、文字 1 つを選んだときと同じく欄を出したままにする */
function textFormIds() {
  var s = currentSel(); if (!s) { return []; }
  var frames = s.frames || [];
  return s.elIds.filter(function (id) { return frames.indexOf(id) < 0; });
}

/** 今の選択を、囲んだ範囲と付いてきた枠の覚えごと引き直す (文字の欄で直して、行の数や箱が変わったとき)。
 *  `mark` は `reselect` と同じ */
function refreshSel(mark) {
  var s = currentSel(); if (!s) { return; }
  var stays = areasOf(s).length > 0; // 直して箱が変わっても、囲んだ場所にいる
  reselect(s.elIds.slice(), mark, { areas: s.areas, homes: s.homes, frames: s.frames, stays: stays });
}

/** 選択を変えた回数。描き直しを待つ前に控え、待った後の `reselect` に渡す */
function selectionMark() { return selSeq; }

/** id の並びを選択にする。矢印キーの残りが新しい選択に当たらないよう、同じ待ち行列に載せる。
 *  `mark` を渡すと、控えた後に利用者が選び直していたら何もしない。`keep` は引き継ぐ
 *  もの (`requestSel`)。省けば何も引き継がない */
function reselect(ids, mark, keep) {
  if (!ids.length || !isMoveActive() || (mark !== undefined && mark !== selSeq)) { return; }
  reserve(ids, keep);
  // 番号は予約した時点で採る。待っている間に選択を解いたり、別の選択を始めたりしたら引かない
  var key = pkey(), seq = ++selSeq;
  afterMoves(function () {
    if (seq === selSeq && key === pkey() && isMoveActive()) { return requestSel({ drawnIds: ids }, keep || {}); }
    if (wantedIds === ids) { wantedIds = null; } // ページや道具が変わった。使わない予約を残さない
  });
}

/** ページのクリック。要素なら選び (道具なしなら「選んで編集」に替える)、空白なら選択を解く
 *  (適用していない入力があるときは残す) */
function clickSelect(e) {
  var additive = e.ctrlKey || e.shiftKey;
  var id = hitElement(e.clientX, e.clientY);
  if (id !== null) {
    if (!isMoveActive()) { ui.useMoveTool(); }
    pickElement(id, additive);
    return;
  }
  if (additive || ui.hasPendingText()) { return; }
  clearMoveSel();
  if (isBlockedPage()) { toast(BLOCKED_CLICK_MSG); }
}

// 選択枠の mousedown。選んだ要素の SVG ノードと、それが元から持つ `transform` を覚えておく
// (プレビューの平行移動は元の変換の外側に足し、離したら元へ戻す)。
function startDrag(e, box, svgEl) {
  var sel = currentSel(); if (!sel) { return; }
  resetPercent(); // 確定していない % は捨てる (残すと、離したあとに欄から当たってしまう)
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

/** 選んだ要素への操作を送る。失敗したら `failed` を知らせ、選択を解いて `null` を返す (選んでいた要素が
 *  消えた等で送れない選択を持ち続けると、次の操作も同じ理由で失敗する) */
async function sendEdit(method, args, failed) {
  try {
    return await ui.rpc(method, pageArgs(S.PAGES[S.page], args));
  } catch (err) {
    toast(errText(err, failed), "error");
    clearMoveSel();
    return null;
  }
}

/** `moveElements` を送り、実際に動いた量だけ選択枠をずらして再描画する。
 *  動いたら true。失敗・量が 0 のときは false (呼び出し側がプレビューを戻す)。
 *  表の中の文字ならセルの枠を、囲んで選んだなら囲んだ範囲の線を、サーバが一緒に動かして `elIds` で
 *  返すので、選択へ加える
 *  (加えないと、続けて削除や拡大縮小をしたときに枠が置き去りになる)。ドラッグ中のプレビューは
 *  選んでいた要素だけで、枠は離したときに付いてくる。`noFrames` (Alt を押しながら) なら枠を付けず、
 *  前に付いてきた枠 (`frames`) も動かさずに選択から外す */
async function commitMove(dx, dy, noFrames) {
  var sel = currentSel(); if (!sel) { return false; }
  var ids = noFrames ? textFormIds() : sel.elIds;
  if (!ids.length) { ids = sel.elIds; } // 付いてきた枠だけを選んでいるときは、それを動かす
  var args = { elIds: ids, dx: dx, dy: dy, noFrames: !!noFrames, areas: areasOf(sel) };
  sending = true;
  var res;
  try {
    res = await sendEdit("moveElements", args, "移動できませんでした");
  } finally {
    sending = false;
  }
  if (!res) { return false; }
  if (!res.dx && !res.dy) { return false; }
  // 待つ間に選択が解かれていなければ、選択を保ったまま枠を動いた先へ
  if (S.moveSel === sel) {
    if (ids !== sel.elIds) { sel.elIds = ids; sel.frames = []; }
    var frames = res.elIds.filter(function (id) { return sel.elIds.indexOf(id) < 0; });
    if (frames.length) {
      sel.elIds = sel.elIds.concat(frames);
      sel.frames = (sel.frames || []).concat(frames);
    }
    setBoxes(sel, res);
  }
  await ui.afterEdit();
  return true;
}

/** つまみの mousedown。つまみは枠の外にあるので、掴んだ点と枠の角・辺の差 (`off`) を覚えて差し引く
 *  (引かないと、掴んだ瞬間に差の分だけ大きさが跳ぶ) */
function startScale(e, handle, box, svgEl) {
  var sel = currentSel(); if (!sel) { return; }
  resetPercent();
  var r = box.getBoundingClientRect();
  var off = {
    x: e.clientX - (handle.indexOf("e") >= 0 ? r.right : r.left),
    y: e.clientY - (handle.indexOf("s") >= 0 ? r.bottom : r.top),
  };
  var reflow = !!sel.reflow && (handle === "e" || handle === "w");
  scaling = { handle: handle, off: off, nodes: snapshotNodes(svgEl, sel.elIds), box: box, svgEl: svgEl, m: null, reflow: reflow };
  ui.host.classList.add(SCALING_CLASS);
}

function endScalePreview(d) {
  restoreNodes(d.nodes);
  ui.host.classList.remove(SCALING_CLASS);
}

/** 選択枠を `m` で写した矩形 */
function scaledFrame(r, m) {
  return { x: m.ox + (r.x - m.ox) * m.sx, y: m.oy + (r.y - m.oy) * m.sy, w: r.w * m.sx, h: r.h * m.sy };
}

/** `scaleElements` を送って再描画する。当たった比を返す (失敗・変化なしは `null`) */
async function commitScale(m) {
  var sel = currentSel(); if (!sel) { return null; }
  var res = await sendEdit("scaleElements", { elIds: sel.elIds, ox: m.ox, oy: m.oy, sx: m.sx, sy: m.sy }, "拡大縮小できませんでした");
  if (!res) { return null; }
  if (res.sx === 1 && res.sy === 1) { return res; }
  if (S.moveSel === sel) { setBoxes(sel, res); }
  await ui.afterEdit();
  return res;
}

/** 枠の横の範囲 `frame` を `reflowText` で送り、行を分け直して描き直す。失敗したら false。
 *  元の行をつないだときは、残った 1 つが選択になる */
async function commitReflow(frame) {
  var sel = currentSel(); if (!sel) { return false; }
  var res = await sendEdit("reflowText", { elIds: sel.elIds, x0: frame.x, x1: frame.x + frame.w }, "行を分け直せませんでした");
  if (!res) { return false; }
  if (S.moveSel === sel) { sel.elIds = res.elIds; setBoxes(sel, res); }
  await ui.afterEdit();
  if (res.joined) { toast(res.joined + " 行を 1 つにつなぎました（Ctrl+Z で戻せます）"); }
  return true;
}

/** つまみのドラッグ。起動時に一度だけ張る */
function installScaleDrag() {
  window.addEventListener("mousemove", function (e) {
    if (!scaling || !S.moveSel) { return; }
    var d = scaling, sel = S.moveSel;
    var p = clientToPage(d.svgEl, e.clientX - d.off.x, e.clientY - d.off.y);
    d.m = scaleFromHandle(sel.bbox, sel.limit, d.handle, p, pageSizeOf(d.svgEl));
    S.dragMoved = true;
    if (!d.reflow) { previewScale(d.nodes, d.m); }
    placeBox(d.box, scaledFrame(sel.bbox, d.m), d.svgEl);
  });
  window.addEventListener("mouseup", async function () {
    var d = scaling; if (!d) { return; }
    scaling = null;
    var sel = S.moveSel, to = d.m && sel ? scaledFrame(sel.bbox, d.m) : null;
    // 手ブレ程度の動きは移動と同じくクリック扱い (`JITTER_EPS_PT`)
    var still = !to || (Math.abs(to.w - sel.bbox.w) < JITTER_EPS_PT && Math.abs(to.h - sel.bbox.h) < JITTER_EPS_PT);
    var done = false;
    settling++;
    try {
      if (!still && d.reflow) {
        done = await commitReflow(to);
      } else if (!still) {
        var res = await commitScale(d.m);
        done = !!res && (res.sx !== 1 || res.sy !== 1);
      }
    } finally {
      settling--;
    }
    if (!done) {
      endScalePreview(d);
      drawMoveOverlay();
    }
  });
}

/** % の欄の値を当てる。基準は選択枠の左上。ページに収めるため丸められたら、当たった大きさを知らせる */
async function applyPercent() {
  var sel = currentSel(); if (!sel || !sel.bbox || drag || scaling) { return; }
  var ratio = ["scale-w", "scale-h"].map(function (id) {
    var i = document.getElementById(id), v = parseFloat(i.value);
    return isNaN(v) ? 1 : Math.max(+i.min, Math.min(+i.max, v)) / 100;
  });
  resetPercent();
  if (ratio[0] === 1 && ratio[1] === 1) { return; }
  var res = await commitScale({ ox: sel.bbox.x, oy: sel.bbox.y, sx: ratio[0], sy: ratio[1] });
  if (!res) { return; }
  if (Math.abs(res.sx - ratio[0]) < 0.005 && Math.abs(res.sy - ratio[1]) < 0.005) { return; }
  var pct = [res.sx, res.sy].map(function (v) { return Math.round(v * 100); });
  var grew = ratio[0] > res.sx || ratio[1] > res.sy;
  toast((grew ? "ページに収まる大きさ" : "小さくできる限度") + "（幅 " + pct[0] + "%・高さ " + pct[1] + "%）にしました");
}

/** % の欄。起動時に一度だけ張る。確定は Enter か、欄のまとまりを離れたとき。
 *  `change` は矢印キーで増減するたびに飛ぶので使わない。幅から高さへ移る間も確定しない
 *  (確定すると描き直しがフォーカスを外し、高さを続けて入れられない) */
function wireScaleOpts() {
  var opts = document.getElementById("scale-opts");
  opts.addEventListener("focusout", function (e) {
    if (opts.contains(e.relatedTarget)) { return; }
    keyQueue = keyQueue.catch(function () {}).then(applyPercent);
  });
  // Enter で確定したら欄を離れる (続く Ctrl+Z や矢印キーが、欄でなく選んだ要素に効くように)
  opts.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.target.blur(); } });
}

/** 選択枠のドラッグ。起動時に一度だけ張る (多重登録防止) */
function installMoveDrag() {
  window.addEventListener("mousemove", function (e) {
    if (!drag || !S.moveSel || isBlockedPage()) { return; }
    var a = clientToPage(drag.svgEl, drag.origin.x, drag.origin.y);
    var b = clientToPage(drag.svgEl, e.clientX, e.clientY);
    var sz = pageSizeOf(drag.svgEl);
    var bb = S.moveSel.bbox;
    var delta = straightDelta(b.x - a.x, b.y - a.y, e.shiftKey);
    drag.delta = clampDelta(S.moveSel.moveBox, delta.dx, delta.dy, sz.w, sz.h);
    S.dragMoved = true;
    previewDelta(drag, drag.delta);
    placeRect(drag.box, { x: bb.x + drag.delta.dx, y: bb.y + drag.delta.dy, w: bb.w, h: bb.h }, drag.svgEl, ui.host);
  });
  window.addEventListener("mouseup", async function (e) {
    var d = drag; if (!d) { return; }
    drag = null;
    // 手ブレ程度の動きはクリック扱い。送ると変化の小さい 1 段が Undo に積まれ、次の Ctrl+Z が
    // 何も起きないように見える (`rect-overlay.js` と同じしきい値)。
    if (Math.abs(d.delta.dx) < JITTER_EPS_PT && Math.abs(d.delta.dy) < JITTER_EPS_PT) {
      resetPreview(d);
      drawMoveOverlay();
      // 枠の中のクリックは、その下の要素を選び直す (囲んだ中の 1 つだけを選べるように)。
      // すき間なら選択を保つ。枠を描き直したので、このあとに `click` は飛ばない
      var id = hitElement(e.clientX, e.clientY), additive = e.ctrlKey || e.shiftKey, ids = selectedIds();
      if (id !== null && (additive || ids.length !== 1 || ids[0] !== id)) { pickElement(id, additive); }
      else if (id !== null) { currentSel().areas = []; } // クリックで選び直したのと同じ
      return;
    }
    var moved = false;
    settling++;
    try {
      moved = await commitMove(d.delta.dx, d.delta.dy, e.altKey);
    } finally {
      settling--;
    }
    if (!moved) {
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
    await ui.rpc(spec.method, pageArgs(pg, { elIds: sel.elIds, areas: areasOf(sel) }));
  } catch (err) {
    toast(errText(err, spec.failMsg), "error");
    return;
  }
  // サーバの `state.clipboard` と同じ形の写しを持つ (取り直すと SVG を描き直すことになる)
  S.clipboard = { kind: kind, fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elIds: sel.elIds.slice() };
  paintCutMarks(ui.host.querySelector("svg"));
  syncClipButtons();
}

// 切り取り・コピー・貼り付けは、矢印キーの移動が済んでから行う (残りの移動が、貼ったものに当たる)
function cutSel() { return afterMoves(function () { return putOnClipboard("cut"); }); }
function copySel() { return afterMoves(function () { return putOnClipboard("copy"); }); }
function pasteHere() { return afterMoves(paste); }

/** 置き場の要素を表示中のページへ貼り、貼った要素を移動の選択にする (すぐ動かせるように)。
 *  外接矩形は描き直した SVG から測る (`drawMoveOverlay`)。 */
async function paste() {
  if (!S.clipboard) { return; }
  if (!isMoveActive()) { ui.useMoveTool(); } // 貼ったものを選ぶのは「選んで編集」だけ
  var pg = S.PAGES[S.page];
  var key = pkey();
  var res;
  try {
    res = await ui.rpc("pasteElements", pageArgs(pg));
  } catch (err) {
    toast(errText(err, "貼り付けられませんでした"), "error");
    // 元の要素が消えていたときはサーバが置き場を消しているので、`state` を取り直して合わせる
    await ui.afterEdit();
    return;
  }
  clearMoveSel();
  if (res.elIds.length && key === pkey()) {
    S.moveSel = { elIds: res.elIds, bbox: null, areas: [], homes: [] };
    setBoxes(S.moveSel, res);
    selKey = key;
  }
  await ui.afterEdit();
}

/** 置き場を空にする (切り取り待ちの Esc・手順 3 を離れる・カラーとグレーの切り替え)。サーバの応答は待たない
 *  (後に送る `state` は、`rpc.js` がこの応答を待ってから送るので、空の置き場を返す)。 */
function dropClipboard() {
  if (!S.clipboard) { return; }
  S.clipboard = null;
  if (!ui) { return; }
  paintCutMarks(ui.host.querySelector("svg"));
  syncClipButtons();
  ui.rpc("clearClipboard").catch(function (err) {
    toast(errText(err, "置き場を空にできませんでした"), "error");
  });
}

/** 表示中のページの切り取り待ちの要素に印 (`.cut-pending`) を付け、それ以外から外す */
function paintCutMarks(svgEl) {
  if (!svgEl) { return; }
  svgEl.querySelectorAll("." + CUT_MARK_CLASS).forEach(function (n) { n.classList.remove(CUT_MARK_CLASS); });
  var c = S.clipboard, pg = S.PAGES[S.page];
  if (!c || c.kind !== "cut" || !pg) { return; }
  if (c.fileIndex !== pg.fileIndex || c.pageInFile !== pg.pageInFile) { return; }
  c.elIds.forEach(function (id) {
    var n = svgEl.querySelector('[data-el="' + id + '"]');
    if (n) { n.classList.add(CUT_MARK_CLASS); }
  });
}

/** 手順 3 の Ctrl+X / Ctrl+C / Ctrl+V (`key` は小文字の "x" | "c" | "v")。扱ったら true。切り取りとコピーは
 *  「選んで編集」の選択があるとき、貼り付けは「貼り付け」ボタンを押せるときに、どの道具でも効く。
 *  選択や置き場が無いときは扱わず、ブラウザ標準のコピー・貼り付けに任せる。 */
function handleClipKey(key) {
  if (S.phase !== 3 || isBlockedPage()) { return false; }
  if ((key === "x" || key === "c") && isMoveActive() && currentSel()) {
    if (key === "x") { cutSel(); } else { copySel(); }
    return true;
  }
  if (key === "v" && S.clipboard) { pasteHere(); return true; }
  return false;
}

/** Esc: 移動の選択を外し、切り取り待ちの置き場も消す。コピーの置き場は残す (何度でも貼れる
 *  ので、Esc で選択を外しても次のページで貼れるようにする)。どちらも無ければ扱わない */
function escapeMove() {
  var handled = false;
  if (currentSel() || wantedIds) { clearMoveSel(); handled = true; }
  if (S.clipboard && S.clipboard.kind === "cut") { dropClipboard(); handled = true; }
  return handled;
}

/** 「選んで編集」のキー操作 (矢印キー・Esc)。切り取りをやめる Esc は、貼り付けと同じくどの道具でも効く。扱ったら true (呼び出し側が既定動作を止める)。
 *  Alt+矢印キーは文字だけを動かす (Alt+← の「戻る」は、選択があるときだけ止める)。Alt だけを押したときも
 *  選択があれば止める (離したときに、フォーカスがブラウザのメニューへ移らないように)。
 *  入力欄にフォーカスがあるかの判定は呼び出し側 (`app.js`) が先に済ませる。 */
function handleMoveKey(e) {
  if (S.phase !== 3) { return false; }
  if (e.ctrlKey || e.metaKey) { return false; } // ブラウザの操作を奪わない
  // Esc は選択が無くても切り取り待ちを消すのに使う (ページを移ると選択は外れるが、置き場は残る)
  if (e.key === "Escape" && !e.altKey) { return escapeMove(); }
  if (!isMoveActive()) { return false; }
  var sel = currentSel();
  // 貼り付け直後は外接矩形がまだ無い (描き直しで測る)。その間の矢印キーは何もしない
  if (!sel || !sel.bbox || isBlockedPage()) { return false; }
  if (e.key === "Alt") { return true; }
  var d = arrowDelta(e.key, e.shiftKey);
  if (!d) { return false; }
  // ドラッグ中の矢印キーは握り潰す。送ると再描画が入り、続く mouseup が古いノードと古い
  // 外接矩形を前提にもう 1 回移動を送ってしまう
  if (drag || scaling) { return true; }
  afterMoves(function () { return commitMove(d.dx, d.dy, e.altKey); });
  return true;
}

export {
  MOVE_STEP_PT, MOVE_STEP_SHIFT_PT, clampDelta, arrowDelta, straightDelta,
  initMove, turnSel, drawMoveOverlay, refitMoveOverlay, installMoveDrag, installScaleDrag, wireScaleOpts, selectInRegion, selectAll, clickSelect, reselect, reserve, selectionMark, selectedIds, textFormIds, refreshSel, pendingIds, keptOfSel,
  editableTextIds, isMoveActive, afterMoves, resetPercent, clearMoveSel, handleMoveKey,
  cutSel, copySel, pasteHere, dropClipboard, paintCutMarks, handleClipKey, syncClipButtons,
};
