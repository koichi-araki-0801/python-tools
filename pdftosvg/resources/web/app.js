// =============================================================================
// app.js — PdfToSvg フロントエンド (4 ステップ状態機械の本体)
// =============================================================================
// 役割: 4 ステップ状態機械として、データ・ページ描画・編集・書き出しを
// Python バックエンド (`window.rpc`) に接続する。状態に依存しない純粋ヘルパは
// `dom.js` / `geometry.js` が持つ (type="module" で読込)。
import {
  svg, esc, fileIcon, xIcon, ckMark, errText, setHint, toast, closeToast, addSelBox, pickViaInput,
} from "./dom.js";
import { clientToPage, rectFromDrag, pageSizeOf } from "./geometry.js";
import {
  S, pkey, pageArgs, allParsed,
  applyState, applyParsed, syncParsed, parseProgress, resetPhaseUi, advancePhase, exportFormat, outGray,
  figKey, svgKey, svgKeys, figSelPeek, figCount, seedFigSel,
  phaseAfterLoad, phaseBeforeExport, phaseBeforeTrim, stepAllowed, skipsPhase2, firstEditablePage2, landOnPhase2,
  matchCount, dictIsBlank, nextMatched, scannedCountOf, scannedTotal, matchTotals,
} from "./state.js";
import { initRail, buildRail, buildPageJump } from "./rail.js";
import { initDict, activateTab, pickDict, wireConfirmPick, escMultiline } from "./dict.js";
import { initExport, refreshExport, exportSummaryRows, exportNameHint, figName } from "./export.js";
import { initFigure, buildFigRail, drawFigOverlay, installFigDrag } from "./figure.js";
import {
  initOverlays, drawCoverOverlay, installCoverDrag, commitCoverText, commitCoverBox, syncCoverBox, clearCoverSel,
  drawBorderOverlay, installBorderDrag, commitBorderStyle, shownBorderWidth, clearBorderSel,
} from "./rect-overlay.js";
import { initTextEdit, syncTextForm, hasPendingText } from "./text-edit.js";
import {
  initMove, drawMoveOverlay, refitMoveOverlay, installMoveDrag, installScaleDrag, wireScaleOpts, selectInRegion, selectAll, clickSelect, reselect, reserve, selectionMark, selectedIds, textFormIds, refreshSel, pendingIds, undoneAreas, turnSel,
  editableTextIds, isMoveActive, afterMoves, resetPercent, clearMoveSel, handleMoveKey,
  cutSel, copySel, pasteHere, dropClipboard, paintCutMarks, handleClipKey, syncClipButtons,
} from "./move.js";

(function () {
  "use strict";

  var app = document.getElementById("app");

  // 可変状態は state.js の `S` に集める (導出・遷移の関数も同居)。

  async function pickPdfFiles() {
    return await pickViaInput(".pdf,application/pdf", true);
  }

  async function uploadPdf(name, buf) {
    // セッショントークンは `rpc.js` の `__authHeaders` が載せる (`/upload` も非安全メソッド
    // なのでサーバが要求する)。
    var res = await fetch("/upload?name=" + encodeURIComponent(name), {
      method: "POST",
      headers: window.__authHeaders({ "Content-Type": "application/octet-stream" }),
      body: buf,
    });
    var j = await res.json();
    if (!j.ok) { throw new Error(j.error || "アップロードに失敗しました"); }
    return j.data;
  }

  // 受け止める処理の無い失敗 (サーバの拒否・通信の切断) も、黙って終わらせず理由を出す。操作ごとに
  // `catch` を書かなくても、ボタンの処理が投げた例外はすべてここへ来る。
  window.addEventListener("unhandledrejection", function (e) {
    toast(errText(e.reason, "操作に失敗しました"), "error");
  });
  document.querySelector("#toast .toast-close").addEventListener("click", closeToast);

  // ── 読み込み ──
  // 開いた PDF について知らせること (`state` の件数の名前 -> 文)。ページの要素が欠けたり背景が白紙に
  // なったりするので、黙っておかない。件数が前に知らせたときから変わったものだけを出す。
  var NOTICES = {
    truncated: function (n) { return n + " ページが要素数の上限を超えたため、一部の要素を読み飛ばしました"; },
    failedPages: function (n) { return n + " ページを解析できませんでした。白紙のまま書き出されます"; },
    noBackground: function (n) { return n + " ページは大きすぎて背景画像を生成できませんでした"; },
    ocrPages: function (n) { return "画像 + OCR 文字のページを " + n + " ページ検出しました。置換箇所は画像の上に四角と文字を重ねます"; },
    unreadableText: function (n) { return n + " ページに、文字を読み取れないフォントがあります（PDF に文字の対応表がありません）。元の PDF と見比べてください"; },
    unshownImages: function (n) { return n + " ページに、変換できない画像があります。元の PDF と見比べてください"; },
  };
  var noticed = {}; // 前に知らせた件数
  async function reloadState() {
    var st = await rpc("state");
    applyState(st);
    noticeDegraded(st);
  }

  function noticeDegraded(st) {
    // 通知は 1 つしか出せないので、同時に起きた分はつなげる
    var msgs = [];
    Object.keys(NOTICES).forEach(function (key) {
      var n = st[key] || 0;
      if (n && n !== (noticed[key] || 0)) { msgs.push(NOTICES[key](n)); }
      noticed[key] = n;
    });
    if (msgs.length) { toast(msgs.join(" / ")); }
  }

  // File 配列を順にアップロードして状態を更新する (クリック選択・D&D 共用)。
  // 1 件が失敗しても残りは続けて取り込み、失敗分だけまとめて通知する。失敗で
  // ループを抜けると後続のファイルが黙って捨てられ、利用者は「選んだのに増えない」
  // 理由を受け取れない (パスワード保護 PDF が混ざる場合に実際に起きた)。
  async function addFiles(files) {
    if (!files || !files.length) { render(); return; }
    if (S.exporting) { toast("書き出しが終わってから追加してください"); return; }
    var failures = [];
    for (var i = 0; i < files.length; i++) {
      setHint("読み込み中 " + (i + 1) + "/" + files.length + ": " + esc(files[i].name));
      try {
        var buf = await files[i].arrayBuffer();
        await uploadPdf(files[i].name, buf);
      } catch (e) {
        failures.push("「" + files[i].name + "」を読み込めませんでした: " + errText(e));
      }
    }
    if (failures.length) { toast(failures.join(" / "), "error"); }
    await reloadState();
    renderFileCards();
    render();
    runParseLoop();
  }

  // ── 裏でのページの解析 ──
  // 開くときはページ数だけを数えて応答が返る (大きな PDF でも待たせない)。ここで `parsePages` を
  // 繰り返し呼び、解析が済んだページから件数を画面に反映する。RPC はサーバで 1 本ずつ処理される
  // ので、この間のクリックや表示の呼び出しとぶつからない。未解析のページを表示したときは、
  // 表示の RPC (`pageSvg`) がそのページをその場で解析する。
  var parseLoopRunning = false;
  var parseLoopFailed = false;  // 解析ループが例外で止まった (待っている操作は取り消す。自動では再開しない)
  var parseWaiters = [];
  var PARSE_RENDER_INTERVAL_MS = 1000;  // 解析中に画面を描き直す間隔 (レールの描き直しが重いため)

  function renderParseProgress() {
    var p = parseProgress();
    var el = document.getElementById("parse-progress");
    el.hidden = allParsed();
    el.title = el.textContent = "ページを解析中 " + p.done + " / " + p.total;
    document.getElementById("parse-wait-text").textContent = el.textContent;
  }

  function wakeParseWaiters() {
    parseWaiters = parseWaiters.filter(function (w) { return !w(); });
  }

  /** 解析の残りがあるファイルの fileId。無ければ null。 */
  function nextUnparsedFileId() {
    for (var i = 0; i < S.FILES.length; i++) {
      var start = S.FILE_START[i];
      for (var g = start; g < start + S.FILES[i].pages; g++) {
        if (!S.parsed[g]) { return S.FILES[i].fileId; }
      }
    }
    return null;
  }

  /** 手順 2 のフッターの案内 (件数)。手順 3 の件数は左の一覧に出る。 */
  function countHint() {
    if (S.phase === 3) { return ""; }
    var mt = matchTotals();
    return "用語の置換 — 辞書に一致 <b>" + mt.pages + "</b> ページ ・ 置換 <b>" + mt.applied + "</b> か所 / 未置換 <b>" + mt.pending + "</b> か所";
  }

  /** 解析中の定期的な描き直し。件数を出す部分 (ファイルカード・ヒント・レール) だけを描き直し、
   *  手順 2 / 3 の編集中のページ (SVG) は作り直さない (操作の途中で DOM が差し替わらないように)。 */
  function refreshCounts() {
    renderFileCards();
    if ((S.phase === 2 || S.phase === 3) && S.TOTAL) {
      setHint(countHint());
      buildRail(S.phase === 2 ? "pagenav" : "pagenav-3");
    } else if (S.phase === 1) {
      render();
    }
  }

  /** 表示中のページの件数が分かったときに、件数で中身の決まる右のパネルだけを描き直す。 */
  function renderPageSide() {
    if (S.phase === 2) { renderConfirm(); }
    if (S.phase === 3) { syncClipButtons(); renderHowto(); }
  }

  async function runParseLoop() {
    if (parseLoopRunning) { return; }
    parseLoopRunning = true;
    parseLoopFailed = false;
    var lastRender = 0;
    try {
      for (var fileId = nextUnparsedFileId(); fileId !== null; fileId = nextUnparsedFileId()) {
        var res = await rpc("parsePages", { fileId: fileId });
        // 待つ間に取り直した件数。待つ間にページを移ることがあるので、表示中のページは応答の後に見る
        var st = res.missing || res.pages.length ? null : await rpc("state");
        var counted = S.parsed[S.page];
        if (res.missing) {
          // 解析の途中でファイルが一覧から外れた。並びを取り直して続ける。
          await reloadState();
          renderFileCards();
        } else if (!res.pages.length) {
          // サーバでは解析が済んでいる (表示のついでに解析されたページがある)。件数を取り直して
          // 追いつく。それでも同じファイルが残るなら、それ以上は進まないのでやめる。
          syncParsed(st);
          if (nextUnparsedFileId() === fileId) { break; }
        } else {
          applyParsed(res);
        }
        if (!counted && S.parsed[S.page]) { renderPageSide(); }
        renderParseProgress();
        wakeParseWaiters();
        if (Date.now() - lastRender >= PARSE_RENDER_INTERVAL_MS) {
          lastRender = Date.now();
          refreshCounts();
        }
      }
      noticeDegraded(await rpc("state"));
    } catch (e) {
      parseLoopFailed = true;
      toast("ページの解析に失敗しました: " + errText(e), "error");
    } finally {
      parseLoopRunning = false;
      renderParseProgress();
      wakeParseWaiters();
      if (S.phase === 2 || S.phase === 3) {
        // 編集中のページを作り直さない (解析中の描き直しと同じ理由)。件数の部分だけ描き直す。
        refreshCounts();
      } else {
        renderFileCards();
        render();
      }
    }
  }

  var activeWaits = 0;  // 表示中の解析待ちの数。待ち画面は 1 つを共有し、0 になったら消す。

  /** `cond()` が真になるまで解析を待つ。待つ間は進み具合と「やめる」を出す。
   *  真になれば true、「やめる」なら false。「やめる」は待つ操作を取り消すだけで、解析は続ける。
   *  重ねて呼ぶと待ち画面を共有する。先に済んだ待ちでは消さず、「やめる」は残りの待ちをすべて取り消す。 */
  function waitParsed(cond) {
    if (cond()) { return Promise.resolve(true); }
    var box = document.getElementById("parse-wait");
    var cancel = document.getElementById("parse-wait-cancel");
    renderParseProgress();
    activeWaits++;
    box.hidden = false;
    runParseLoop();
    return new Promise(function (resolve) {
      function finish(ok) {
        activeWaits--;
        if (activeWaits === 0) { box.hidden = true; }
        cancel.removeEventListener("click", onCancel);
        resolve(ok);
      }
      function onCancel() {
        parseWaiters = parseWaiters.filter(function (w) { return w !== check; });
        finish(false);
      }
      function check() {
        if (cond()) { finish(true); return true; }
        // 解析ループが例外で止まった、または進まなくなったら待つのをやめる (同じ失敗を繰り返さない)。
        if (!parseLoopRunning) { finish(false); return true; }
        return false;
      }
      cancel.addEventListener("click", onCancel);
      parseWaiters.push(check);
    });
  }

  /** 画面を再読み込みしたとき、サーバに残っているファイルを出し直す。 */
  async function restoreFiles() {
    await reloadState();
    if (!S.TOTAL) { return; }
    renderFileCards();
    render();
    runParseLoop();
  }

  async function doLoad() { await addFiles(await pickPdfFiles()); }

  // ── (1) ファイルカード ──
  function renderFileCards() {
    document.getElementById("filelist-count").textContent =
      S.FILES.length + " ファイル・" + S.TOTAL + " ページ";
    var picked = S.FILES.length > 0;
    document.getElementById("dropzone").classList.toggle("compact", picked);
    setText("dz-title", picked ? "PDF を追加（ドラッグ＆ドロップもできます）" : "ここに PDF をドラッグ＆ドロップ");
    setText("btn-pick-label", picked ? "追加…" : "ファイルを選ぶ…");
    document.getElementById("btn-pick").classList.toggle("primary", !picked);
    document.getElementById("btn-pick").classList.toggle("outline", picked);
    document.getElementById("file-cards").innerHTML = S.FILES.map(function (f, i) {
      var sc = scannedCountOf(i);
      var chip = sc ? '<span class="chip">スキャン画像 ' + sc + " / " + f.pages + " ページ</span>" : "";
      return '<div class="file-card"><div class="fic">' + svg(fileIcon, 20) +
        '</div><div class="fmeta"><div class="fname">' + esc(f.name) + '</div><div class="fsub"><span>' +
        f.pages + " ページ" + (f.size ? " ・ " + f.size : "") + "</span>" + chip + "</div></div>" +
        '<button class="iconbtn" data-removefile="' + f.fileId + '" title="一覧から削除"' + (S.exporting ? " disabled" : "") + ">" + svg(xIcon, 16) + "</button></div>";
    }).join("");
    document.getElementById("file-cards").querySelectorAll("[data-removefile]").forEach(function (b) {
      b.addEventListener("click", async function () {
        await rpc("removeFile", { fileId: +b.dataset.removefile });
        await reloadState();
        renderFileCards();
        render();
        renderParseProgress();
        runParseLoop();
      });
    });
  }

  /** 手順 1 のスキャン画像のバナー。スキャンページが 1 ページ以上あるときだけ出す。
   *  グレーモードのときは出さない (手順 2 を通らないため)。文言は全ページ用と混在用の 2 系統。 */
  function renderScanBanner() {
    var el = document.getElementById("scan-banner"), text = document.getElementById("scan-banner-text");
    var n = scannedTotal();
    if (!n || S.gray) { el.hidden = true; return; }
    var all = skipsPhase2();
    var lines = all
      ? ["<b>選んだ PDF はすべてスキャン画像です（" + n + " ページ）。</b>",
         "文字を持たないため、用語の置換はできません。",
         "手順 2「用語を置換」は省略し、「次へ」で手順 3「ページを編集」に進みます。",
         "文字を置き換えたいときは、手順 3 の「文字追加」で四角と文字を追加します。"]
      : ["<b>スキャン画像のページが " + n + " ページあります。</b>",
         "文字を持たないため、用語の置換はできません（手順 2 の一覧には出ません）。",
         "文字を置き換えたいときは、手順 3 の「文字追加」で四角と文字を追加します。"];
    text.innerHTML = lines.map(function (s) { return "<span>" + s + "</span>"; }).join("");
    el.hidden = false;
  }
  // ── ページ SVG ──
  async function ensureSvg(fi, pi) {
    var k = svgKey(fi, pi);
    if (!S.svgCache[k]) {
      S.svgCache[k] = await rpc("pageSvg", { fileIndex: fi, pageInFile: pi, grayscale: outGray() });
      if (S.svgCache[k].coverFallback) { toast("背景色を取得できなかった " + S.svgCache[k].coverFallback + " か所は、白い四角にしました"); }
    }
    return S.svgCache[k];
  }
  function invalidate(fi, pi) { svgKeys(fi, pi).forEach(function (k) { delete S.svgCache[k]; }); }

  // フィット率 (現行どおりクランプ 0.05〜3) にズーム倍率を掛けた最終スケールを当てる。
  // zoom=1 はページ全体が収まる大きさ。
  function scalePage(svgEl, w, h, editorEl) {
    var avW = Math.max(120, editorEl.clientWidth - 90);
    // 上下の帯の分は `.editor` の padding で空けてある (`watchBars`)。その内側に余白 16px を残す
    var pad = getComputedStyle(editorEl);
    var avH = Math.max(120, editorEl.clientHeight - parseFloat(pad.paddingTop) - parseFloat(pad.paddingBottom) - 16);
    var fit = Math.min(avW / w, avH / h);
    fit = Math.max(0.05, Math.min(fit, 3));
    var sc = fit * curZoom();
    svgEl.style.width = (w * sc) + "px";
    svgEl.style.height = (h * sc) + "px";
  }

  var BAR_GAP_PX = 8; // 帯とページの表示域の間
  /** 上下に浮かぶ帯の実寸を測り、ページの表示域を帯の間に限る。帯がページの端を隠すと、そこの要素を
   *  見ることも選ぶこともできない。窓が狭いと帯が折り返して高くなるので、固定値にせず測り続ける。 */
  function watchBars() {
    app.querySelectorAll(".screen .editor").forEach(function (ed) {
      var bars = Array.from(ed.querySelectorAll(".float-tools, .page-nav, .fig-hint"));
      if (!bars.length) { return; }
      var ob = new ResizeObserver(function () {
        var box = ed.getBoundingClientRect(), top = 0, bottom = 0;
        if (!box.height) { return; } // 表示していない手順
        bars.forEach(function (b) {
          var r = b.getBoundingClientRect(); if (!r.height) { return; }
          if (b.classList.contains("float-tools")) { top = r.bottom - box.top; } else { bottom = Math.max(bottom, box.bottom - r.top); }
        });
        var want = [top, bottom].map(function (v) { return v ? Math.ceil(v) + BAR_GAP_PX + "px" : ""; }).join(" ");
        if (ed.dataset.bars === want) { return; }
        ed.dataset.bars = want;
        ed.style.setProperty("--bar-top", want.split(" ")[0] || "16px");
        ed.style.setProperty("--bar-bottom", want.split(" ")[1] || "16px");
        if (ed.closest(".screen.on")) { rescaleCurrent(); }
      });
      bars.forEach(function (b) { ob.observe(b); });
    });
  }

  // ── キャンバス内ズーム (手順2・3、キャンバスのみ拡大縮小) ──
  function curZoom() { return S.zoomFor[S.phase] || 1; }
  function updateZoomLabel() {
    var el = app.querySelector('[data-screen="' + S.phase + '"] .zoom-ctrl .zpct');
    if (el) { el.textContent = Math.round(curZoom() * 100) + "%"; }
  }
  function setZoom(z) {
    S.zoomFor[S.phase] = Math.max(0.25, Math.min(6, z));
    rescaleCurrent();
  }
  // 再フェッチせず現在表示中の SVG にスケールだけ当て直す。
  function rescaleCurrent() {
    var host = document.getElementById(S.phase === 2 ? "doc-master" : (S.phase === 3 ? "trim-stage" : "fig-stage"));
    var svgEl = host.querySelector("svg");
    var pg = S.PAGES[S.page];
    var data = pg && S.svgCache[svgKey(pg.fileIndex, pg.pageInFile)];
    if (svgEl && data) {
      scalePage(svgEl, data.width, data.height, editorOf(S.phase));
      // 枠はどれも host 相対の px なので、大きさが変わったら置き直す
      if (S.phase === 3) {
        drawCoverOverlay(host); drawBorderOverlay(host); drawMoveOverlay();
      }
      if (S.phase === 4) { drawFigOverlay(host); }
    }
    updateZoomLabel();
  }

  // mountPage の呼び出し通番。同じページを続けて開くと時刻だけでは token が衝突しうるため、
  // 呼び出しごとに必ず変わる値で「最後の呼び出しだけが描く」を保証する。
  var mountSeq = 0;

  // host に現在ページの SVG を載せる。token で古い await を破棄。
  // SVG 取得は失敗・遅延し得るため、無言でプレースホルダのまま固まらせず
  // エラーを画面に出す (この描画が唯一ページを表示する経路のため)。
  // `onMounted` は描いた時だけ呼ぶ (クリック配線の注入点)。破棄した呼び出しから呼ぶと、
  // 現ページの SVG へ同じリスナーが二重に付き、Ctrl+クリックが往復して選択に足せなくなる。
  async function mountPage(host, editorEl, onMounted) {
    var pg = S.PAGES[S.page];
    var token = pkey() + ":" + (++mountSeq);
    host.dataset.token = token;
    var data;
    if (!S.svgCache[svgKey(pg.fileIndex, pg.pageInFile)]) {
      // 取得中に旧ページの SVG を残すと、その上でクリック選択や範囲削除ができてしまう。
      host.classList.add("empty");
      host.innerHTML = '<span class="page-loading">ページを読み込んでいます…</span>';
    }
    try {
      data = await ensureSvg(pg.fileIndex, pg.pageInFile);
    } catch (e) {
      if (host.dataset.token !== token) { return; } // ページが変わった
      host.classList.remove("empty");
      host.innerHTML = '<div class="page-loading" style="padding:24px">ページの表示に失敗しました<br>' + esc(errText(e)) + "</div>";
      return;
    }
    if (host.dataset.token !== token) { return; } // ページが変わった
    host.classList.remove("empty");
    host.innerHTML = data.svg;
    var svgEl = host.querySelector("svg");
    if (svgEl) { scalePage(svgEl, data.width, data.height, editorEl); }
    if (onMounted) { onMounted(); }
    replaceAfterFonts(host, token);
  }

  // 同梱書体は SVG の `@font-face` がサーバ (`/fonts/`) から読む。初めて使う書体は、差し込んだ直後は
  // 代わりの書体で組まれ、読み終えると文字の幅が変わる。文字の位置から置いた印や枠がずれたまま
  // 残らないよう、読み終えたら置き直す。置き直すのは文字の箱から測るもの (手順 2 の変更印と、手順 3 の
  // 選択枠) だけ。上書き矩形・枠線・図の枠はモデルの座標から描くので、書体では動かない (操作の途中に
  // 描き直してつかんでいる枠を消さないよう、触らない)。選択枠もドラッグや拡大縮小の途中は置き直さない
  // (`refitMoveOverlay`)。リスナーの配線 (`onMounted`) は呼び直さない
  // (二重に付くため)。
  function replaceAfterFonts(host, token) {
    if (!document.fonts || document.fonts.status !== "loading") { return; }
    document.fonts.ready.then(function () {
      if (host.dataset.token !== token) { return; } // ページが変わった
      if (S.phase === 2) { drawChangeMarkers(S.lastChanges || []); }
      if (S.phase === 3) { refitMoveOverlay(); }
    });
  }

  // ── 確認ペイン (手順2) ──
  async function renderConfirm() {
    var el = document.getElementById("confirm-dyn"), blank = dictIsBlank();
    setHidden("match-foot", blank); // 一致するページが無いので、送る先も無い
    if (blank && !S.scanned[S.page]) { renderBlankDict(el); }
    else if (!matchCount(S.page)) {
      el.innerHTML = noChangeNote(S.scanned[S.page]
        ? "このページはスキャン画像のため、用語の置換の対象外です"
        : "このページに辞書と一致する語はありません");
    }
    if (!matchCount(S.page)) {
      S.lastChanges = [];
      drawChangeMarkers([]);
      return;
    }
    var pg = S.PAGES[S.page];
    var token = pkey();
    var data;
    try {
      data = await rpc("planPage", pageArgs(pg));
    } catch (e) {
      if (token !== pkey()) { return; } // ページが変わった
      S.lastChanges = [];
      drawChangeMarkers([]);
      renderPaneError(el, "変更の一覧を取得できませんでした: " + errText(e));
      return;
    }
    if (token !== pkey()) { return; } // ページが変わった
    var applied = data.changes.filter(function (c) { return c.state === "applied"; }).length;
    var pending = data.changes.length - applied;
    var rows = data.changes.map(function (ch, i) {
      var isApplied = ch.state === "applied";
      var warn = "";
      if (ch.warning === "height_overflow") {
        warn = '<span class="warn" title="置換後の文字の行数が、元の高さに収まりません">枠の高さを超えています</span>';
      } else if (ch.warning) {
        warn = '<span class="warn" title="置換後の文字が元の幅より長く、縮めて表示される可能性があります">枠の幅を超えています</span>';
      }
      var badge = isApplied ? "" : '<span class="state">未置換</span>';
      // 置換済み行は「戻す」、未置換行 (戻した箇所・まだ当てていない箇所) は「置換」。
      // コピーを貼った置換済みの文字は戻す材料を持たない (`revertable` が偽) ので「戻す」を出さない。
      var act = isApplied
        ? (ch.revertable ? '<button type="button" class="row-btn act-revert" title="この箇所だけ置換前に戻す">戻す</button>' : "")
        : '<button type="button" class="row-btn act-apply" title="この箇所だけ置換する">置換</button>';
      return '<div class="change-row' + (isApplied ? "" : " pending") + '" data-el="' + ch.elId + '">' +
        '<span class="num">' + (i + 1) + '</span><span class="loc">' + esc(ch.loc) +
        '</span><span class="pair"><span class="from">' + esc(ch.source) + "</span>" +
        svg('<path d="M4 12h15M13 6l6 6-6 6"/>', 15) + '<span class="to">' + escMultiline(ch.target) + "</span></span>" +
        warn + badge + act + "</div>";
    }).join("");
    var total = data.changes.length;
    // total === 0 (このページに辞書と一致する語が無い) は冒頭の if (!matchCount(S.page)) で
    // 既に return しているため、ここでは扱わない。
    var desc = pending === 0 ? "辞書に一致した " + total + " か所をすべて置き換えました。"
      : "一致 " + total + " か所のうち " + pending + " か所が未置換です。";
    el.innerHTML =
      '<div class="count-card"><div class="num">' + applied + '</div><div><div class="t">このページで置き換えた語</div>' +
      '<div class="lines s"><span>' + desc + "</span>" + (pending ? "<span>「置換」で当てられます。</span>" : "") + "</div></div></div>" +
      '<div style="display:flex;flex-direction:column;min-height:0;flex:1;"><div class="field-label">辞書に一致した箇所（番号はページ上のマーカー）</div><div class="change-list">' +
      rows + "</div></div>";
    S.lastChanges = data.changes;
    drawChangeMarkers(S.lastChanges);
    el.querySelectorAll(".change-row[data-el]").forEach(function (row) {
      var elId = row.dataset.el;
      row.addEventListener("click", function () { flashElement("doc-master", elId); });
      row.addEventListener("mouseenter", function () { highlightElement("doc-master", elId, true); });
      row.addEventListener("mouseleave", function () { highlightElement("doc-master", elId, false); });
      var args = pageArgs(pg, { elId: elId });
      // 置換の有無が変わると SVG も一覧も変わるので、適用ボタンと同じく再生成→再描画する。
      async function after() {
        highlightElement("doc-master", elId, false);
        invalidate(pg.fileIndex, pg.pageInFile);
        await reloadState();
        render();
      }
      var revert = row.querySelector(".act-revert");
      if (revert) { revert.addEventListener("click", async function (e) {
        e.stopPropagation(); await rpc("revertDictMatch", args); await after();
      }); }
      var apply = row.querySelector(".act-apply");
      if (apply) { apply.addEventListener("click", async function (e) {
        e.stopPropagation(); await rpc("applyDictMatch", args); await after();
      }); }
    });
  }
  // ペインの取得が失敗したときの表示。旧ページの行 (とそのクリック結線) を残すと、
  // 今見ているページと無関係な要素を操作できてしまうため、必ず中身ごと置き換える。
  function renderPaneError(el, msg) {
    el.innerHTML = '<div class="empty-note" style="flex:1"><div class="et">' + esc(msg) +
      '</div><button type="button" class="btn ghost" data-retry="1">再試行</button></div>';
    var btn = el.querySelector("[data-retry]");
    btn.addEventListener("click", function () { render(); });
  }

  function noChangeNote(msg) {
    return '<div class="empty-note"><div class="ei">' + svg('<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/>', 24) +
      '</div><div class="et">' + esc(msg) + "</div></div>";
  }

  /** 辞書が空のときの「確認」タブ。辞書は起動のたびに空から始まるので、次にすることをその場に出す */
  function renderBlankDict(el) {
    el.innerHTML = '<div class="empty-note"><div class="et">辞書がまだありません</div>' +
      '<div class="es">取り込むと、一致した語が<br>ここに並びます。</div>' +
      '<button type="button" class="btn primary">辞書の取込</button>' +
      '<button type="button" class="btn outline">用語を 1 件ずつ追加</button></div>';
    var btns = el.querySelectorAll("button");
    btns[0].addEventListener("click", pickDict);
    btns[1].addEventListener("click", function () {
      activateTab("dict");
      document.getElementById("dict-src").focus();
    });
  }

  function flashElement(hostId, elId) {
    var host = document.getElementById(hostId);
    var svgEl = host.querySelector("svg"); if (!svgEl) { return; }
    var target = svgEl.querySelector('[data-el="' + elId + '"]'); if (!target) { return; }
    var box = addSelBox(host, target, 3);
    box.style.transition = "opacity .9s ease";
    setTimeout(function () { box.style.opacity = "0"; }, 350);
    setTimeout(function () { box.remove(); }, 1300);
  }

  // 一覧の行に乗せている間だけ該当要素を枠で示す (`flashElement` の持続版)。
  function highlightElement(hostId, elId, on) {
    var host = document.getElementById(hostId);
    var old = host.querySelector('.sel-box[data-hl="' + elId + '"]');
    if (old) { old.remove(); }
    if (!on) { return; }
    var svgEl = host.querySelector("svg"); if (!svgEl) { return; }
    var target = svgEl.querySelector('[data-el="' + elId + '"]'); if (!target) { return; }
    addSelBox(host, target, 3).dataset.hl = elId;
  }

  // 一覧の通し番号をページ上の該当要素の左上へ描く。SVG のユーザー座標に置くので
  // ズームに追随し、表示用 DOM にだけ入る (書き出しはサーバ側 exportSvg で別生成)。
  var SVG_NS = "http://www.w3.org/2000/svg";
  function drawChangeMarkers(changes) {
    var host = document.getElementById("doc-master");
    var svgEl = host.querySelector("svg");
    if (!svgEl) { return; }
    var old = svgEl.querySelector("[data-editor-marks]");
    if (old) { old.remove(); }
    if (!changes.length) { return; }
    var vb = svgEl.viewBox.baseVal;
    var r = Math.max(4, Math.min(vb.width, vb.height) * 0.012); // ページ寸法に対する相対サイズ
    var g = document.createElementNS(SVG_NS, "g");
    g.setAttribute("data-editor-marks", "");
    g.setAttribute("font-family", "BIZ UDPGothic, Yu Gothic UI, sans-serif");
    g.setAttribute("font-weight", "700");
    g.setAttribute("font-size", String(r * 1.3));
    g.setAttribute("pointer-events", "none");
    // 画面座標 → SVG のユーザー座標。getBBox は transform を掛ける前の箱なので、rotate の付いた
    // 文字では表示上の左上にならない。表示上の外接矩形を写し戻して左上を使う。写し戻せない
    // (getScreenCTM が null) ときと、外接矩形の幅・高さがともに 0 のときは getBBox の左上に倒す。
    var ctm = svgEl.getScreenCTM();
    var toUser = ctm ? ctm.inverse() : null;
    function markerAt(t) {
      var cr = t.getBoundingClientRect();
      if (toUser && (cr.width > 0 || cr.height > 0)) {
        return new DOMPoint(cr.left, cr.top).matrixTransform(toUser);
      }
      return t.getBBox();
    }
    changes.forEach(function (ch, i) {
      var t = svgEl.querySelector('[data-el="' + ch.elId + '"]'); if (!t) { return; }
      var bb = markerAt(t);
      var m = document.createElementNS(SVG_NS, "g");
      var c = document.createElementNS(SVG_NS, "circle");
      c.setAttribute("cx", bb.x); c.setAttribute("cy", bb.y); c.setAttribute("r", r);
      c.setAttribute("fill", ch.state === "applied" ? "oklch(0.585 0.105 240)" : "oklch(0.68 0.010 262)");
      var tx = document.createElementNS(SVG_NS, "text");
      tx.setAttribute("x", bb.x); tx.setAttribute("y", bb.y + r * 0.45);
      tx.setAttribute("text-anchor", "middle"); tx.setAttribute("fill", "#fff");
      tx.textContent = String(i + 1);
      m.appendChild(c); m.appendChild(tx); g.appendChild(m);
    });
    svgEl.appendChild(g);
  }

  // ── 編集ペイン (手順3): このページの編集 (削除・枠線・文字追加) と使い方 ──
  var HOWTO = {
    normal: [
      "文字や線をクリックすると、文字の修正・移動・拡大縮小・回転・削除ができます。",
      "「選んで編集」では、ドラッグで囲んだものをまとめて選べます。大きな枠や画像も、囲んで選びます。",
      "「範囲削除」はドラッグした範囲の文字と線を削除します。",
      "「枠線」「文字追加」はドラッグした範囲に追加します。",
      "辺のつまみは縦か横だけ、四隅のつまみは縦横を一緒に伸ばせます。",
      "2 行以上の文字は、左右の辺で行を分け直せます。",
      "表の中の文字を動かすと、マスの罫線と背景の色も一緒に動きます。縦線の無い表は、列を囲んで動かすと、囲んだ範囲の線も一緒に動きます。Alt を押しながら動かすと、文字だけが動きます。",
      "辞書で置き換えた文字は「すべてのページの同じ文字に適用」で、全ページの同じ文字をまとめて直せます。",
      "Delete で削除できます。「選んで編集」では、Ctrl+A で全部選択、Shift を押しながら引くとまっすぐ動かせます。",
    ],
    scanned: [
      "画像の文字は辞書で置き換えられません。", "「文字追加」を選び、追加する範囲をドラッグします。",
      "右の欄に文字を入力します。", "画像の上に四角と文字を重ねて表示します。", "追加した文字は、後から動かせます。",
    ],
  };
  var HOWTO_SAVE = "編集した内容は、書き出すファイルに反映されます。アプリを閉じると消えます。";

  /** 使い方の文を、表示中のページに合わせる。開閉は利用者が決めたまま変えない */
  function renderHowto() {
    var box = document.getElementById("howto"), scanned = !!S.scanned[S.page];
    box.querySelector("summary").textContent = scanned ? "スキャン画像のページの使い方" : "使い方";
    box.querySelector("ul").innerHTML = HOWTO[scanned ? "scanned" : "normal"].concat(HOWTO_SAVE)
      .map(function (s) { return "<li>" + s + "</li>"; }).join("");
  }
  var TURN_LABELS = Object.freeze({ 90: "右へ 90°", 180: "180°", 270: "左へ 90°" });

  /** 編集の一覧の 1 行。`act` は右のボタンの働き ("restore" / "revert" / "turn" は戻す、"del" は削除) で、
   *  `elId` は相手の要素の id ("turn" では使わない)。 */
  function editRow(kind, title, label, act, elId) {
    return '<div class="edit-row" data-kind="' + kind + '"><span class="k">' + title + '</span><span class="rlabel">' + label +
      '</span><button class="row-btn" data-' + act + '="' + elId + '">' + (act === "del" ? "削除" : "戻す") + "</button></div>";
  }
  function editedLabel(t) {
    if (t.original !== t.text) { return esc(t.original) + " → " + esc(t.text); }
    return t.joined ? "行をつなぎ直し「" + esc(t.text) + "」" : "「" + esc(t.text) + "」（書式）";
  }
  async function renderTrim() {
    var el = document.getElementById("trim-dyn");
    var pg = S.PAGES[S.page];
    var token = pkey();
    var args = pageArgs(pg);
    var lists;
    try {
      lists = await Promise.all([rpc("removedList", args), rpc("borderList", args), rpc("coverList", args), rpc("editedList", args)]);
    } catch (e) {
      if (token !== pkey()) { return; } // ページが変わった
      renderPaneError(el, "このページの編集の一覧を取得できませんでした: " + errText(e));
      return;
    }
    if (token !== pkey()) { return; } // ページが変わった
    var removed = lists[0].removed, borders = lists[1].borders, covers = lists[2].covers, edited = lists[3].edited;
    var turn = S.edits3[S.page].turn;
    var rows = [].concat(
      removed.map(function (r) { return editRow("removed", "削除", esc(r.label), "restore", r.elId); }),
      borders.map(function (b) { return editRow("border", "枠線", esc(b.color + " ・ " + b.width + " pt"), "del", b.elId); }),
      covers.map(function (c) { return editRow("cover", "文字追加", c.text ? "「" + esc(c.text) + "」" : "（四角のみ）", "del", c.elId); }),
      edited.map(function (t) { return editRow("edited", "文字修正", editedLabel(t), "revert", t.elId); }),
      turn ? [editRow("turn", "向き", TURN_LABELS[turn], "turn", "")] : []
    ).join("");
    el.innerHTML = '<div class="field-label">このページの編集</div>' +
      (rows ? '<div class="change-list">' + rows + "</div>" : '<div class="edit-empty">このページに編集はありません</div>');
    el.querySelectorAll("[data-restore]").forEach(function (b) {
      b.addEventListener("click", async function () {
        // 行の要素だけを戻す。全体の undo は直近 1 件しか戻せず、複数回に分けて削除した
        // 後や別ページで削除した後に押すと無関係な操作を取り消してしまう。
        await rpc("restoreElements", pageArgs(pg, { elIds: [+b.dataset.restore] }));
        await afterEdit();
      });
    });
    el.querySelectorAll("[data-revert]").forEach(function (b) {
      b.addEventListener("click", async function () {
        try {
          await rpc("revertText", pageArgs(pg, { elId: +b.dataset.revert }));
        } catch (e) { toast(errText(e), "error"); }
        await afterEdit();
      });
    });
    el.querySelectorAll("[data-turn]").forEach(function (b) {
      b.addEventListener("click", function () { afterMoves(turnBack); });
    });
    el.querySelectorAll("[data-del]").forEach(function (b) {
      b.addEventListener("click", async function () {
        clearAllSel(); // 選択中の要素を消すことがある
        await rpc("applyDelete", pageArgs(pg, { elIds: [+b.dataset.del] }));
        await afterEdit();
      });
    });
  }

  // ── 手順3 エディタ操作 ──
  /** 「削除」の対象の id。追加した文字・枠線・「選んで編集」で選んだ要素。 */
  function idsToDelete() {
    var ids = [S.coverSel, S.borderSel].concat(pendingIds());
    ids = ids.filter(function (id) { return id !== null; }).map(String);
    return Array.from(new Set(ids));
  }

  /** 何も選んでいない間は「削除」を押せなくし、右のパネルを選択に合わせる。選択が変わる経路の
   *  すべてから呼ぶ。 */
  function syncSelected() {
    document.getElementById("btn-deletesel").disabled = !idsToDelete().length;
    syncPanel();
  }

  /** 「選んで編集」の選択が変わったあとに、文字の欄・「削除」・右のパネルを合わせる */
  function syncSelection(remounted) {
    syncTextForm(remounted);
    syncSelected(); // 適用ボタンは文字の欄が出ているかで決めるので、欄のあとに呼ぶ
  }

  /** 選んだものに、画像の字に重なる元の文字 (直せない文字) があるか */
  function hasRawText() {
    var texts = editableTextIds() || [];
    return selectedIds().some(function (id) {
      var n = document.querySelector('#trim-stage svg [data-el="' + id + '"]');
      return !!n && n.tagName.toLowerCase() === "text" && texts.indexOf(id) < 0;
    });
  }

  /** 右のパネルのうち、選んだもので決まる所。道具で決まる所は `syncTools`、文字の欄の中身と表示は
   *  `syncTextForm` が受け持つ。
   *
   *  何も選んでいない間は「このページの編集」と使い方、選んでいる間は選んだものの設定だけを出す。
   *  動かせないページ (スキャン・OCR 文字層) で選んだものは、文字の欄と削除だけにする。 */
  function syncPanel() {
    var count = selectedIds().length, picked = count > 0;
    var placed = S.coverSel !== null || S.borderSel !== null;
    var fixed = !!S.moveBlocked[S.page];
    var isText = !document.getElementById("textedit-opts").hidden;
    setText("sel-head", isText ? "選んだ文字" : "選んだもの（" + count + " 個）");
    setHidden("sel-head", !picked);
    setHidden("sel-acts", !picked && !placed);
    ["btn-cut", "btn-copy", "btn-turn", "scale-opts"].forEach(function (id) { setHidden(id, !picked || fixed); });
    setHidden("blocked-hint", !fixed || !hasRawText());
    setHidden("te-foot", !isText);
    setHidden("trim-dyn", picked);
    setHidden("howto", picked);
  }

  /** 選択をすべて解き、入力欄も「次に置く値」へ戻す。 */
  function clearAllSel() {
    clearCoverSel();
    clearBorderSel();
    clearMoveSel();
  }

  // 要素のクリック選択の結線。SVG は mountPage で毎回差し替わるため漏れない。
  // 選べるのは道具なしと「選んで編集」だけ。範囲を引く道具の間に選ぶと、続けて枠線を引くつもりの
  // クリックが別の操作になる。ドラッグのリスナーは wireStatic で一度だけ張る (多重登録防止)。
  function wireTrimStage() {
    var svgEl = document.getElementById("trim-stage").querySelector("svg"); if (!svgEl) { return; }
    svgEl.addEventListener("click", function (e) {
      // ドラッグで矩形を引いた直後にも click は飛ぶ。そのまま拾うと、引き終わった位置の
      // 要素が意図せず選択される。
      if (S.dragMoved) { S.dragMoved = false; return; }
      if (!S.tool || S.tool === "move") { clickSelect(e); }
    });
  }

  // crop/border/cover/move ツール: ドラッグした矩形で範囲削除 (crop)・枠線追加 (border)・
  // 文字追加 (cover)・移動する要素の選択 (move)。
  // リスナーは起動時に一度だけ設置し、イベント時に S.phase/S.tool を判定する。
  var CLICK_SLOP_PX = 4; // 押した点から離した点までがこれ以内なら、ドラッグでなくクリック
  // 範囲を引く道具 -> 引いている間の四角のクラス
  var RUBBER_CLASS = { crop: "crop-rubber", border: "border-rubber", cover: "cover-rubber", move: "move-rubber" };

  function installCropDrag() {
    var host = document.getElementById("trim-stage");
    host.addEventListener("mousedown", function (e) { startCropDrag(host, e); });
    window.addEventListener("mousemove", function (e) {
      if (!S.cropDrag) { return; }
      S.dragMoved = true;
      var hb = host.getBoundingClientRect(), from = S.cropDrag.origin, style = S.cropDrag.rubber.style;
      if (!S.cropDrag.rubber.isConnected) { host.appendChild(S.cropDrag.rubber); } // 引く間に描き直された
      style.left = (Math.min(from.x, e.clientX) - hb.left) + "px";
      style.top = (Math.min(from.y, e.clientY) - hb.top) + "px";
      style.width = Math.abs(e.clientX - from.x) + "px";
      style.height = Math.abs(e.clientY - from.y) + "px";
    });
    window.addEventListener("mouseup", async function (e) {
      if (!S.cropDrag) { return; }
      var d = S.cropDrag; S.cropDrag = null; d.rubber.remove();
      var svgEl = host.querySelector("svg"); if (!svgEl) { return; }
      // 手ブレ程度の動きはクリックとみなし、続く `click` を生かす
      if (d.mode === "move" && Math.hypot(e.clientX - d.origin.x, e.clientY - d.origin.y) <= CLICK_SLOP_PX) {
        S.dragMoved = false;
        return;
      }
      // どのツールにも、ページの中に収めた矩形を渡す
      var a = clientToPage(svgEl, d.origin.x, d.origin.y);
      var b = clientToPage(svgEl, e.clientX, e.clientY);
      var rect = rectFromDrag(a, b, pageSizeOf(svgEl));
      if (!rect) { return; }
      if (d.mode === "move") { await selectInRegion(rect, d.additive); return; } // 選ぶだけで、編集ではない
      await applyRegion(d.mode, rect);
    });
  }

  function startCropDrag(host, e) {
    if (S.phase !== 3 || !RUBBER_CLASS[S.tool]) { return; }
    if (e.target.closest(".cover-box, .border-box, .move-box")) { return; } // オーバーレイ上の移動・伸縮・選択は rect-overlay.js / move.js が扱う
    if (!host.querySelector("svg")) { return; }
    // 選んでいる枠線・文字の書き換えを、選択を解く前に確定する (解くと欄が元の値へ戻り、書き換えが消える)
    if (S.tool === "cover" || S.tool === "border") { blurTextEntry(); }
    if (S.tool === "cover") { clearCoverSel(); } // 空白のクリックは選択を解く (新規追加のラバーバンドへ進む)
    if (S.tool === "border") { clearBorderSel(); } // 枠線も同様
    var additive = S.tool === "move" && (e.ctrlKey || e.shiftKey); // 選択に足す・外す
    if (S.tool === "move") {
      resetPercent(); // 確定していない % を、選び直す前の要素に当てない
      // 選択枠の外を押したら選択を解く。適用していない入力があるときは残す
      if (!additive && !hasPendingText()) { clearMoveSel(); }
    }
    blurTextEntry(); // ほかの道具。「選んで編集」の適用していない入力は残す
    var rubber = document.createElement("div");
    rubber.className = RUBBER_CLASS[S.tool];
    host.appendChild(rubber);
    S.cropDrag = { origin: { x: e.clientX, y: e.clientY }, rubber: rubber, mode: S.tool, additive: additive };
    e.preventDefault();
  }

  /** 囲んだ範囲 `rect` に、枠線・文字を置く (`mode` は "border" | "cover")。ほかのツールは範囲の中を消す */
  async function applyRegion(mode, rect) {
    var pg = S.PAGES[S.page], all = S.cropAll, notice = "";
    try {
      if (mode === "border") {
        await rpc("addBorder", pageArgs(pg, { rect: rect, color: S.borderColor, width: S.borderWidth }));
      } else if (mode === "cover") {
        await rpc("addCover", pageArgs(pg, { rect: rect, text: S.coverText, coverBox: S.coverBox || !S.coverText }));
      } else {
        var del = await rpc("deleteRegion", pageArgs(pg, { rect: rect, textOnly: !all }));
        notice = deleteNotice(del, all);
      }
    } catch (err) {
      toast(errText(err, "操作に失敗しました"), "error");
      return;
    }
    await afterEdit();
    if (notice) { toast(notice); }
  }

  /** 範囲削除の結果 `del` を伝える文。消えたことが画面で分かるときは空。`all` は線や図形も消すか */
  function deleteNotice(del, all) {
    if (del.kept) { return "範囲からはみ出す図形のうち、切れないものは残しました"; }
    if (del.deleted) { return ""; }
    return all ? "範囲の中に、消せるものがありません"
      : "文字がありません（線や図形も消すときはチェックを入れてください）";
  }

  /** 手順 3 の編集・Undo・Redo のあとの後始末。編集が成立しうる経路 (ツールのドラッグ・
   *  一覧の行ボタン・オーバーレイの移動と伸縮・Undo/Redo) はすべてここを通す。
   *
   *  どの経路でも `state` を丸ごと取り直す。ページごとの件数 (`S.matches2` / `S.edits3`) は
   *  サーバの `state` にしか無いので、取り直さないと削除・枠線・文字追加を置いてもレールの
   *  件数タグ・フッターの件数・手順 4 のまとめが 0 のまま残る。Undo/Redo は現在ページ以外の
   *  編集も巻き戻す (別ページで削除してからページを移った後など) ので、そもそも全ページ分を
   *  見直す必要がある。
   *  ページ SVG のキャッシュと要素の選択は `applyState` が捨てるため、ここでは触らない。 */
  async function afterEdit() {
    blurTextEntry(); // 編集が成功した時点で入力欄のフォーカスを外し、続く Ctrl+Z をアプリの Undo へ通す
    // 取り直しに失敗しても理由を出してから必ず描き直す。黙って抜けると、編集は通っているのに
    // 画面が更新されず、利用者には何も起きていないように見える。
    try {
      await reloadState();
    } catch (e) {
      toast("状態を取り直せませんでした: " + errText(e), "error");
    } finally {
      render();
    }
  }

  // ── ページ送り (手順 2 の右パネル下部) ──
  /** 「前のページ」は通し −1、「次の一致ページ」は辞書に一致した次のページ (`nextMatched`)。
   *  静的なボタンなので `onclick` 代入で配線し、再描画で多重登録にならないようにする。 */
  function wirePageFoot() {
    var prev = document.getElementById("prev-page-2"), next = document.getElementById("next-match-2");
    prev.disabled = S.page === 0;
    next.disabled = nextMatched(S.page) < 0;
    prev.onclick = function () { S.page--; render(); };
    // 裏の解析が進むと一致するページが増えるので、行き先は押したときに求める
    next.onclick = function () { S.page = nextMatched(S.page); render(); };
  }
  function pageLabel() { var pg = S.PAGES[S.page]; return "<b>" + esc(S.FILES[pg.fileIndex].name) + "</b> ・ " + (pg.pageInFile + 1) + " ページ"; }

  // ── 描画 ──
  // RPC で通しページ g の候補を取得し `S.figCand`/`S.figSel` へ記録する下位ヘルパ。
  // 「未取得か」の判定と二重要求ガードは呼び出し側 (`ensureFigCand`/`prefetchFigCand`) が持つ
  // (ここでは無条件に取得しに行く)。取得中は `null` を立てる (`seedFigSel` の初回判定にも使う印)。
  async function fetchFigCand(g) {
    var pg = S.PAGES[g]; if (!pg) { return; }
    var k = figKey(pg);
    S.figCand[k] = null;
    try {
      var res = await rpc("figureCandidates", pageArgs(pg));
      seedFigSel(g, res.rects || []);
    } catch (e) {
      delete S.figCand[k];
      throw e;
    }
  }

  // 候補を未取得のページだけ取りに行き、届いたら 1 回だけ再描画する (取得済みなら何もしないので再帰しない)。
  async function ensureFigCand(g) {
    var pg = S.PAGES[g]; if (!pg) { return; }
    if (S.figCand[figKey(pg)] !== undefined) { return; }
    try {
      await fetchFigCand(g);
    } catch (e) {
      toast("図の検出に失敗しました: " + errText(e), "error");
      return;
    }
    if (S.phase === 4 && S.gray) { render(); }
  }

  // 手順 4 (グレーモード) に入った直後、全ページの候補をまとめて取りに行き、最初に検出できた
  // ページへ自動で移動する。ページを開くまで取得しないと、利用者が図を手探りで
  // 探すことになる。
  var figPrefetching = false;
  async function prefetchFigCand() {
    if (figPrefetching) { return; }
    figPrefetching = true;
    var startPage = S.page;
    var toastedFailure = false; // 複数ページが失敗しても通知は 1 回に抑える (連打しない)
    try {
      for (var g = 0; g < S.TOTAL; g++) {
        if (!S.gray || S.phase !== 4) { break; } // 途中でグレーモードを抜けたら追跡をやめる
        var pg = S.PAGES[g]; if (!pg) { continue; }
        if (Array.isArray(S.figCand[figKey(pg)])) { continue; } // 取得済みはスキップ
        setHint("図を探しています " + (g + 1) + "/" + S.TOTAL);
        try {
          await fetchFigCand(g);
        } catch (e) {
          if (!toastedFailure) {
            toastedFailure = true;
            toast("図の検出に失敗しました: " + errText(e), "error");
          }
        }
      }
    } finally {
      figPrefetching = false;
    }
    if (!S.gray || S.phase !== 4) { return; }
    if (S.page === startPage) {
      // 利用者がまだページを動かしていなければ、最初に検出できたページへ連れて行く。
      var found = -1;
      for (var i = 0; i < S.TOTAL; i++) { if (figSelPeek(i).length) { found = i; break; } }
      if (found >= 0) { S.page = found; }
      render();
      if (found < 0) { setHint("図が見つかりませんでした。ページを選び、範囲をドラッグで指定してください"); }
    } else {
      render(); // 利用者が既に動かしていたら位置は変えず、レールの件数表示だけ最新化する
    }
  }

  // 手順 3 の右パネルの入力欄と、それを出す道具
  var TOOL_OPTS = [
    { id: "border-opts", tool: "border" },
    { id: "crop-opts", tool: "crop" },
    { id: "cover-opts", tool: "cover" },
  ];
  var TOOLS = ["crop", "border", "cover", "move"];

  function setText(id, text) { document.getElementById(id).textContent = text; }
  function setHidden(id, hidden) { document.getElementById(id).hidden = hidden; }
  function editorOf(phase) { return app.querySelector('[data-screen="' + phase + '"] .editor'); }

  /** 画面全体を今の状態 (`S`) に合わせて描き直す。状態を変えたら必ずこれを呼ぶ。 */
  function render() {
    var skip2 = !S.gray && skipsPhase2(); // 全ページがスキャン画像なら手順 2 を省く
    renderStepbar(skip2);
    renderMode(skip2);
    renderFooter(skip2);
    if (S.phase === 4) { renderExportSummary(); }
    if (!S.TOTAL) { return; }
    if (S.phase === 2) { renderPhase2(); }
    if (S.phase === 3) { renderPhase3(); }
    if (S.phase === 4 && S.gray) { renderFigures(); }
  }

  /** 上の手順の帯と、表示する手順の切り替え */
  function renderStepbar(skip2) {
    app.querySelectorAll(".screen").forEach(function (s) { s.classList.toggle("on", +s.dataset.screen === S.phase); });
    var stepbar = document.getElementById("stepbar");
    stepbar.classList.toggle("gray-mode", S.gray);
    stepbar.classList.toggle("skip2", skip2);
    setHidden("gray-skipnote", !S.gray);
    setHidden("scan-skipnote", !skip2);
    stepbar.querySelectorAll(".step").forEach(function (st) {
      var n = +st.dataset.step, done = n < S.phase;
      st.classList.toggle("done", done);
      st.classList.toggle("active", n === S.phase);
      st.classList.toggle("future", n > S.phase);
      st.classList.toggle("clickable", n <= S.phase);
      st.querySelector(".n").innerHTML = done ? ckMark : n;
    });
  }

  /** 手順 1 のモードの欄と、モード・書き出す形式で変わる手順 4 の表示 */
  function renderMode(skip2) {
    document.getElementById("mode-normal-box").classList.toggle("on", !S.gray);
    document.getElementById("mode-gray-box").classList.toggle("on", S.gray);
    document.getElementById("flow-step2").classList.toggle("skip", skip2);
    renderScanBanner();

    app.querySelector('[data-screen="4"]').classList.toggle("gray", S.gray);
    ["pagenav-4", "fig-editor", "exp-modes-gray", "fig-selist-box"].forEach(function (id) { setHidden(id, !S.gray); });
    // グレーモードに「ページを指定」は無く、形式は SVG だけ
    ["exp-range-note", "exp-format-box", "exp-gray"].forEach(function (id) { setHidden(id, S.gray); });

    document.getElementById("exp-gray-check").checked = S.grayOut;
    var fmt = exportFormat() === "pdf" ? "PDF" : "SVG";
    setText("step4-label", S.gray ? "図をモノクロで書き出す" : fmt + "に書き出す");
    setText("export-title", S.gray ? "図をモノクロで書き出す" : fmt + " に書き出す");
    setText("export-lead", "内容を確かめて、右下の「" + fmt + "に書き出す」を押します。");
    setText("btn-export-label", fmt + "に書き出す");
    setText("exp-unit", fmt === "PDF" ? "ページ" : "個のSVG");
    setText("exp-name-hint", exportNameHint());
    app.querySelectorAll("#exp-format [data-format]").forEach(function (b) {
      b.setAttribute("aria-pressed", b.dataset.format === S.expFormat ? "true" : "false");
    });
  }

  /** フッターのボタンと案内 */
  function renderFooter(skip2) {
    var btnNext = document.getElementById("btn-next");
    document.getElementById("btn-back").style.visibility = S.phase === 1 ? "hidden" : "visible";
    document.getElementById("btn-export").style.display = S.phase === 4 ? "" : "none";
    btnNext.style.display = S.phase < 4 ? "" : "none";
    btnNext.childNodes[0].nodeValue = S.phase === 3 ? "書き出しへ" : "次へ";
    btnNext.disabled = S.phase === 1 && !S.TOTAL;
    btnNext.style.opacity = btnNext.disabled ? ".5" : "";

    if (S.phase === 1) { setHint(loadHint(skip2)); }
    if (S.phase === 2 || S.phase === 3) { setHint(countHint()); }
    if (S.phase === 4 && S.gray) { setHint("図を確認して書き出します。採用 <b>" + figCount() + "</b> 図"); }
  }

  function loadHint(skip2) {
    if (!S.TOTAL) { return "変換するPDFを選びます"; }
    if (S.gray) { return "「次へ」で図の選択に進みます（手順 2・3 は省略）"; }
    if (skip2) { return "「次へ」でページの編集に進みます（スキャン画像のみのため用語の置換は省略）"; }
    var scanned = scannedTotal();
    return "「次へ」で用語の置換に進みます" + (scanned ? "（スキャン画像の " + scanned + " ページは対象外）" : "");
  }

  function renderExportSummary() {
    refreshExport(); // 範囲の欄と、フッターの案内 (何個書き出すか)
    document.getElementById("export-summary").innerHTML = S.gray
      ? S.FILES.length + "ファイル・全" + S.TOTAL + "ページ<br/>採用 " + figCount() + " 図・モノクロ"
      : exportSummaryRows();
  }

  function renderPhase2() {
    buildRail("pagenav");
    wirePageFoot();
    buildPageJump("pgnav-2");
    mountPage(document.getElementById("doc-master"), editorOf(2), function () {
      wireConfirmPick();
      drawChangeMarkers(S.lastChanges || []);
    });
    renderConfirm();
    updateZoomLabel();
  }

  /** 選んでいる道具 (`S.tool`) に、上の帯の押下表示と右のパネルの入力欄を合わせる。ページは描き直さない */
  function syncTools() {
    TOOLS.forEach(function (t) { editorOf(3).classList.toggle("tool-" + t, S.tool === t); });
    // 押下表示は毎回付け直す (手順を移ると `resetPhaseUi` が道具を戻すため)
    app.querySelectorAll(".float-tools [data-tool]").forEach(function (b) {
      b.setAttribute("aria-pressed", b.dataset.tool === S.tool ? "true" : "false");
    });
    TOOL_OPTS.forEach(function (o) { setHidden(o.id, S.tool !== o.tool); });
    syncSelection(); // ページを移ると選択が外れるので、次のページを待たずに合わせる
  }

  /** 「選んで編集」に替える。道具なしで要素をクリックしたときと、貼り付けるとき */
  function useMoveTool() {
    clearAllSel();
    S.tool = "move";
    syncTools();
  }

  function renderPhase3() {
    buildRail("pagenav-3");
    buildPageJump("pgnav-3");
    syncTools();
    var host = document.getElementById("trim-stage");
    mountPage(host, editorOf(3), function () {
      wireTrimStage();
      paintCutMarks(host.querySelector("svg"));
      drawCoverOverlay(host);
      drawBorderOverlay(host);
      drawMoveOverlay();
      syncSelection(true);
    });
    renderTrim();
    renderHowto();
    updateZoomLabel();
  }

  function renderFigures() {
    buildFigRail("pagenav-4");
    document.getElementById("pgnav-4").innerHTML = pageLabel();
    ensureFigCand(S.page);
    // 検出が済んで候補も採用も無いページでは、手で範囲を引くよう案内する
    var found = S.figCand[figKey(S.PAGES[S.page])];
    var none = Array.isArray(found) && !found.length && !figSelPeek(S.page).length;
    document.getElementById("fig-hint").innerHTML = none
      ? "このページに図は見つかりませんでした。範囲を<b>ドラッグ</b>で指定してください"
      : "<b>クリック</b>で採用 / 解除 ・ 何もない場所を<b>ドラッグ</b>で範囲を追加";
    var host = document.getElementById("fig-stage");
    mountPage(host, editorOf(4), function () { drawFigOverlay(host); });
    updateZoomLabel();
  }

  // ── ナビゲーション ──
  async function tryNext() {
    if (S.phase === 1) {
      if (!S.TOTAL) { return; }
      // 解析済みが全部スキャンで未解析が残るときは、手順 2 を省くか決まるまで待つ。
      var decided = await waitParsed(function () { return phaseAfterLoad() !== "wait"; });
      if (!decided || S.phase !== 1) { return; }
      S.phase = phaseAfterLoad(); S.page = 0; resetPhaseUi();
      if (S.phase === 2) { S.page = firstEditablePage2(); }
      render();
      if (S.gray) { prefetchFigCand(); }
      return;
    }
    if (S.phase === 3) { dropClipboard(); }
    if (S.phase === 2 || S.phase === 3) { advancePhase(); render(); }
  }
  // 戻るときは表示中のページ (`S.page`) を保つ。手順 4 で気付いた直しへそのページのまま戻れるようにするため
  // (ページ番号は全手順で共通の通し index なので、そのまま引き継げる)。
  function back() {
    if (S.phase === 3) { dropClipboard(); }
    resetPhaseUi();
    if (S.phase === 2) { S.phase = 1; }
    else if (S.phase === 3) { S.phase = phaseBeforeTrim(); }
    else if (S.phase === 4) { S.phase = phaseBeforeExport(); }
    if (S.phase === 2) { landOnPhase2(); }
    render();
  }

  function wireStatic() {
    // ドラッグ直後に飛ぶ click を 1 回だけ握り潰すためのフラグ (`S.dragMoved`) は、次の mousedown が
    // 来た時点で必ず用済みになる (DOM のイベント順序は mousedown → mouseup → click なので、この
    // capture リスナは次の click より前に走る)。個別の経路 (ツール切替・手順移動・オーバーレイ上の
    // mousedown 等) でリセットを足す形だと、経路を 1 つ見落とすたびにクリック 1 回が空振りする
    // 不具合が再発する。ここ 1 箇所で不変条件として持つ。
    window.addEventListener("mousedown", function () { S.dragMoved = false; }, true);
    installCropDrag();
    installCoverDrag(document.getElementById("trim-stage"));
    installBorderDrag(document.getElementById("trim-stage"));
    watchBars();
    installMoveDrag();
    installScaleDrag();
    wireScaleOpts();
    installFigDrag(document.getElementById("fig-stage"));
    wireLoadUi();
    wireZoom();
    wireNav();
    wireEditTools();
    initDict({
      app: app, render: render, reloadState: reloadState, invalidate: invalidate, waitParsed: waitParsed,
      flashElement: flashElement,
    });
    initExport({ app: app, render: render, renderFileCards: renderFileCards, waitParsed: waitParsed });
    wireShortcuts();
  }

  /** 手順1: ファイル選択・ドロップゾーン (D&D と誤ドロップ時のバックストップ含む) */
  function wireLoadUi() {
    document.getElementById("btn-pick").addEventListener("click", doLoad);
    var dz = document.getElementById("dropzone");
    dz.addEventListener("click", function (e) {
      if (e.target.closest("#btn-pick")) { return;  }doLoad();
    });
    // `tabindex=0` の div のため Enter/Space のキーボード起動を自前で足す (index.html 参照)。
    dz.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); doLoad(); }
    });
    // ドラッグ&ドロップで PDF 追加
    ["dragenter", "dragover"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.add("dragover"); });
    });
    ["dragleave", "drop"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.remove("dragover"); });
    });
    dz.addEventListener("drop", function (e) {
      var fl = (e.dataTransfer && e.dataTransfer.files) ? [].slice.call(e.dataTransfer.files) : [];
      var pdfs = fl.filter(function (f) { return f.type === "application/pdf" || /\.pdf$/i.test(f.name); });
      if (pdfs.length) { addFiles(pdfs); }
    });
    // ゾーン外に落としてもブラウザが PDF を開いて遷移しないようにする (バックストップ)
    ["dragover", "drop"].forEach(function (ev) {
      document.addEventListener(ev, function (e) { e.preventDefault(); });
    });
    function setGray(on) {
      dropClipboard(); // 切り取り待ちはカラーの手順 3 のもの。グレーは手順 3 を通らない
      S.gray = on;
      S.expMode = "all";  // グレーモードに spec は無い (手順 2・3 を通らない)
      S.svgCache = {};    // カラー/グレーで SVG が違う (キーも違うが、古い方を持ち続けない)
      render();
    }
    document.getElementById("mode-gray").addEventListener("change", function () { if (this.checked) { setGray(true);  }});
    document.getElementById("mode-normal").addEventListener("change", function () { if (this.checked) { setGray(false);  }});
  }

  /** 手順2/3: キャンバス内ズーム (＋/−/リセット・Ctrl+ホイール) */
  function wireZoom() {
    app.querySelectorAll(".zoom-ctrl [data-zoomact]").forEach(function (b) {
      b.addEventListener("click", function () {
        var act = b.dataset.zoomact;
        if (act === "reset") { setZoom(1); }
        else { setZoom(curZoom() * (act === "in" ? 1.25 : 0.8)); }
      });
    });
    app.querySelectorAll('[data-screen="2"] .editor, [data-screen="3"] .editor, [data-screen="4"] .editor').forEach(function (ed) {
      ed.addEventListener("wheel", function (e) {
        if (!e.ctrlKey) { return; }
        e.preventDefault();
        setZoom(curZoom() * (e.deltaY < 0 ? 1.1 : 1 / 1.1));
      }, { passive: false });
    });
  }

  /** フッター/ステップバー/Undo・Redo のナビゲーション */
  function wireNav() {
    document.getElementById("btn-back").addEventListener("click", back);
    document.getElementById("btn-next").addEventListener("click", tryNext);
    document.getElementById("btn-undo").addEventListener("click", function () { undoRedo("undo"); });
    document.getElementById("btn-redo").addEventListener("click", function () { undoRedo("redo"); });
    app.querySelectorAll("#stepbar .step").forEach(function (st) {
      st.addEventListener("click", function () {
        var n = +st.dataset.step; if (n > S.phase || !S.TOTAL || !stepAllowed(n)) { return; }
        // `back` と同じく表示中のページを保つ。今いる手順を押しただけなら編集中の選択・ツールは残す
        if (n !== S.phase) { resetPhaseUi(); }
        if (n !== S.phase && S.phase === 3) { dropClipboard(); }
        S.phase = n;
        if (n === 2) { landOnPhase2(); }
        render();
      });
    });
  }

  // Undo / Redo のトーストの文言 (「ページ n の操作を」に続ける)
  var UNDO_DONE_MSG = Object.freeze({ undo: "取り消しました", redo: "やり直しました" });

  /** Undo / Redo (`kind`: "undo" | "redo")。戻した操作が表示中のページ以外にも及んだとき
   *  (別のページへの貼り付けなど) は、ページは移らずにどのページの操作かをトーストで知らせる。
   *  番号は「ページへ移動」の欄と同じファイル内の番号。移動の選択は解く (要素が元の位置へ
   *  戻っても選択枠は動いた先に残ってしまうため)、描き直したあとに同じ要素を選び直す。 */
  async function undoRedo(kind) {
    if (!S.TOTAL) { return; }
    await afterMoves(function () {}); // ためた矢印キーの移動は、選択を解く前に済ませる
    var cur = S.PAGES[S.page], key = pkey(), ids = pendingIds();
    var areas = kind === "undo" ? undoneAreas() : []; // やり直すと、文字は囲んだ範囲から離れる
    clearMoveSel();
    if (ids.length) { reserve(ids, areas); } // 描き直しを待つ間の Esc・Delete・続けての Ctrl+Z にも、同じ選択を使う
    var mark = selectionMark();
    var res = await rpc(kind);
    await afterEdit();
    if (key === pkey()) { reselect(ids, mark, { areas: areas }); }
    var others = (res.pages || []).filter(function (p) {
      return !cur || p.fileIndex !== cur.fileIndex || p.pageInFile !== cur.pageInFile;
    });
    if (!others.length) { return; }
    var more = others.length > 1 ? "ほか " + (others.length - 1) + " ページ" : "";
    toast("ページ " + (others[0].pageInFile + 1) + " " + more + "の操作を" + UNDO_DONE_MSG[kind]);
  }

  /** 表示中のページを中身ごと、時計回りに `turn` 度回す。横倒しの行は起こすと辞書に当たることが
   *  あるので、置き換えていない言葉があれば知らせる (自動では置き換えない) */
  async function turnPage(turn) {
    var g = S.page, ids = pendingIds(), mark = selectionMark();
    await rpc("rotatePage", pageArgs(S.PAGES[g], { turn: turn }));
    await afterEdit();
    if (g !== S.page) { return; }
    // 選択は解かずに引き直す。解くと、右の欄に打ちかけた文字が消える
    reselect(ids, mark);
    var pending = S.matches2[g].pending;
    if (pending) { toast("まだ置き換えていない言葉が " + pending + " か所あります。手順 2 で確かめてください"); }
  }

  /** 表示中のページを元の向きへ戻す。角度は順番が来たときに求める (続けて 2 回押すと、2 回目には
   *  もう戻っている) */
  async function turnBack() {
    var turn = S.edits3[S.page].turn;
    if (turn) { await turnPage(360 - turn); }
  }

  /** 手順2 パネルタブ・手順3 ツール切替・選択削除 */
  function wireEditTools() {
    app.querySelectorAll("[data-tab]").forEach(function (el) {
      el.addEventListener("click", function () { activateTab(el.dataset.tab); });
    });
    // 手順3 ツール
    app.querySelectorAll(".float-tools [data-tool]").forEach(function (b) {
      b.addEventListener("click", function () {
        // 押下中のタブをもう一度押したら無選択へ戻す (ドラッグ操作を止めてクリック選択だけにする)
        S.tool = S.tool === b.dataset.tool ? null : b.dataset.tool;
        clearAllSel(); // 残すと、画面で選んだつもりの無い要素まで「削除」が消す
        render();
      });
    });
    // 枠線ツールの色・太さ。枠線を選んでいる間、入力欄は選択中の枠線の編集に使う。
    // `input` は未選択のときだけ「次に置く枠線」の値を直接更新する (選択中は触れない —
    // 触れると、選択を解いたあとに置く枠線へ編集中の値が紛れ込む)。確定 (`change`/Enter) は
    // `rect-overlay.js` の `commitBorderStyle` へ渡し、選択の有無での書き分けもそちら 1 箇所に持たせる。
    var cropAll = document.getElementById("crop-all");
    cropAll.checked = S.cropAll;
    cropAll.addEventListener("change", function () { S.cropAll = this.checked; });
    var colorInput = document.getElementById("border-color");
    colorInput.addEventListener("input", function () { if (S.borderSel === null) { S.borderColor = this.value;  }});
    colorInput.addEventListener("change", function () { commitBorderStyle({ color: this.value }); });
    var widthInput = document.getElementById("border-width");
    widthInput.addEventListener("input", function () {
      var v = parseFloat(this.value);
      var lo = parseFloat(this.min), hi = parseFloat(this.max);
      if (!isNaN(v) && v >= lo && v <= hi && S.borderSel === null) { S.borderWidth = v; }
    });
    widthInput.addEventListener("change", function () {
      // 範囲の正典は HTML の min / max (index.html の #border-width)。ここで数字を書かず属性から
      // 読むのは、範囲を HTML・JS・サーバの 3 箇所に書くとどれかがずれるため (サーバ側の
      // _BORDER_WIDTH_MIN/MAX とずれたら test_rpc_edit.py が落ちる)。number 入力の min / max は
      // ブラウザが強制しないので、JS で検査しないと範囲外の値がサーバへ届き、拒否された値が
      // 入力欄に残る。
      var v = parseFloat(this.value);
      var lo = parseFloat(this.min), hi = parseFloat(this.max);
      if (!isNaN(v) && v >= lo && v <= hi) { commitBorderStyle({ width: v }); return; }
      // 弾いた値を表示に残すと、`change` は値が変わらない限り再発火しないので「表示だけ嘘」の状態で
      // 次の操作へ進める。直前の妥当な値へ戻す
      this.value = String(shownBorderWidth());
    });
    widthInput.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); this.blur(); } });
    // 文字追加ツールの文字。追加した文字を選んでいる間、入力欄は選択中の要素の語の編集に使う。
    // `input` は未選択のときだけ次に置く語 (`S.coverText`) を直接更新する (選択中は
    // `S.coverText` に触れない — 触れると、選択を解いたあとに置く文字へ編集中の語が
    // 紛れ込む)。確定 (`change`/Enter) は `rect-overlay.js` の `commitCoverText` へ渡し、
    // 選択の有無での書き分けもそちら 1 箇所に持たせる。
    var coverInput = document.getElementById("cover-text");
    coverInput.addEventListener("input", function () { if (S.coverSel === null) { S.coverText = this.value; } syncCoverBox(); });
    coverInput.addEventListener("change", function () { commitCoverText(this.value); });
    // Enter は改行 (複数行の置換語)。確定は Ctrl+Enter (blur → change)。
    coverInput.addEventListener("keydown", function (e) { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); this.blur(); } });
    document.getElementById("cover-box").addEventListener("change", function () { commitCoverBox(this.checked); });
    document.getElementById("turn-left").addEventListener("click", function () { afterMoves(function () { return turnPage(270); }); });
    document.getElementById("turn-right").addEventListener("click", function () { afterMoves(function () { return turnPage(90); }); });
    document.getElementById("btn-turn").addEventListener("click", turnSel);
    document.getElementById("btn-cut").addEventListener("click", cutSel);
    document.getElementById("btn-copy").addEventListener("click", copySel);
    document.getElementById("btn-paste").addEventListener("click", pasteHere);
    document.getElementById("btn-deletesel").addEventListener("click", deleteSelected);
  }

  /** 選んでいるものを消す (「削除」ボタンと Delete キー) */
  async function deleteSelected() {
    var pg = S.PAGES[S.page]; if (!pg) { return; }
    var ids = idsToDelete();
    if (!ids.length) { return; }
    clearAllSel(); // 消した要素が選択に残らないよう、応答を待たずに解く
    await rpc("applyDelete", pageArgs(pg, { elIds: ids }));
    await afterEdit();
  }

  // キー操作を譲る欄 (文字を打つ欄と選択肢) か。チェックボックスと色の欄は含めない (切り替えた直後でも、
  // 選んだ要素に効くように)。
  function isTyping(target) {
    return !!target && !!target.closest &&
      target.closest("textarea, select, input[type=text], input[type=number], input:not([type])") !== null;
  }

  /** 入力欄にフォーカスが残っていれば外す。キャンバスの操作 (ラバーバンドの開始・編集の成功) の
   *  あとに呼ぶ。入力欄にフォーカスがある間の Ctrl+Z は「ブラウザ標準の取り消しへ譲る」
   *  (`isTyping` のガード) ため、外さないと「語を打つ → 範囲を引く → Ctrl+Z」で追加した文字が戻らず、
   *  代わりに入力欄の語が消える。キャンバスの mousedown はテキスト選択を防ぐため
   *  `preventDefault()` しており、それだけではフォーカスが移らない。
   *  blur で `change` が発火し確定処理 (`commitCoverText` / `commitBorderStyle`) が走るが、
   *  ラバーバンド開始時は直前に選択を解いているので「次に置く値」を書くだけで RPC は飛ばず、
   *  編集成功後は RPC 済みで入力欄は同期済みなので差分が無い。箱を掴んだ瞬間には呼ばない
   *  (選択中の要素があると確定 RPC → 再マウント → ドラッグ中の箱が消えるため)。 */
  function blurTextEntry() {
    var el = document.activeElement;
    if (isTyping(el)) { el.blur(); }
  }

  /** キーボードのショートカット。扱ったときだけ、ブラウザの標準の動きを止める */
  function wireShortcuts() {
    // Edge の動作に使われて困るキーは、どこにいても止める。再読み込みは選んだものや
    // 打ちかけの文字が消える。保存とファイルを開く画面 (Ctrl+S・Ctrl+O) は、VDI で画面ごと落ちる
    window.addEventListener("keydown", function (e) {
      if (e.key === "F5" || (e.ctrlKey && /^[rso]$/i.test(e.key))) { e.preventDefault(); }
    }, true);
    var pressing = false; // マウスのボタンを押している間か
    window.addEventListener("mousedown", function () { pressing = true; }, true);
    ["mouseup", "blur"].forEach(function (ev) { window.addEventListener(ev, function () { pressing = false; }, true); });
    window.addEventListener("keydown", function (e) {
      if (isTyping(e.target) || !S.PAGES[S.page]) { return; }
      if (handleShortcut(e, pressing)) { e.preventDefault(); }
    });
  }

  function handleShortcut(e, pressing) {
    var key = e.key.toLowerCase();
    if (e.ctrlKey && (key === "z" || key === "y")) { undoRedo(key === "z" ? "undo" : "redo"); return true; }
    if (e.ctrlKey && !e.altKey && !e.shiftKey) {
      if (key !== "a") { return handleClipKey(key); } // Ctrl+X / C / V
      if (!pressing) { selectAll(); }
      return true; // 選ばないときも、画面の文字が選ばれて青くなるのは防ぐ
    }
    if (key === "delete" && !e.altKey && !e.shiftKey && S.phase === 3) {
      // 引いている要素を消すと、離したときに無い要素を動かそうとして失敗する
      if (!pressing) { deleteSelected(); }
      return true;
    }
    return handleMoveKey(e); // 矢印キーと Esc
  }

  // ── ライフサイクル (サーバ常駐管理) ──
  // `app.py` は「窓を閉じた時の /quit ビーコン」＋「/ping ハートビート途絶を見張る
  // watchdog」でサーバを終了する設計。クライアントがこれらを送らないと、Edge の
  // コールド再起動で起動プロセスが早期終了した際にサーバが落ちて初回起動が空白になる。
  function startLifecycle() {
    new Worker("ping-worker.js").postMessage(window.__authHeaders()); // 生存の知らせ
    // 窓を閉じる時の終了ビーコン。beforeunload ではなく pagehide + sendBeacon が確実。
    // 最小化でも hidden になる visibilitychange は使わない (最小化でサーバを殺さないため)。
    // ビーコン不達でもハートビート途絶 watchdog がバックストップになる。
    // `sendBeacon` はヘッダを付けられないため、トークンだけはクエリで送る (`__authUrl`)。
    window.addEventListener("pagehide", function () {
      try { navigator.sendBeacon(window.__authUrl("/quit")); } catch (e) {}
    });
  }

  // ── 起動 ──
  window.__rpcReady.then(function () {
    window.__state = S; // E2E/デバッグ用の読み取り窓
    window.__toast = toast; // E2E: 通知の表示時間と置き換えを直接確かめる
    window.__waitParsed = waitParsed; // E2E: 解析待ちを重ねたときの待ち画面を直接確かめる
    initRail({ render: render });
    initFigure({ render: render, figName: figName });
    initOverlays({ rpc: rpc, afterEdit: afterEdit, pageOf: function () { return S.PAGES[S.page]; }, syncSelected: syncSelected, blurTextEntry: blurTextEntry });
    initMove({
      rpc: rpc, afterEdit: afterEdit, host: document.getElementById("trim-stage"), hasPendingText: hasPendingText,
      onSelection: function () { syncSelection(); }, useMoveTool: useMoveTool,
    });
    syncCoverBox();
    initTextEdit({
      rpc: rpc, afterEdit: afterEdit, pageOf: function () { return S.PAGES[S.page]; },
      selectedIds: textFormIds, refreshSel: refreshSel, selectionMark: selectionMark, textIds: editableTextIds, isActive: isMoveActive,
      waitParsed: waitParsed,
    }).then(syncPanel); // 書体の一覧が届いて文字の欄が出たら、パネルも合わせる
    wireStatic();
    render();
    startLifecycle();
    restoreFiles();
  });
})();
