// =============================================================================
// dict.js — 手順 2 の辞書 (用語の一覧・追加・削除・再適用・読み込みと書き出し)
// =============================================================================
// 画面全体の描き直しと状態の取り直しは app.js が持つので、`initDict` で受け取って呼ぶ。
import { svg, esc, xIcon, errText, toast, setHint, downloadBlob, pickOneFile } from "./dom.js";
import { S, pageArgs, allParsed } from "./state.js";

let ui = null; // { app, render, reloadState, invalidate, waitParsed, flashElement } を app.js が渡す
function initDict(deps) { ui = deps; wireDictPane(); }

var dictState = { entries: [], suggestJoin: false };
// クリック取り込みが折返し連結した候補かの記憶。登録時にエントリの連結由来
// (joined) として送り、一括適用の連結照合の対象を決める。#dict-src を手編集
// したら連結由来は外す (連結文字列でなくなるため)。
var pendingJoined = false;
// 辞書ファイルの読み込み異常を通知したかの記憶。起動後 1 度だけ出す
// (`loadDict` は辞書ペインを開くたびに走るので、毎回出すと邪魔になる)。
var dictLoadNoticeShown = false;
async function loadDict() {
  dictState = await rpc("dictList");
  // 壊れた要素は黙って消さない: 起動時に捨てた件数・読めなかった事実を利用者へ返す。
  if (!dictLoadNoticeShown) {
    dictLoadNoticeShown = true;
    if (dictState.loadFailed) { toast("辞書ファイルを読み込めませんでした。空の辞書で開始します", "error"); }
    else if (dictState.loadSkipped) { toast("辞書ファイルの " + dictState.loadSkipped + " 件を読み飛ばしました（形式が不正）"); }
  }
  renderDict();
}
/** 置換語を HTML へ。先にエスケープしてから、改行だけを `↵` の印に替える。 */
function escMultiline(text) {
  return esc(text).replace(/\n/g,'<span class="nl-mark">↵</span>');
}
function renderDict() {
  document.getElementById("dict-count").textContent = "登録済みの用語（" + dictState.entries.length + "）";
  document.getElementById("dict-rows").innerHTML = dictState.entries.map(function (m) {
    var joinBadge = m.joined ? ' <span class="join-badge" title="折返し連結の取り込み由来。再適用時に 2 行を連結して照合します">連結</span>' : "";
    return '<div class="dict-row" data-id="' + m.id + '"><span class="src">' + esc(m.source) + joinBadge + '</span><span class="arr">' +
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

/** 辞書ペイン (追加・折返し連結・再適用・入出力) */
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
    // (再適用・戻す) と同じく state を取り直す。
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
    toast(reapplyMessage("辞書を再適用しました", r));
  });
  document.getElementById("btn-reapply-page").addEventListener("click", async function () {
    if (S.page >= S.TOTAL) { return; }
    var pg = S.PAGES[S.page];
    var r = await rpc("reapplyDictPage", pageArgs(pg));
    ui.invalidate(pg.fileIndex, pg.pageInFile);  // 置換で SVG が変わるため当該ページを再生成
    await ui.reloadState();
    ui.render();
    toast(reapplyMessage("このページに再適用しました", r));
  });
  document.getElementById("btn-dict-export").addEventListener("click", async function () {
    var r = await rpc("dictJson");
    downloadBlob("dictionary.json", r.json, "application/json");
    setHint("辞書を書き出しました（" + (r.count || 0) + " 件）");
  });
  document.getElementById("btn-dict-import").addEventListener("click", async function () {
    var f = await pickOneFile("application/json", ".json");
    if (!f) { return; }
    var text = await f.text();
    var r;
    try {
      r = await rpc("dictImportJson", { json: text });
    } catch (e) {
      // 件数上限超過・読み込み失敗はサーバが理由付きで拒否する。握り潰すと
      // 「押しても何も起きない」になるので、必ず理由を出す。
      toast(errText(e, "辞書を読み込めませんでした"), "error");
      return;
    }
    dictState = r; renderDict();
    // 捨てた件数も必ず出す (取り込み件数だけ見せると、壊れた要素が黙って消える)。
    var msg = "辞書を読み込みました（" + (r.imported || 0) + " 件";
    if (r.skipped) { msg += "、" + r.skipped + " 件は形式が不正のため読み飛ばし"; }
    setHint(msg + "）");
  });
}

export { initDict, activateTab, wireConfirmPick, escMultiline };
