// =============================================================================
// export.js — 手順 4「書き出し」(範囲・ファイル名・SVG と PDF の保存)
// =============================================================================
// 画面全体の描き直しと解析の待ちは app.js が持つので、`initExport` で受け取って呼ぶ。
import { esc, errText, toast, setHint, downloadBlob, b64ToBytes } from "./dom.js";
import { parseSpec } from "./geometry.js";
import {
  S, pageArgs, allParsed, exportPageList, expCount, zipName, chunkBySize, pdfJobs, exportFormat, svgNameTail, outGray,
  figSelOf, figCount, exportFigureList, matchTotals, editTotals,
} from "./state.js";
import { buildFigSelist } from "./figure.js";

let ui = null; // { app, render, renderFileCards, waitParsed } を app.js が渡す
function initExport(deps) { ui = deps; wireExportPane(); }

/** 範囲・名前・形式の入力と、書き出しのボタン */
function wireExportPane() {
  ui.app.querySelectorAll(".segment [data-mode]").forEach(function (b) {
    b.addEventListener("click", function () { S.expMode = b.dataset.mode; refreshExport(); });
  });
  document.getElementById("exp-file").addEventListener("change", function () { S.expFile = +this.value; refreshExport(); });
  document.getElementById("exp-spec").addEventListener("input", refreshExport);
  document.getElementById("exp-name").addEventListener("input", function () {
    expName.edited = true;
    if (S.gray) { buildFigSelist("fig-selist"); }
  });
  document.getElementById("exp-gray-check").addEventListener("change", function () {
    S.grayOut = this.checked;
    ui.render();
  });
  ui.app.querySelectorAll("#exp-format [data-format]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (S.expFormat === b.dataset.format) { return; }
      S.expFormat = b.dataset.format;
      ui.render();
    });
  });
  document.getElementById("btn-export").addEventListener("click", doExport);
}

// 書き出し範囲テキスト入力の現在値 (state.js は DOM 非依存のため引数で渡す)
function expSpecValue() { return document.getElementById("exp-spec").value; }

// 「ファイル名：」の案内 (名前の入力欄を出さないとき)。形式とグレーモードで替わる
function exportNameHint() {
  if (exportFormat() === "pdf") {
    return outGray() ? "元ファイル名_抽出_gray.pdf（元が複数なら pdf_export_gray.zip にまとめます）"
      : "元ファイル名_抽出.pdf（元が複数なら pdf_export.zip にまとめます）";
  }
  if (S.gray) { return "元ファイル名_p8_fig1_gray.svg …（svg_export_gray.zip にまとめます）"; }
  return outGray() ? "元ファイル名_p1_gray.svg, _p2_gray.svg …（svg_export_gray.zip にまとめます）"
    : "元ファイル名_p1.svg, _p2.svg …（svg_export.zip にまとめます）";
}

// 今の設定で書き出す一覧 ([{fileIndex, pageInFile}]、グレーモードは図ごとに clip 付き)。
// PDF 書き出しは「表示中のページのみ」も同じ一覧の経路で扱う。
function exportItems() {
  if (S.gray) { return exportFigureList(); }
  if (S.expMode === "page") {
    var pg = S.PAGES[S.page];
    return pg ? [pageArgs(pg)] : [];
  }
  return exportPageList(expSpecValue(), parseSpec);
}

// 名前の入力欄の状態。`key` は欄の意味を決める「形式・元ファイル・1 個か複数か」、`def` は
// 既定値、`edited` は利用者が書き換えたか。`key` が替わったら入れた名前を持ち越さず既定値に戻す。
// 書き換えていない間は、既定値の変化 (1 個のときのページの移動など) に付いていく。
var expName = { key: null, def: "", edited: false };

function stemOf(fi) { return S.FILES[fi] ? S.FILES[fi].name.replace(/\.pdf$/i, "") : ""; }

// 対象の元ファイルが 1 本のときだけ、名前の入力欄を案内の代わりに出す。
function syncExportName(list, jobs) {
  var input = document.getElementById("exp-name");
  var suffix = document.getElementById("exp-name-suffix");
  var show = jobs.length === 1;
  input.hidden = suffix.hidden = !show;
  document.getElementById("exp-name-hint").hidden = show;
  // 0 件はページ指定を打ち直す途中でも通るので、入れた名前を残す
  if (!show) { if (jobs.length) { expName.key = null; } return; }
  var fi = jobs[0].fileIndex, pdf = exportFormat() === "pdf", single = list.length === 1;
  // 元ファイルを外すと後ろのファイルが同じ番号に来るので、名前も鍵に入れる
  var kind = (pdf ? "pdf" : (S.gray ? "gray" : "svg") + (single ? "-single" : "")) + (outGray() ? "-g" : "");
  var key = [kind, fi, stemOf(fi)].join(":");
  if (key !== expName.key) { expName.key = key; expName.edited = false; }
  expName.def = stemOf(fi) + (pdf ? "_抽出" + (outGray() ? "_gray" : "") : single ? svgNameTail(list[0]) : "");
  if (!expName.edited) { input.value = expName.def; }
  suffix.textContent = pdf ? ".pdf" : single ? ".svg"
    : S.gray ? svgNameTail(list[0]) + ".svg …（ZIP は _gray_svg.zip）"
    : outGray() ? "_p1_gray.svg, _p2_gray.svg …（ZIP は _gray_svg.zip）" : "_p1.svg, _p2.svg …（ZIP は _svg.zip）";
}

// SVG の書き出しに使う、利用者が決めた名前。既定のままなら `null` (今までの名前の付け方に任せる)
function typedSvgName() {
  var input = document.getElementById("exp-name");
  if (input.hidden || !expName.edited || exportFormat() === "pdf") { return null; }
  var name = input.value.trim().replace(/\.svg$/i, "");
  return name && name !== expName.def ? name : null;
}

// 「採用した図」の一覧に出す書き出し予定名。今の範囲に入らない図は元の名前のまま
function figName(it) {
  var list = exportItems(), typed = typedSvgName();
  var inRange = list.some(function (x) {
    return x.fileIndex === it.fileIndex && x.pageInFile === it.pageInFile && x.figIndex === it.figIndex;
  });
  if (typed === null || !inRange) { return stemOf(it.fileIndex) + svgNameTail(it) + ".svg"; }
  return typed + (list.length === 1 ? "" : svgNameTail(it)) + ".svg";
}

function refreshExport() {
  ui.app.querySelectorAll(".segment [data-mode]").forEach(function (b) {
    b.setAttribute("aria-pressed", b.dataset.mode === S.expMode ? "true" : "false");
  });
  document.getElementById("exp-spec-row").style.display = S.expMode === "spec" ? "flex" : "none";
  var sel = document.getElementById("exp-file");
  sel.innerHTML = S.FILES.map(function (f, i) {
    return '<option value="' + i + '">' + esc(f.name) + "（" + f.pages + "ページ）</option>";
  }).join("");
  if (S.expFile >= S.FILES.length) { S.expFile = 0; }
  sel.value = String(S.expFile);
  var num = S.gray ? (S.expMode === "page" ? figSelOf(S.page).length : figCount()) : expCount(expSpecValue(), parseSpec);
  document.getElementById("exp-num").textContent = num;
  var items = exportItems();
  var jobs = pdfJobs(items);
  syncExportName(items, jobs);
  if (S.gray) { buildFigSelist("fig-selist"); }
  // 書き出す個数はフッターの案内にも出す。範囲のボタン・ファイル選択・ページ指定の
  // 入力は `ui.render()` を通らずここだけを呼ぶため、案内の文言もここで作らないと古い件数が残る。
  // グレーモードの案内は採用した図の数を出す別の文言なので、`ui.render()` 側に置いたままにする。
  if (S.phase === 4 && exportFormat() === "pdf") {
    setHint(num === 0 ? "書き出すページがありません"
      : jobs.length <= 1 ? num + " ページを 1 個の PDF に保存します"
      : jobs.length + " 個の PDF を zip にまとめて保存します");
  } else if (S.phase === 4 && !S.gray) {
    setHint(num === 0 ? "書き出すページがありません"
      : num === 1 ? "1 個の SVG を保存します"
      : num + " 個の SVG を zip にまとめて保存します");
  }
  document.getElementById("btn-export").disabled = S.exporting || (S.gray && num === 0);
}

/** 書き出しの始めと終わりに呼ぶ。途中で次の書き出しを始めたりファイルを外したりすると、先の仕事が
 *  捨てられたり、番号がずれて別のファイルのページが混ざったりするので、その間は押せなくする */
function setExporting(on) {
  S.exporting = on;
  document.getElementById("btn-export").disabled = on;
  document.getElementById("exp-progress").hidden = true;
  ui.renderFileCards();
}

// 書き出し完了トーストへ連結する「背景色を採れなかった箇所」の追記。件数が 0 なら
// 空文字列 (既存の完了トーストの文言は変えないため、足さない)。
function coverSuffix(n) { return n ? " / 背景色を取得できなかった " + n + " か所は、白い四角にしました" : ""; }

// ZIP 集約 1 リクエストの送信バイト予算。サーバの RPC 本文上限 (8 MiB) の 9 割を使い、
// 残りは JSON の外枠 (メソッド名・引数キー) の余白に充てる。
var ZIP_REQUEST_BUDGET = Math.floor(8 * 1024 * 1024 * 0.9);
var _utf8 = new TextEncoder();
// 1 entry が JSON 本文に占めるバイト数。SVG は引用符が多くエスケープで膨らむので、
// 文字数ではなく直列化後の実バイト数で数える (区切りのカンマ分を 1 足す)。
function entryRequestBytes(e) { return _utf8.encode(JSON.stringify(e)).length + 1; }

// 複数 ZIP に分かれたときの各本の名前 (`sample_svg.zip` → `sample_svg_1.zip`)。
function zipPartName(base, index) { return base.replace(/\.zip$/i, "") + "_" + index + ".zip"; }

async function doExport() {
  if (S.exporting) { return; }
  var list = exportItems();
  if (!list.length) {
    setHint(S.gray ? "採用した図がありません。ページ上の候補をクリックしてください。" : "書き出す対象のページがありません。");
    return;
  }
  setExporting(true);
  try {
    // 複数ページの書き出しは解析が終わるまで待つ (表示と件数を揃えてから書き出す)。
    var needsAll = !S.gray && S.expMode !== "page";
    if (needsAll && !(await ui.waitParsed(allParsed))) { return; }
    var prog = document.getElementById("exp-progress");
    prog.hidden = false; prog.max = list.length; prog.value = 0;
    if (exportFormat() === "pdf") { await exportPdf(list, prog); } else { await exportEntries(list, prog); }
  } catch (e) {
    // 失敗を握り潰すと「押しても何も起きない」になる。理由を出して再試行できる状態へ戻す。
    toast(errText(e, "書き出しに失敗しました"), "error");
    setHint("書き出しに失敗しました。内容を確認して、もう一度お試しください。");
  } finally {
    setExporting(false);
  }
}

// `exportSvg` の引数に利用者の名前とグレーか (`gray`) を足す。`single` ならその名前のまま、複数なら
// 元ファイル名の代わり
function withSvgName(args, name, single, gray) {
  var withGray = Object.assign({ grayscale: gray }, args);
  return name === null ? withGray : Object.assign({ name: name, nameAs: single ? "file" : "prefix" }, withGray);
}

// `exportSvg` をページ (または図) ごとに呼び、1 件なら直接ダウンロード、複数は ZIP へ集約する。
// 既存の全ページ書き出しと図の書き出しで同じ経路を使う (進捗・ZIP 分割・文言を二重に持たない)。
async function exportEntries(list, prog) {
  // 総数が既知の i/N を進捗バーでも示す (フッター文字だけでは固まったように見える)。SVG 変換は
  // ページごとに `exportSvg` を呼んで進捗を刻む。
  var entries = [];
  var coverFallbackTotal = 0;
  // 書き出しの途中で欄やチェックを替えても、名前やカラーとグレーが混ざらないよう先に採る
  var typed = typedSvgName(), gray = outGray();
  for (var i = 0; i < list.length; i++) {
    setHint("書き出し中 " + (i + 1) + "/" + list.length);
    var svgArgs = withSvgName(list[i], typed, list.length === 1, gray);
    var item;
    if (list[i].clip) {
      // グレーモード (図の切り出し) はどのページ・どの図で失敗したかが分からないと
      // 探し直せない。カラー側 (clip 無し) は元の文言のまま出す。
      try {
        item = await rpc("exportSvg", svgArgs);
      } catch (e) {
        throw new Error((list[i].pageInFile + 1) + " ページ目の図 " + (list[i].figIndex || "") + ": " + errText(e));
      }
    } else {
      item = await rpc("exportSvg", svgArgs);
    }
    coverFallbackTotal += item.coverFallback || 0;
    entries.push({ name: item.name, text: item.svg });
    prog.value = i + 1;
  }
  if (entries.length === 1) {
    // `downloadBlob` はブラウザ任せの保存で、ブロックされたかを Web API から検知できないので、
    // 完了を断定しない文言にする。
    downloadBlob(entries[0].name, entries[0].text, "image/svg+xml");
    setHint('<b style="color:var(--good-ink)">1個のSVGのダウンロードを開始しました。</b>');
    toast("1個のSVGのダウンロードを開始しました" + coverSuffix(coverFallbackTotal));
    return;
  }
  // 複数ページは ZIP へ集約する — N 個の個別ダウンロード (Edge の連続 DL 確認に
  // 阻まれ、ダウンロードフォルダも散らかる) を避ける。集約はサーバ側 `zipEntries`。
  // 1 リクエストの本文上限を超える量は複数本へ分ける (1 本に詰めると書き出しごと失敗する)。
  // 1 個で上限を超えるもの (大きな透過写真のあるページなど) は、ZIP にせずそのまま保存する。
  var parts = chunkBySize(entries, entryRequestBytes, ZIP_REQUEST_BUDGET), chunks = parts.chunks;
  parts.big.forEach(function (e) { downloadBlob(e.name, e.text, "image/svg+xml"); });
  var bigNote = parts.big.length ? "大きい " + parts.big.length + " 個は ZIP に入れず、そのまま保存しました" : "";
  if (!chunks.length) {
    setHint('<b style="color:var(--good-ink)">' + bigNote + "。</b>");
    toast(bigNote + coverSuffix(coverFallbackTotal));
    return;
  }
  var base = zipName(list, gray);
  var total = 0;
  for (var c = 0; c < chunks.length; c++) {
    setHint(chunks.length === 1 ? "ZIP にまとめています…"
      : "ZIP にまとめています… " + (c + 1) + "/" + chunks.length);
    var z = await rpc("zipEntries", Object.assign({ entries: chunks[c] }, typed === null ? {} : { name: typed, grayscale: gray }));
    var zipFile = z.name || base;
    downloadBlob(chunks.length === 1 ? zipFile : zipPartName(zipFile, c + 1),
      b64ToBytes(z.zipBase64), "application/zip");
    total += z.count;
  }
  var suffix = chunks.length === 1 ? " ZIP でダウンロード開始しました。" : " ZIP " + chunks.length + " 本に分けてダウンロード開始しました。";
  if (bigNote) { bigNote = " / " + bigNote; }
  setHint('<b style="color:var(--good-ink)">' + total + "個のSVGを" + suffix + bigNote + "</b>");
  toast(total + "個のSVGを" + (chunks.length === 1 ? " ZIP 1 ファイルで" : " ZIP " + chunks.length + " ファイルに分けて") + "ダウンロード開始しました" + bigNote + coverSuffix(coverFallbackTotal));
}

// 1 回の `exportPdfAdd` で送るページ (図) の数。サーバは書き出しの間ロックを握るので、
// 文字の多いページが続くと 1 回で数十秒かかり、その間ほかの操作がすべて待たされる。
// 少しずつ送ってロックを手放す間をつくり、進捗も細かく刻む。
var PDF_ADD_BATCH = 20;

// PDF 書き出し: 開始 → 元ファイルごとにページを少しずつ足す (最後の回に `last`) → 完了。
// PDF はサーバの一時フォルダに溜まり、完了で 1 本の PDF (元が複数なら ZIP) が返る。
async function exportPdf(list, prog) {
  var jobs = pdfJobs(list);
  // 名前の入力欄は元が 1 本のときだけ出ている。サーバは元が 2 本以上なら名前を読まない
  var name = jobs.length === 1 ? document.getElementById("exp-name").value : null;
  var jobId = (await rpc("exportPdfBegin", { grayscale: outGray() })).jobId;
  var done = 0;
  var coverFallbackTotal = 0;
  var end;
  try {
    for (var j = 0; j < jobs.length; j++) {
      var items = jobs[j].items;
      for (var k = 0; k < items.length; k += PDF_ADD_BATCH) {
        setHint("書き出し中 " + (done + 1) + "/" + list.length);
        var last = k + PDF_ADD_BATCH >= items.length;
        var args = { jobId: jobId, fileIndex: jobs[j].fileIndex, items: items.slice(k, k + PDF_ADD_BATCH), last: last };
        if (last && name !== null) { args.name = name; }
        var r = await rpc("exportPdfAdd", args);
        done += r.pages;
        coverFallbackTotal += r.coverFallback || 0;
        prog.value = done;
      }
    }
    end = await rpc("exportPdfEnd", { jobId: jobId });
  } catch (e) {
    // 書きかけの PDF をサーバに残さない。捨てる処理の失敗は元の失敗を隠さないよう無視する
    try { await rpc("exportPdfAbort", { jobId: jobId }); } catch (_ignored) { /* 無視 */ }
    throw e;
  }
  var zip = /\.zip$/i.test(end.name);
  downloadBlob(end.name, b64ToBytes(end.base64), zip ? "application/zip" : "application/pdf");
  // `downloadBlob` は保存の成否を検知できないので、SVG と同じく完了を断定しない文言にする
  if (!zip) {
    setHint('<b style="color:var(--good-ink)">1個のPDFのダウンロードを開始しました。</b>');
    toast("1個のPDFのダウンロードを開始しました" + coverSuffix(coverFallbackTotal));
    return;
  }
  setHint('<b style="color:var(--good-ink)">' + end.count + "個のPDFを ZIP でダウンロード開始しました。</b>");
  toast(end.count + "個のPDFを ZIP 1 ファイルでダウンロード開始しました" + coverSuffix(coverFallbackTotal));
}

/** 手順 4 のまとめの表 (PDF / 用語の置換 / ページの編集)。0 の項目は省く */
function exportSummaryRows() {
  var mt = matchTotals(), et = editTotals();
  var terms = [];
  if (mt.applied) { terms.push("置換 <b>" + mt.applied + "</b> か所（<b>" + mt.pages + "</b> ページ）"); }
  if (mt.pending) { terms.push("未置換 <b>" + mt.pending + "</b> か所"); }
  if (mt.scanned) { terms.push("対象外（スキャン画像） <b>" + mt.scanned + "</b> ページ"); }
  if (!terms.length) { terms.push("辞書に一致した語はありません"); }
  var edits = [];
  if (et.pages) {
    edits.push("編集したページ <b>" + et.pages + "</b>");
    if (et.removed) { edits.push("削除 <b>" + et.removed + "</b>"); }
    if (et.borders) { edits.push("枠線 <b>" + et.borders + "</b>"); }
    if (et.covers) { edits.push("文字追加 <b>" + et.covers + "</b>"); }
    if (et.texts) { edits.push("文字修正 <b>" + et.texts + "</b>"); }
    if (et.turned) { edits.push("向き <b>" + et.turned + "</b> ページ"); }
  } else { edits.push("編集したページはありません"); }
  function row(th, items) { return "<tr><th>" + th + "</th><td>" + items.map(function (x) { return "<span>" + x + "</span>"; }).join("") + "</td></tr>"; }
  return row("PDF", ["<b>" + S.FILES.length + "</b> ファイル・全 <b>" + S.TOTAL + "</b> ページ"]) +
    row("用語の置換", terms) + row("ページの編集", edits);
}

export { initExport, refreshExport, exportSummaryRows, exportNameHint, figName };
