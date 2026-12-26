// =============================================================================
// dict.js — 手順 2 の辞書 (用語の一覧・追加・削除・適用・読み込みと書き出し)
// =============================================================================
// 画面全体の描き直しと状態の取り直しは app.js が持つので、`initDict` で受け取って呼ぶ。
import { svg, esc, xIcon, errText, toast, downloadBlob, pickOneFile } from "./dom.js";
import { S, pageArgs, allParsed } from "./state.js";

let ui = null; // { app, render, reloadState, invalidate, waitParsed, flashElement } を app.js が渡す
function initDict(deps) { ui = deps; wireDictPane(); loadDict(); }

var dictState = { entries: [], suggestJoin: false, name: "", unsaved: false }; // `dictList` の応答
// クリック取り込みが折返し連結した候補かの記憶。登録時にエントリの連結由来
// (joined) として送り、一括適用の連結照合の対象を決める。#dict-src を手編集
// したら連結由来は外す (連結文字列でなくなるため)。
var pendingJoined = false;
async function loadDict() {
  dictState = await rpc("dictList");
  renderDict();
}
/** 置換語を HTML へ。先にエスケープしてから、改行だけを `↵` の印に替える。 */
function escMultiline(text) {
  return esc(text).replace(/\n/g,'<span class="nl-mark">↵</span>');
}
function renderDict() {
  S.dictCount = dictState.entries.length;
  var name = document.getElementById("dict-name");
  name.textContent = "今の辞書: " + (dictState.name || "名前なし");
  name.title = dictState.name; // 長い名前は途中で切れる
  document.getElementById("dict-unsaved").hidden = !dictState.unsaved;
  document.getElementById("dict-count").textContent = "（" + dictState.entries.length + " 件）";
  document.getElementById("dict-rows").innerHTML = dictState.entries.map(function (m) {
    var joinBadge = m.joined ? ' <span class="join-badge" title="折返し連結の取り込み由来。適用時に 2 行を連結して照合します">連結</span>' : "";
    var offBadge = m.enabled ? "" : ' <span class="join-badge" title="辞書のファイルで無効になっている語です。置換しません。同じ語を足し直すと有効になります">無効</span>';
    return '<div class="dict-row" data-id="' + m.id + '"><span class="src">' + esc(m.source) + joinBadge + offBadge + '</span><span class="arr">' +
      svg('<path d="M4 12h15"/><path d="m13 6 6 6-6 6"/>', 14) + '</span><span class="tgt">' + escMultiline(m.target) + "</span>" +
      '<button class="iconbtn" data-del="' + m.id + '" title="削除" style="width:26px;height:26px">' + svg(xIcon, 15) + "</button></div>";
  }).join("");
  document.getElementById("dict-rows").querySelectorAll("[data-del]").forEach(function (b) {
    b.addEventListener("click", async function () {
      dictState = await rpc("dictDelete", { id: +b.dataset.del }); renderDict();
      // 削除した語に当たっていたページは一致件数 (`S.matches2`) が変わるため、state を取り直す。
      // 取り直さないとレールの件数タグとフッターの件数が消えた語を数え続ける。
      await ui.reloadState(); ui.render();
    });
  });
  var chkJoin = document.getElementById("chk-suggest-join");
  chkJoin.querySelector(".box").classList.toggle("on", !!dictState.suggestJoin);
}

// 手順2 のパネルタブ切替 (タブクリック・機能1 の双方から使う)
function activateTab(name) {
  ui.app.querySelectorAll(".panel-tab").forEach(function (t) {
    t.setAttribute("aria-selected", t.dataset.tab === name ? "true" : "false");
  });
  ui.app.querySelectorAll('[data-screen="2"] .tabpane').forEach(function (p) {
    p.classList.toggle("on", p.dataset.pane === name);
  });
  if (name === "dict") { loadDict(); }
}

// 機能1: 手順2 のページ上の文字クリック → 「元の語」に取り込む。
// 「クリック取り込みで折返しを連結」チェックが ON のとき、折返しで複数行に分かれた
// 1 文 (セル) はサーバの dictSuggest がマッチャと同じ束ね方で連結した文字列を返す
// (連結したかは pendingJoined に記録し、登録エントリの連結由来になる)。取得に
// 失敗したときはクリック行の textContent をそのまま使う。
function wireConfirmPick() {
  var host = document.getElementById("doc-master");
  var svgEl = host.querySelector("svg");
  if (!svgEl) { return; }
  svgEl.addEventListener("click", async function (e) {
    var t = e.target.closest("[data-el]");
    if (!t || t.tagName.toLowerCase() !== "text") { return; }
    var txt = (t.textContent || "").trim();
    if (!txt) { return; }
    activateTab("dict");
    var pg = S.PAGES[S.page];
    var joined = false;
    if (pg) {
      try {
        var r = await rpc("dictSuggest", {
          fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, elId: t.getAttribute("data-el"),
        });
        if (r && r.source) { txt = r.source; joined = !!r.joined; }
      } catch (_) { /* 折返し連結の取得失敗時はクリック行の文字列を使う */ }
    }
    pendingJoined = joined;
    document.getElementById("dict-src").value = txt;
    document.getElementById("dict-tgt").focus();
    ui.flashElement("doc-master", t.getAttribute("data-el"));
  });
}

function reapplyMessage(head, r) {
  var over = r.warnings ? "、うち " + r.warnings + " 件 枠を超過" : "";
  return head + "（" + r.count + " 件置換" + over + "）";
}

/** 辞書ペイン (追加・折返し連結・適用・入出力) */
function wireDictPane() {
  document.getElementById("dict-add").addEventListener("click", async function () {
    var src = document.getElementById("dict-src"); var tgt = document.getElementById("dict-tgt");
    if (!src.value.trim()) { return; }
    try {
      dictState = await rpc("dictAdd", { source: src.value, target: tgt.value, joined: pendingJoined });
    } catch (e) {
      // 件数上限に達した等。握り潰すと「押しても増えない」になるので理由を出す。
      toast(errText(e, "用語を追加できませんでした"), "error");
      return;
    }
    pendingJoined = false;
    src.value = ""; tgt.value = ""; renderDict();
    // 登録した語に当たるページは一致件数 (`S.matches2`) が変わるため、他の辞書操作
    // (適用・戻す) と同じく state を取り直す。
    await ui.reloadState(); ui.render();
  });
  // 置換後は複数行。Enter は改行、Ctrl+Enter で追加する。
  document.getElementById("dict-tgt").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); document.getElementById("dict-add").click(); }
  });
  // 元の語を手編集したら連結由来を外す (取り込んだ連結文字列ではなくなるため)
  document.getElementById("dict-src").addEventListener("input", function () {
    pendingJoined = false;
  });
  document.getElementById("chk-suggest-join").addEventListener("click", async function () {
    dictState.suggestJoin = !dictState.suggestJoin;
    await rpc("setSuggestJoin", { value: dictState.suggestJoin }); renderDict();
  });
  document.getElementById("btn-reapply").addEventListener("click", async function () {
    // 全ページが対象なので、解析が終わるまで待つ (未解析ページの取りこぼしを防ぐ)。
    if (!(await ui.waitParsed(allParsed))) { return; }
    var r = await rpc("reapplyDict");
    await ui.reloadState();
    ui.render();
    toast(reapplyMessage("辞書を適用しました", r));
  });
  document.getElementById("btn-reapply-page").addEventListener("click", async function () {
    if (S.page >= S.TOTAL) { return; }
    var pg = S.PAGES[S.page];
    var r = await rpc("reapplyDictPage", pageArgs(pg));
    ui.invalidate(pg.fileIndex, pg.pageInFile);  // 置換で SVG が変わるため当該ページを再生成
    await ui.reloadState();
    ui.render();
    toast(reapplyMessage("このページに適用しました", r));
  });
  document.getElementById("btn-dict-export").addEventListener("click", async function () {
    dictState = await rpc("dictJson"); renderDict();
    var name = dictState.name || "dictionary.json";
    downloadBlob(name, dictState.json, "application/json");
    toast("辞書を書き出しました（" + dictState.count + " 件）。ダウンロードフォルダに「" + name + "」があることを確かめてから閉じてください");
  });
  document.getElementById("btn-dict-import").addEventListener("click", pickDict);
  // 保存していない変更があるまま閉じようとしたら、Edge の標準の確認を出す (文は変えられない)
  window.addEventListener("beforeunload", function (e) {
    if (dictState.unsaved) { e.preventDefault(); }
  });
}

/** 辞書のファイルを選んで取り込む (「辞書の取込」のボタン) */
async function pickDict() {
  var f = await pickOneFile("application/json", ".json");
  if (f) { await importDict(f); }
}

async function importDict(file) {
  var text;
  try {
    text = await file.text();
  } catch (_e) { // 共有フォルダとの接続が切れたときなど
    toast("「" + file.name + "」を読めませんでした。ファイルの場所を確かめてください。", "error");
    return;
  }
  var mode = dictState.entries.length ? await askImportMode(file.name) : "replace";
  if (!mode) { return; }
  var r;
  try {
    r = await rpc("dictImportJson", { json: text, mode: mode, name: file.name });
  } catch (e) {
    toast(errText(e, "辞書を読み込めませんでした"), "error");
    return;
  }
  dictState = r; renderDict();
  // 捨てた件数も必ず出す (取り込み件数だけ見せると、壊れた要素が黙って消える)
  toast("「" + file.name + "」を読み込みました（" + r.imported + " 件" +
    (r.skipped ? "、" + r.skipped + " 件は形式が不正のため読み飛ばし" : "") + "）");
  await ui.reloadState(); ui.render(); // 辞書に一致する件数が変わる
}

/** 今の辞書をどうするかを聞く。"replace" (入れ替える) / "add" (足す) / "" (やめる)。 */
function askImportMode(fileName) {
  var box = document.getElementById("dict-ask");
  document.getElementById("dict-ask-text").textContent =
    "「" + fileName + "」を読み込みます。今の辞書（" + dictState.entries.length + " 件）をどうしますか？";
  document.getElementById("dict-ask-warn").hidden = !dictState.unsaved;
  box.returnValue = ""; // Esc で閉じたときは「やめる」と同じ
  box.showModal();
  return new Promise(function (resolve) {
    box.onclose = function () { resolve(box.returnValue); };
  });
}

export { initDict, activateTab, pickDict, wireConfirmPick, escMultiline };
