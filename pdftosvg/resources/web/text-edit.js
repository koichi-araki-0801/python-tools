// =============================================================================
// text-edit.js — 手順 3「文字の編集」ツール (置換した文字・上書きの文言と書体・大きさ・太さ)
// =============================================================================
// ページ上の置換した文字 (`<text data-el>`)・上書きと不可視の置換 (`<g data-el>`) をクリックで
// 選び、`#textedit-opts` の編集欄へ今の値 (`editableText`) を映す。欄で変えた項目だけを
// 「触れた項目」に集め、適用ボタンでその項目だけを `editText` の `changes` に載せる
// (「このページの同じ語すべてに適用」で、別の箇所で先に決めた値を巻き込まないため)。
// 選択は `S.textEditSel` ({key: "fi:pi", elId}) に持つ。ページの SVG は描くたびに差し替わるので、
// 描いた後の `wireTextEditPick` で選択枠を描き直し、触れた項目が無ければ欄も取り直す
// (Undo・再適用で値が変わっても欄が古いまま残らないように)。
import { S } from "./state.js";

var ui = null;        // { rpc, afterEdit, pageOf, toast } を app.js が注入する
var fonts = [];       // `textFontChoices` の [{family|null, label, bold}]。先頭は「元のフォント」。取れなければ空で、欄は無効のまま
var touched = {};     // 欄で変えた項目 ("text" / "family" / "size" / "bold") -> true
var fetchSeq = 0;     // `editableText` の呼び出し通番 (古い応答で欄を上書きしない)
var origBoldAllowed = true; // 選んだ要素の元の書体で太字を選べるか (「元のフォント」の太字の可否)
var wantBold = false; // 太字を選べる書体で描く太さ (手の値、無ければ元の太さ。欄で変えたらその値)

// 大きさの入力の範囲と刻み (pt)。正典は index.html の `#te-size` の min / max / step。
// サーバ (`rpc_methods._EDIT_SIZE_MIN/MAX`) は範囲だけを検査するので、刻みはここで丸める。
function sizeLimits() {
  var inp = document.getElementById("te-size");
  return { lo: parseFloat(inp.min), hi: parseFloat(inp.max), step: parseFloat(inp.step) };
}

function roundToStep(v) {
  var lim = sizeLimits();
  var r = Math.round(v / lim.step) * lim.step;
  return Math.max(lim.lo, Math.min(lim.hi, r));
}

function curKey() { var pg = ui.pageOf(); return pg ? pg.fileIndex + ":" + pg.pageInFile : ""; }

function isActive() { return S.phase === 3 && S.tool === "textedit"; }

function optsEl() { return document.getElementById("textedit-opts"); }

/** 欄全体の有効・無効。未選択のときは何も押せない */
function setFormEnabled(on) {
  var opts = optsEl(); if (!opts) { return; }
  opts.querySelectorAll("textarea, select, input, button").forEach(function (x) { x.disabled = !on; });
}

/** 書体・大きさの指定に合わせて、大きさの入力と太字の可否を付け直す */
function syncDependents() {
  var fam = document.getElementById("te-family");
  var choice = fonts[fam.selectedIndex];
  var bold = document.getElementById("te-bold");
  // 「元のフォント」(family=null) は元の書体で決まるので、選択肢の表ではなく要素ごとの値を見る
  var canBold = !choice ? true : (choice.family === null ? origBoldAllowed : choice.bold);
  bold.disabled = !canBold;
  // 押せなくても今の描き方を映す。太字の無い書体は細く描き (`text_style.draw_weight`)、
  // 「元のフォント」は元の太さで描く。太字を選べる書体へ戻したら、抑える前の太さへ戻す
  var noBoldFont = !!choice && choice.family !== null && !choice.bold;
  bold.checked = noBoldFont ? false : wantBold;
  var mode = document.getElementById("te-size-mode").value;
  document.getElementById("te-size").disabled = mode !== "fixed";
}

/** `editableText` の応答を欄へ映す。太字は手の値が無ければ元の太さ (`origBold`) を出す */
function fillForm(v, target) {
  document.getElementById("te-text").value = v.text;
  var idx = fonts.findIndex(function (f) { return f.family === v.family; });
  document.getElementById("te-family").selectedIndex = idx < 0 ? 0 : idx;
  document.getElementById("te-size-mode").value = v.size === null ? "auto" : "fixed";
  document.getElementById("te-size").value = String(v.size === null ? drawnSize(target) : v.size);
  wantBold = v.bold === null ? !!v.origBold : v.bold;
  origBoldAllowed = v.origBoldAllowed !== false;
  setFormEnabled(true);
  syncDependents();
  document.getElementById("te-apply-page").disabled = v.sameCount < 2;
}

/** 自動のときに「指定」へ切り替えたときの初期値。表示 SVG の描いた大きさを刻みへ丸める */
function drawnSize(target) {
  var t = target && (target.tagName.toLowerCase() === "text" ? target : target.querySelector("text"));
  var v = t ? parseFloat(t.getAttribute("font-size")) : NaN;
  return isNaN(v) ? "" : roundToStep(v);
}

function clearForm() {
  var opts = optsEl(); if (!opts) { return; }
  document.getElementById("te-text").value = "";
  document.getElementById("te-family").selectedIndex = 0;
  document.getElementById("te-size-mode").value = "auto";
  document.getElementById("te-size").value = "";
  document.getElementById("te-bold").checked = false;
  wantBold = false;
  setFormEnabled(false);
}

function hostEl() { return document.getElementById("trim-stage"); }

function targetOf(elId) {
  var svgEl = hostEl().querySelector("svg");
  return svgEl ? svgEl.querySelector('[data-el="' + elId + '"]') : null;
}

/** 選んだ要素を枠で示す (HTML の箱。ズームのたびに描き直す) */
function drawTextEditBox() {
  var host = hostEl(); if (!host) { return; }
  host.querySelectorAll(".te-box").forEach(function (b) { b.remove(); });
  if (S.textEditSel === null || !isActive()) { return; }
  var target = targetOf(S.textEditSel.elId); if (!target) { return; }
  var hb = host.getBoundingClientRect(); var tb = target.getBoundingClientRect();
  var box = document.createElement("div");
  box.className = "te-box";
  box.style.left = (tb.left - hb.left - 3) + "px"; box.style.top = (tb.top - hb.top - 3) + "px";
  box.style.width = (tb.width + 6) + "px"; box.style.height = (tb.height + 6) + "px";
  host.appendChild(box);
}

function clearTextEditSel() {
  S.textEditSel = null;
  touched = {};
  fetchSeq++;
  clearForm();
  drawTextEditBox();
}

/** 要素 `elId` を選び、欄へ今の値を映す。対象外なら選択を解き、クリックで選んだとき (`quiet` が偽)
 *  だけ通知を出す (描き直しでの取り直しは、選んでいた要素を消した直後などに黙って解く) */
async function selectElement(elId, quiet) {
  var pg = ui.pageOf(); if (!pg) { return; }
  if (!fonts.length) { return; } // 書体の選択肢を取れていなければ欄を使わせない
  var seq = ++fetchSeq;
  var v;
  try {
    v = await ui.rpc("editableText", { fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elId: elId });
  } catch (e) {
    if (seq !== fetchSeq) { return; }
    clearTextEditSel();
    if (!quiet) { ui.toast(String((e && e.message) || e), "error"); }
    return;
  }
  if (seq !== fetchSeq) { return; }
  // 描き直しでの取り直しの応答が届く前に欄を変え始めていたら、打った値を上書きしない
  if (quiet && Object.keys(touched).length) { return; }
  S.textEditSel = { key: pg.fileIndex + ":" + pg.pageInFile, elId: v.elId };
  touched = {};
  fillForm(v, targetOf(v.elId));
  drawTextEditBox();
}

/** ページを描いた後に呼ぶ。クリックでの選択を結線し、選択枠と欄を今のページに合わせる */
function wireTextEditPick(host) {
  var svgEl = host.querySelector("svg");
  if (svgEl) {
    svgEl.addEventListener("click", function (e) {
      if (!isActive()) { return; }
      var t = e.target.closest("[data-el]"); if (!t) { return; }
      selectElement(+t.getAttribute("data-el"), false);
    });
  }
  if (S.textEditSel === null) { clearForm(); return; }
  // ページを移った・手順や道具を離れたなら選択を解く
  if (!isActive() || S.textEditSel.key !== curKey()) { clearTextEditSel(); return; }
  drawTextEditBox();
  if (!Object.keys(touched).length) { selectElement(S.textEditSel.elId, true); }
}

/** 触れた項目だけを `changes` に組む */
function buildChanges() {
  var ch = {};
  if (touched.text) { ch.text = document.getElementById("te-text").value; }
  if (touched.family) { ch.family = fonts[document.getElementById("te-family").selectedIndex].family; }
  if (touched.size) {
    var fixed = document.getElementById("te-size-mode").value === "fixed";
    var v = parseFloat(document.getElementById("te-size").value);
    // 「指定」で数値が空 (読めない) なら大きさは変えない (「自動」へ戻すのは「自動」を選んだときだけ)
    if (!fixed) { ch.size = null; } else if (!isNaN(v)) { ch.size = roundToStep(v); }
  }
  // 太字を選べない書体のときの欄は描き方を映すだけなので送らない (細く描くのはサーバが決める)
  var bold = document.getElementById("te-bold");
  if (touched.bold && !bold.disabled) { ch.bold = bold.checked; }
  return ch;
}

async function applyEdit(scope) {
  if (S.textEditSel === null) { return; }
  var ch = buildChanges();
  if (!Object.keys(ch).length) { return; }
  var pg = ui.pageOf();
  try {
    await ui.rpc("editText", {
      fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elId: S.textEditSel.elId, scope: scope, changes: ch,
    });
  } catch (e) {
    ui.toast(String((e && e.message) || e), "error");
    return;
  }
  // 触れた項目を空にしてから描き直す。描いた後の `wireTextEditPick` が同じ要素の値を取り直す
  touched = {};
  await ui.afterEdit();
}

function touch(key) { touched[key] = true; }

async function initTextEdit(deps) {
  ui = deps;
  clearForm();
  var text = document.getElementById("te-text");
  text.addEventListener("input", function () { touch("text"); });
  // Enter は改行 (複数行の文言)。Ctrl+Enter で「この箇所に適用」
  text.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); applyEdit("one"); }
  });
  document.getElementById("te-family").addEventListener("change", function () { touch("family"); syncDependents(); });
  document.getElementById("te-size-mode").addEventListener("change", function () { touch("size"); syncDependents(); });
  var size = document.getElementById("te-size");
  size.addEventListener("input", function () { touch("size"); });
  // number 入力の min / max はブラウザが強制しないので、範囲外は刻みへ丸めて範囲へ寄せる
  size.addEventListener("change", function () {
    var v = parseFloat(this.value);
    if (!isNaN(v)) { this.value = String(roundToStep(v)); }
  });
  document.getElementById("te-bold").addEventListener("change", function () { wantBold = this.checked; touch("bold"); });
  document.getElementById("te-apply-one").addEventListener("click", function () { applyEdit("one"); });
  document.getElementById("te-apply-page").addEventListener("click", function () { applyEdit("page"); });
  // Esc で選択を解く (入力欄の中では譲る)
  window.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || !isActive() || S.textEditSel === null) { return; }
    var tag = e.target && e.target.tagName ? e.target.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea" || tag === "select") { return; }
    clearTextEditSel();
  });
  var res;
  try {
    res = await ui.rpc("textFontChoices", {});
  } catch (e) {
    ui.toast(String((e && e.message) || e), "error");
    return;
  }
  fonts = (res && res.fonts) || [];
  var fam = document.getElementById("te-family");
  fam.innerHTML = "";
  fonts.forEach(function (f) {
    var o = document.createElement("option");
    o.textContent = f.label;
    fam.appendChild(o);
  });
}

export { initTextEdit, wireTextEditPick, clearTextEditSel, drawTextEditBox };
