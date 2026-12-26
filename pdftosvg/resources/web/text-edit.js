// =============================================================================
// text-edit.js — 手順 3「選んで編集」の文字の欄 (文言・書体・大きさ・太さ・背景の四角)
// =============================================================================
// 選択は持たない。`move.js` の選択が文字 1 つのときだけ `#textedit-opts` を出し、今の値
// (`editableText`) を映す。欄で変えた項目だけを「触れた項目」に集め、適用ボタンでその項目だけを
// `editText` の `changes` に載せる (「同じ文字に適用」で、別の箇所で先に決めた値を巻き込まないため)。
//
// 欄は「値を取った要素の id」(`formId`) を自分で覚え、適用はその id へ送る。選択が変わったら、値の
// 応答を待たずに打ちかけの値を捨てて欄を押せなくする。選択の id を送る形だと、欄が A の値のまま B を
// 選んだ瞬間に適用を押したとき、A に打った値が B に書かれる。
import { errText, toast } from "./dom.js";
import { pageArgs, allParsed } from "./state.js";

// { rpc, afterEdit, pageOf, selectedIds, refreshSel, selectionMark, textIds, isActive, waitParsed } を app.js が注入する。
// `selectedIds` は、移動で付いてきたセルの枠を除いた選択 (`move.js` の `textFormIds`)。`refreshSel` は
// 枠も含めた今の選択を引き直す
var ui = null;
var formId = null;    // 欄に値を映している要素の id
var formKey = "";     // `formId` のページ ("fi:pi")
var fonts = [];       // `textFontChoices` の [{family|null, label, bold}]。先頭は「元のフォント」。取れなければ空で、欄は無効のまま
var touched = {};     // 欄で変えた項目 ("text" / "family" / "size" / "bold" / "coverBox") -> true
var fetchSeq = 0;     // `editableText` の呼び出し通番 (古い応答で欄を上書きしない)
var origBoldAllowed = true; // 選んだ要素の元の書体で太字を選べるか (「元のフォント」の太字の可否)
var boxLocked = false; // 背景の四角を外せない文字か (画像の字の上に描く置換)
var wantBold = false; // 太字を選べる書体で描く太さ (手の値、無ければ元の太さ。欄で変えたらその値)

// 大きさの入力の範囲と刻み (pt)。正典は index.html の `#te-size` の min / max / step。
// サーバ (`rpc_edit._EDIT_SIZE_MIN/MAX`) は範囲だけを検査するので、刻みはここで丸める。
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

function optsEl() { return document.getElementById("textedit-opts"); }

/** 欄全体の有効・無効。未選択のときは何も押せない */
function setFormEnabled(on) {
  if (!optsEl()) { return; }
  // 適用のボタンは、いつも見えるようパネルの下端 (`#te-foot`) にある
  document.querySelectorAll("#textedit-opts :is(textarea, select, input, button), #te-foot button").forEach(function (x) { x.disabled = !on; });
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
  // 文字が空欄なら四角だけが見えるものなので、外せない (何も見えないものが残る)
  document.getElementById("te-box").disabled = boxLocked || !document.getElementById("te-text").value;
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
  boxLocked = v.coverBoxLocked;
  document.getElementById("te-box").checked = v.coverBox;
  setFormEnabled(true);
  syncDependents();
  fillActions(v);
}

/** 欄の値によらないボタン (まとめて適用・元の文字に戻す) を合わせる */
function fillActions(v) {
  var page = document.getElementById("te-apply-page");
  page.disabled = v.sameCount < 2;
  page.textContent = v.sameCount < 2 ? "このページの同じ文字に適用" : "このページの同じ文字 " + v.sameCount + " か所に適用";
  // allCount: 0 は辞書で置換した文字でない (出さない)、null は未解析のページが残る (件数なしで押せる)
  var all = document.getElementById("te-apply-all");
  all.hidden = v.allCount === 0;
  if (v.allCount === null || v.allCount === undefined) {
    all.disabled = false;
    all.textContent = "すべてのページの同じ文字に適用";
  } else {
    all.disabled = v.allCount < 2;
    all.textContent = v.allCount < 2 ? "すべてのページの同じ文字に適用" : "すべてのページの同じ文字 " + v.allCount + " か所に適用";
  }
  document.getElementById("te-revert").hidden = !v.canRevert;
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
  document.getElementById("te-box").checked = false;
  document.getElementById("te-revert").hidden = true;
  wantBold = false;
  setFormEnabled(false);
}

function hostEl() { return document.getElementById("trim-stage"); }

function targetOf(elId) {
  var svgEl = hostEl().querySelector("svg");
  return svgEl ? svgEl.querySelector('[data-el="' + elId + '"]') : null;
}

function resetForm() {
  formId = null;
  formKey = "";
  touched = {};
  fetchSeq++;
  clearForm();
}

/** 適用していない入力があるか */
function hasPendingText() { return formId !== null && Object.keys(touched).length > 0; }

/** 今の選択に欄を合わせる。選択が変わるたびと、ページを描いた後 (`remounted`) に呼ぶ */
function syncTextForm(remounted) {
  var opts = optsEl(); if (!ui || !opts) { return; }
  var ids = ui.isActive() && fonts.length ? ui.selectedIds() : [];
  var texts = ui.textIds();
  // 選択はそのままでページを取り直している間は、打ちかけの値ごと今のまま待つ
  if (ids.length === 1 && !texts) { return; }
  var id = ids.length === 1 && texts.indexOf(ids[0]) >= 0 ? ids[0] : null;
  opts.hidden = id === null;
  if (id === null) { resetForm(); return; }
  if (id !== formId || formKey !== curKey()) {
    resetForm();
    formId = id;
    formKey = curKey();
    loadValues(id);
  } else if (remounted) {
    loadValues(id); // Undo や再適用で値が変わっても、欄が古いまま残らないように取り直す
  }
}

/** 要素 `id` の今の値を欄へ映す */
async function loadValues(id) {
  var pg = ui.pageOf(); if (!pg) { return; }
  var seq = ++fetchSeq;
  var v;
  try {
    v = await ui.rpc("editableText", pageArgs(pg, { elId: id }));
  } catch (e) {
    if (seq !== fetchSeq) { return; }
    clearForm();
    toast(errText(e), "error");
    return;
  }
  if (seq !== fetchSeq) { return; } // 応答が届く前に選び直した
  // 欄を変え始めていたら、打ちかけの値は上書きしない
  if (hasPendingText()) { fillActions(v); } else { fillForm(v, targetOf(id)); }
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
  var box = document.getElementById("te-box");
  if (touched.coverBox && !box.disabled) { ch.coverBox = box.checked; }
  return ch;
}

/** 欄の要素が、今もただ 1 つの選択か (違えば送らない) */
function isFormCurrent() {
  var ids = ui.selectedIds();
  return formId !== null && formKey === curKey() && ids.length === 1 && ids[0] === formId;
}

/** 欄の要素へ RPC を送り、描き直す */
async function send(method, extra) {
  var pg = ui.pageOf(), key = curKey(), mark = ui.selectionMark();
  try {
    await ui.rpc(method, Object.assign(pageArgs(pg, { elId: formId }), extra));
  } catch (e) {
    toast(errText(e), "error");
    return;
  }
  // 触れた項目を空にしてから描き直す。描いた後の `syncTextForm` が同じ要素の値を取り直す
  touched = {};
  await ui.afterEdit();
  // 行の数や箱が変わることがあるので、選択 (分け直せるか・枠の幅) を引き直す
  if (key === curKey()) { ui.refreshSel(mark); }
}

async function applyEdit(scope) {
  if (!isFormCurrent()) { return; }
  var ch = buildChanges();
  if (Object.keys(ch).length) { await send("editText", { scope: scope, changes: ch }); }
}

function touch(key) { touched[key] = true; }

async function initTextEdit(deps) {
  ui = deps;
  clearForm();
  var text = document.getElementById("te-text");
  text.addEventListener("input", function () { touch("text"); syncDependents(); });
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
  document.getElementById("te-apply-all").addEventListener("click", async function () {
    // 解析前でも押せる。全ページの解析が済むのを待ってから当てる (待ちを取り消したら何もしない)
    if (!(await ui.waitParsed(allParsed))) { return; }
    applyEdit("all");
  });
  document.getElementById("te-box").addEventListener("change", function () { touch("coverBox"); });
  document.getElementById("te-revert").addEventListener("click", function () { if (isFormCurrent()) { send("revertText", {}); } });
  var res;
  try {
    res = await ui.rpc("textFontChoices", {});
  } catch (e) {
    toast(errText(e), "error");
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
  syncTextForm(); // 書体の一覧が届く前に選ばれていた文字の欄を出す
}

export { initTextEdit, syncTextForm, hasPendingText };
