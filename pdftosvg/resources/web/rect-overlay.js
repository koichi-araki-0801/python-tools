// =============================================================================
// rect-overlay.js — ページ上の矩形を HTML の箱で重ね、移動・角ハンドル伸縮させる共通部分
// =============================================================================
// 手順 3 の「文字追加」と「枠線」は、置いた矩形を後から選び・動かし・大きさを変える。共通の動きは
// `createRectOverlay` が持ち、違い (どの一覧を取るか、選んだとき入力欄に何を映すか) だけを `opts` で渡す。
// 座標はサーバの一覧から取り (表示中の SVG からは拾わない)、ドラッグ中は箱だけを動かして、離したときに
// 1 回だけ更新を送る。
import { errText, toast } from "./dom.js";
import { clientToPage, copyRect, pageSizeOf, clampToPage, placeRect, MIN_SIZE_PT, JITTER_EPS_PT, resizeFromPointer, CORNER_HANDLES_HTML } from "./geometry.js";
import { S, pageArgs } from "./state.js";

/** 2 矩形が `JITTER_EPS_PT` 未満の差しか無いか (クリックの手ブレとみなせるか) */
function rectsNearlyEqual(a, b) {
  return (
    Math.abs(a.x - b.x) < JITTER_EPS_PT && Math.abs(a.y - b.y) < JITTER_EPS_PT &&
    Math.abs(a.w - b.w) < JITTER_EPS_PT && Math.abs(a.h - b.h) < JITTER_EPS_PT
  );
}

/** ドラッグ `d` の矩形を、大きさを保ったまま画面の点 (x, y) まで動かしたもの。ページの中に収める */
function movedRect(svgEl, d, x, y) {
  var a = clientToPage(svgEl, d.origin.x, d.origin.y), b = clientToPage(svgEl, x, y);
  var sz = pageSizeOf(svgEl), r = d.orig;
  return {
    x: Math.max(0, Math.min(r.x + (b.x - a.x), sz.w - r.w)),
    y: Math.max(0, Math.min(r.y + (b.y - a.y), sz.h - r.h)),
    w: r.w, h: r.h,
  };
}

/** 一覧の 1 件 `item` の箱。箱を押すと移動、角のつまみを押すと伸縮のドラッグを始める */
function createBox(opts, item) {
  var box = document.createElement("div");
  box.className = opts.boxClass + (item.elId === opts.getSel() ? " sel" : "");
  box.dataset.elId = item.elId;
  box.innerHTML = CORNER_HANDLES_HTML;
  function startDrag(e, mode, corner) {
    e.stopPropagation(); e.preventDefault();
    opts.setDrag({
      mode: mode, corner: corner, elId: item.elId, rect: copyRect(item.rect), orig: copyRect(item.rect),
      origin: { x: e.clientX, y: e.clientY }, box: box, moved: false, item: item,
    });
  }
  box.querySelectorAll(".h").forEach(function (h) {
    h.addEventListener("mousedown", function (e) { startDrag(e, "resize", h.dataset.corner); });
  });
  box.addEventListener("mousedown", function (e) { startDrag(e, "move", null); });
  box.addEventListener("click", function (e) { e.stopPropagation(); });
  return box;
}

/** 1 種類の矩形オーバーレイを作る。返り値の `draw` / `installDrag` / `clearSel` を呼び出し側が使う。
 *  `opts` の必須キー:
 *  - `ui`: `{ rpc, afterEdit, pageOf, syncSelected, blurTextEntry }`。
 *  - `boxClass`: 箱要素へ付ける CSS クラス名 (`border-box` / `cover-box` 等)。
 *  - `isActive`: `() => boolean` — いまこのオーバーレイを描くべきか。false なら `draw()` は選択を
 *    解くだけで RPC を呼ばない。渡し忘れると `draw()` の中で TypeError になり、呼び出し側が
 *    await しないため無音で止まる。
 *  - `listRpc` / `listKey`: 一覧取得 RPC の名前と、応答オブジェクトから配列を取り出すキー。
 *  - `updateRpc`: ドラッグ確定 (移動・伸縮) を送る RPC の名前。
 *  - `getSel` / `setSel`: 選択中の要素 id の読み書き (`S.borderSel` 等への橋渡し)。
 *  - `getDrag` / `setDrag`: ドラッグ中の状態の読み書き。
 *  - `onSelect`: `(item | null) => void` — 選択が変わるたびに呼ばれ、入力欄への反映を担う。 */
function createRectOverlay(opts) {
  var ui = opts.ui;
  // draw() の世代。同じページで draw() が重なったとき、後から出した要求の応答が先に届くと、
  // 遅れて届いた古い一覧で箱を作り直してしまう (draw() は冒頭で箱を全部消すので、古い応答は
  // 箱を重複させる)。`mountPage` の token と同じ考え方で、応答が届いた時点で最新の呼び出しで
  // なければ描かない。
  var drawSeq = 0;

  /** 選択を解き、入力欄を「次に置く値」へ戻す。選択解除の経路 (ツール切替・空白クリック・
   *  ページ移動・選んでいた要素が消えた等) をここへ一元化し、選択中に編集した値が
   *  「次に置く値」へ紛れ込んだまま入力欄に残らないようにする。
   *  公開名は呼び出し側に合わせて `clearSel`。 */
  function clearOverlaySel() {
    opts.setSel(null);
    opts.onSelect(null);
    ui.syncSelected();
  }

  /** `opts.isActive()` が真の間だけ、ページ上の矩形を箱で重ねる。呼ぶたびに描き直す */
  async function draw(host) {
    var seq = ++drawSeq;
    host.querySelectorAll("." + opts.boxClass).forEach(function (b) { b.remove(); });
    if (!opts.isActive()) { clearOverlaySel(); return; }
    var svgEl = host.querySelector("svg"); if (!svgEl) { ui.syncSelected(); return; }
    var pg = ui.pageOf();
    var res = await ui.rpc(opts.listRpc, pageArgs(pg));
    if (seq !== drawSeq) { return; }                     // 取得中に新しい draw() が始まった (追い越された)
    if (host.querySelector("svg") !== svgEl) { return; } // 取得中にページが変わった
    var items = res[opts.listKey] || [];
    var sel = opts.getSel();
    if (sel !== null && !items.some(function (c) { return c.elId === sel; })) { clearOverlaySel(); }
    items.forEach(function (c) {
      var box = createBox(opts, c);
      placeRect(box, c.rect, svgEl, host);
      host.appendChild(box);
    });
    var cur = items.find(function (c) { return c.elId === opts.getSel(); });
    if (cur) { opts.onSelect(cur); }
    ui.syncSelected();
  }

  /** 移動・伸縮のドラッグ。起動時に一度だけ張る (多重登録防止) */
  function installDrag(host) {
    window.addEventListener("mousemove", function (e) {
      var d = opts.getDrag(); if (!d) { return; }
      var svgEl = host.querySelector("svg"); if (!svgEl) { return; }
      d.moved = true;
      if (d.mode === "move") {
        d.rect = movedRect(svgEl, d, e.clientX, e.clientY);
      } else {
        d.rect = resizeFromPointer(svgEl, d, e.clientX, e.clientY);
      }
      placeRect(d.box, d.rect, svgEl, host);
    });
    window.addEventListener("mouseup", async function () {
      var d = opts.getDrag(); if (!d) { return; }
      opts.setDrag(null);
      ui.blurTextEntry(); // 欄に打ちかけの値を、選択が替わる前に今の選択へ確定する
      opts.setSel(d.elId);
      if (!d.moved) {
        // クリック = 選択だけ。一覧の再取得 (RPC 往復) を待って反映すると、その間に利用者が
        // 入力欄へ打ち始めた値を巻き戻してしまう (往復の完了が入力より遅れて着く競合)。
        // 選ぶだけなら mousedown 時点で拾った値で足りるので、待たずに即時反映する
        // (矩形・見た目は据え置きのままなので再取得も不要)。
        host.querySelectorAll("." + opts.boxClass).forEach(function (b) { b.classList.toggle("sel", b.dataset.elId === String(d.elId)); });
        opts.onSelect(d.item);
        ui.syncSelected();
        return;
      }
      var svgEl = host.querySelector("svg"); if (!svgEl) { ui.syncSelected(); return; }
      var sz = pageSizeOf(svgEl);
      var r = clampToPage(d.rect, sz.w, sz.h);
      // `mousemove` は 1px のジッターでも `d.moved` を立てるため、結果の矩形が元と実質同じなら
      // クリック扱いにして更新 RPC を送らない。送ると変化の無い 1 段が Undo スタックへ積まれ、
      // 次の Ctrl+Z が「何も起きない」ように見える。
      if (r.w < MIN_SIZE_PT || r.h < MIN_SIZE_PT || rectsNearlyEqual(r, d.orig)) { await draw(host); return; }
      var pg = ui.pageOf();
      try {
        await sendUpdate(opts.updateRpc, pageArgs(pg, { elId: d.elId, rect: r }));
      } catch (e) {
        await draw(host); // 動かした箱を元の位置へ戻してから、失敗を知らせる
        throw e;
      }
      await ui.afterEdit();
    });
  }

  return { draw: draw, installDrag: installDrag, clearSel: clearOverlaySel };
}

// ── 「枠線」と「文字追加」 ──

let ui = null; // { rpc, afterEdit, pageOf, syncSelected, blurTextEntry } を app.js が渡す
let border = null, cover = null; // `createRectOverlay` の返り値
// 欄に値を映している枠線・文字 (一覧の 1 件。未選択なら `null`)。欄を確定するときは、これの id へ送り、
// 変わったかもこれと比べる。`S.borderSel` / `S.coverSel` は、欄より先に次の選択へ替わることがある。
// 一覧を取り直して待つと、その間に「削除」や貼り付けで選択が変わり、更新が消えたり失敗したりする
let pickedBorder = null, pickedCover = null;

function initOverlays(deps) {
  ui = deps;
  initBorder(deps);
  initCover(deps);
}

// ── 枠線: 色と太さの欄 ──

function initBorder(deps) {
  border = createRectOverlay({
    ui: deps,
    boxClass: "border-box",
    isActive: function () { return S.phase === 3 && S.tool === "border"; },
    listRpc: "borderList",
    listKey: "borders",
    updateRpc: "updateBorder",
    getSel: function () { return S.borderSel; },
    setSel: function (id) { S.borderSel = id; },
    getDrag: function () { return S.borderDrag; },
    setDrag: function (d) { S.borderDrag = d; },
    onSelect: syncStyleInputs,
  });
}

/** 選んでいる枠線の色・太さを入力欄へ。未選択 (`item === null`) なら「次に置く枠線」の値へ戻す */
function syncStyleInputs(item) {
  pickedBorder = item;
  var color = document.getElementById("border-color");
  var width = document.getElementById("border-width");
  if (color) { color.value = item ? item.color : S.borderColor; }
  if (width) { width.value = String(item ? item.width : S.borderWidth); }
}

function drawBorderOverlay(host) { return border.draw(host); }
function installBorderDrag(host) { return border.installDrag(host); }
function clearBorderSel() { border.clearSel(); }

// 枠線・追加した文字の更新は、前の応答を待って 1 つずつ送る。欄を書き換えてすぐ別の操作をすると更新が
// 続けて出るが、別々の接続なので、待たずに送ると、遅い PC ではサーバに届く順が入れ替わる。
let updates = Promise.resolve();

function sendUpdate(method, args) {
  var sent = updates.then(function () { return ui.rpc(method, args); });
  updates = sent.catch(function () {});
  return sent;
}

/** 送った更新の応答を待つ (失敗したものも済んだとみなす) */
function updatesSettled() { return updates; }

/** 色・太さの確定。枠線を選んでいれば選択中の枠線だけを変え、「次に置く枠線」の値
 *  (`S.borderColor` / `S.borderWidth`) には触れない。未選択なら次に置く値を確定する。
 *  (選択中の編集で次に置く値を書き換えると、選択を解いたあとに置く枠線へ編集中の値が
 *  紛れ込む — `commitCoverText` と同じ守り方) */
async function commitBorderStyle(patch) {
  if (!pickedBorder) {
    if (patch.color !== undefined) { S.borderColor = patch.color; }
    if (patch.width !== undefined) { S.borderWidth = patch.width; }
    return;
  }
  var same = Object.keys(patch).every(function (k) { return pickedBorder[k] === patch[k]; });
  if (same) { return; }
  Object.assign(pickedBorder, patch);
  await sendUpdate("updateBorder", pageArgs(ui.pageOf(), Object.assign({ elId: pickedBorder.elId }, patch)));
  await ui.afterEdit();
}

/** 太さの欄に映すべき値: 選んでいる枠線の太さ、無ければ次に置く太さ */
function shownBorderWidth() { return pickedBorder ? pickedBorder.width : S.borderWidth; }

// ── 文字追加: 文字の欄と「背景を四角で隠す」 ──

let coverBoxOn = true; // 「背景を四角で隠す」の値 (空欄で入って見せている間も、元の値を覚えておく)

function initCover(deps) {
  cover = createRectOverlay({
    ui: deps,
    boxClass: "cover-box",
    isActive: function () { return S.phase === 3 && S.tool === "cover"; },
    listRpc: "coverList",
    listKey: "covers",
    updateRpc: "updateCover",
    getSel: function () { return S.coverSel; },
    setSel: function (id) { S.coverSel = id; },
    getDrag: function () { return S.coverDrag; },
    setDrag: function (d) { S.coverDrag = d; },
    onSelect: syncTextInput,
  });
}

/** 選んでいる文字の値を欄へ。未選択 (`item === null`) なら「次に置く」値へ戻す */
function syncTextInput(item) {
  pickedCover = item;
  var input = document.getElementById("cover-text"); if (!input) { return; }
  input.value = item ? item.text : S.coverText;
  coverBoxOn = item ? item.coverBox : S.coverBox;
  syncCoverBox();
}

/** 文字が空欄の間は四角を外せない (何も見えないものになる)。チェックは入って見せ、押せなくする */
function syncCoverBox() {
  var box = document.getElementById("cover-box"), empty = !document.getElementById("cover-text").value;
  box.checked = empty || coverBoxOn;
  box.disabled = empty;
}

function drawCoverOverlay(host) { return cover.draw(host); }
function installCoverDrag(host) { return cover.installDrag(host); }
function clearCoverSel() { cover.clearSel(); }

/** 入力欄の確定 (Enter / change)。追加した文字を選んでいれば選択中の要素の語だけを変え、
 *  `S.coverText` (次に置く語) には触れない。未選択なら次に置く語を確定する。
 *  (選択中の編集で `S.coverText` を書き換えると、選択を解いたあとに置く文字へ
 *  編集中の語が紛れ込む — `input` リスナーの選択有無ガードと対で守る) */
async function commitCoverText(text) {
  if (!pickedCover) { S.coverText = text; return; }
  if (pickedCover.text === text) { return; }
  pickedCover.text = text;
  try {
    await sendUpdate("updateCover", pageArgs(ui.pageOf(), { elId: pickedCover.elId, text: text }));
  } catch (e) {
    toast(errText(e), "error"); // 四角の無い文字は空欄にできない。欄は描き直しで戻る
  }
  await ui.afterEdit();
}

/** 「背景を四角で隠す」の確定。文字と同じく、選んでいればその要素だけを、未選択なら次に置く値を変える */
async function commitCoverBox(on) {
  coverBoxOn = on;
  if (!pickedCover) { S.coverBox = on; return; }
  var pg = ui.pageOf();
  try {
    await sendUpdate("editText", {
      fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elId: pickedCover.elId, scope: "one", changes: { coverBox: on },
    });
  } catch (e) {
    toast(errText(e), "error"); // 文字が空欄なら四角は外せない
  }
  await ui.afterEdit();
}

export {
  createRectOverlay, initOverlays, updatesSettled,
  drawBorderOverlay, installBorderDrag, commitBorderStyle, shownBorderWidth, clearBorderSel,
  drawCoverOverlay, installCoverDrag, commitCoverText, commitCoverBox, syncCoverBox, clearCoverSel,
};
