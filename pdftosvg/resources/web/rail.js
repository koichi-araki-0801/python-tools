// =============================================================================
// rail.js — ページを選ぶ部品 (左の一覧と「ページへ移動」)
// =============================================================================
// 状態は `state.js` の `S` を読み、状態変更後の再描画だけは `initRail` で注入された
// `render` (app.js) へ委譲する。レールは手順 2 (`#pagenav`) と手順 3 (`#pagenav-3`) で
// 同一実装を共有する。ページの確認状態は持たず、行のタグは件数 (`S.matches2` / `S.edits3`)
// から毎回描く。

import { esc, svg, fileIcon, chevD, chevL } from "./dom.js";
import { S, dictIsBlank, railPages, matchTotals, editTotals } from "./state.js";

var FILTERS = {
  2: [{ v: "matched", t: "辞書に一致したページだけ" }, { v: "all", t: "すべてのページ" }],
  3: [{ v: "all", t: "すべてのページ" }, { v: "edited", t: "編集したページだけ" }],
};
var EMPTY_NOTE = "この絞り込みに該当するページはありません";

// app.js から注入される再描画フック ({ render })
var ui = { render: function () {} };
function initRail(deps) { ui = deps; }

/** 行の右端のタグ。0 の項目は省き、すべて 0 なら出さない */
function rowTag(g) {
  var parts = [];
  if (S.phase === 2) {
    var m = S.matches2[g] || { applied: 0, pending: 0 };
    if (m.applied) { parts.push("置換 " + m.applied); }
    if (m.pending) { parts.push("未置換 " + m.pending); }
  } else {
    var e = S.edits3[g] || {};
    if (e.removed) { parts.push("削除 " + e.removed); }
    if (e.borders) { parts.push("枠線 " + e.borders); }
    if (e.covers) { parts.push("文字追加 " + e.covers); }
    if (e.texts) { parts.push("文字修正 " + e.texts); }
    if (e.turn) { parts.push("向き"); }
  }
  return parts.length ? '<span class="tg t-count">' + parts.map(function (p) { return "<span>" + p + "</span>"; }).join(" ・ ") + "</span>" : "";
}

function railTitle() {
  if (S.phase === 2) {
    var t = matchTotals();
    return "全 <b>" + S.TOTAL + "</b> ページ　辞書に一致 <b>" + t.pages + "</b> ページ" +
      (t.scanned ? "　対象外 <b>" + t.scanned + "</b>" : "");
  }
  return "全 <b>" + S.TOTAL + "</b> ページ　編集したページ <b>" + editTotals().pages + "</b>";
}

function buildRail(navId) {
  var filt = S.filterFor[S.phase];
  var visible = railPages(S.phase);
  var html = '<div class="pl-head"><div class="pl-title">' + railTitle() + "</div>";
  // 辞書が空の間は全ページを出すので、絞り込みは選ばせない
  var fixed = S.phase === 2 && dictIsBlank();
  html += fixed ? "</div>" : '<select class="pl-filter">' + FILTERS[S.phase].map(function (f) {
    return '<option value="' + f.v + '"' + (f.v === filt ? " selected" : "") + ">" + f.t + "</option>";
  }).join("") + "</select></div>";
  html += '<div class="pl-body">';
  var anyRow = false;
  S.FILES.forEach(function (f, fi) {
    var start = S.FILE_START[fi] || 0;
    var idxs = visible.filter(function (g) { return g >= start && g < start + f.pages; });
    if (idxs.length === 0) { return; }
    anyRow = true;
    var key = S.phase + ":" + fi; var isColl = !!S.collapsed[key];
    html += '<div class="pl-file' + (isColl ? " collapsed" : "") + '">' +
      '<span class="fname" data-fcoll="' + fi + '">' + svg(fileIcon, 13, undefined, "fic") + esc(f.name) + "</span>" +
      '<span class="fcount">' + idxs.length + "</span>" +
      '<span class="fchev" data-fcoll="' + fi + '">' + svg(chevD, 15) + "</span></div>";
    if (!isColl) {
      idxs.forEach(function (g) {
        var n = g - start + 1;
        html += '<div class="pg-row2' + (g === S.page ? " current" : "") + '" data-g="' + g + '">' +
          '<span class="dot">' + n + '</span><span class="lbl">' + n + " ページ</span>" + rowTag(g) + "</div>";
      });
    }
  });
  if (!anyRow) { html += '<div class="empty-note" style="padding:48px 16px"><div class="et">' + EMPTY_NOTE + "</div></div>"; }
  html += "</div>";
  var nav = document.getElementById(navId);
  nav.innerHTML = html;
  if (!fixed) {
    nav.querySelector(".pl-filter").addEventListener("change", function () { S.filterFor[S.phase] = this.value; ui.render(); });
  }
  nav.querySelectorAll("[data-fcoll]").forEach(function (el) {
    el.addEventListener("click", function (e) {
      e.stopPropagation(); var k = S.phase + ":" + el.dataset.fcoll; S.collapsed[k] = !S.collapsed[k]; ui.render();
    });
  });
  nav.querySelectorAll(".pg-row2").forEach(function (r) {
    r.addEventListener("click", function () { S.page = +r.dataset.g; ui.render(); });
  });
}

// ── 「ページへ移動」(ファイルの選択・ページ番号・前後) ──
// 手順 2 (`#pgnav-2`) と手順 3 (`#pgnav-3`) に 1 つずつ作る。レールの絞り込みに出ていないページへも
// 番号で移動できる。

/** ファイル fileIndex のページ番号 value (1 始まりの文字列) を通し index にする。
 *  番号は 1〜そのファイルのページ数へ丸め、数字でなければ 1 とみなす。ファイルが無ければ -1 */
function resolveJump(files, fileStart, fileIndex, value) {
  var f = files[fileIndex]; if (!f) { return -1; }
  var n = parseInt(value, 10);
  if (!isFinite(n)) { n = 1; }
  n = Math.max(1, Math.min(f.pages, n));
  return (fileStart[fileIndex] || 0) + (n - 1);
}

function buildPageJump(hostId) {
  var host = document.getElementById(hostId); if (!host) { return; }
  var pg = S.PAGES[S.page]; if (!pg) { host.innerHTML = ""; return; }
  var f = S.FILES[pg.fileIndex];
  host.innerHTML =
    '<button type="button" class="pj-btn" data-pj="prev" title="前のページ"' + (S.page === 0 ? " disabled" : "") + ">" + svg(chevL, 16) + "</button>" +
    '<select class="pj-file" aria-label="ファイル">' + S.FILES.map(function (x, i) {
      return '<option value="' + i + '"' + (i === pg.fileIndex ? " selected" : "") + ">" + esc(x.name) + "</option>";
    }).join("") + "</select>" +
    '<input class="pj-num" type="number" min="1" max="' + f.pages + '" value="' + (pg.pageInFile + 1) + '" aria-label="ページ番号">' +
    '<span class="pj-of">/ ' + f.pages + " ページ</span>" +
    '<button type="button" class="btn outline pj-go" data-pj="go">移動</button>' +
    '<button type="button" class="pj-btn" data-pj="next" title="次のページ"' + (S.page >= S.TOTAL - 1 ? " disabled" : "") + ">" + svg(chevD, 16) + "</button>";
  var sel = host.querySelector(".pj-file"), num = host.querySelector(".pj-num");
  function go() {
    var g = resolveJump(S.FILES, S.FILE_START, +sel.value, num.value);
    if (g < 0) { return; }
    S.page = g; ui.render();
  }
  host.querySelector('[data-pj="go"]').addEventListener("click", go);
  num.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); go(); } });
  // ファイルを切り替えたら番号入力の上限をそのファイルに合わせ、1 ページ目へ (移動は「移動」で確定)
  sel.addEventListener("change", function () { var x = S.FILES[+sel.value]; if (x) { num.max = x.pages; num.value = 1; } });
  host.querySelector('[data-pj="prev"]').addEventListener("click", function () { if (S.page > 0) { S.page--; ui.render(); } });
  host.querySelector('[data-pj="next"]').addEventListener("click", function () { if (S.page < S.TOTAL - 1) { S.page++; ui.render(); } });
}

export { initRail, buildRail, buildPageJump, resolveJump };
