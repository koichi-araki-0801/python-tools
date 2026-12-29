// =============================================================================
// state.js — 4 ステップ状態機械の状態オブジェクトと遷移・導出ロジック
// =============================================================================
// フロントの可変変数を単一の状態オブジェクト `S` へ集約し、状態にしか触れない
// 導出・遷移関数を同居させる。
// DOM には一切触れない (書き出し範囲のテキスト入力値などは引数で受ける) ため、
// 実ブラウザの単体 (`test/test_js_state.py`) が状態機械を検証できる。
// 描画 (`render`) は呼ばない — 遷移後の再描画は呼び出し側 `app.js` の責務。

import { isSameFigure } from "./geometry.js";

// ── 1. 状態オブジェクト (唯一の可変状態) ──

var S = {
  FILES: [],            // [{name, pages, size}]
  PAGES: [],            // [{fileIndex, pageInFile}] (全ファイル通しの平坦列)
  FILE_START: [],       // fileIndex -> 通し先頭ページ index
  TOTAL: 0,
  scanned: [],           // ページごとの純スキャン判定 (`state` の `scanned[]`)。手順 2 の対象外の判定源
  parsed: [],            // ページごとの解析済みの印 (`state` の `parsed[]`)。未解析のページは件数 0・スキャンでない扱い
  matches2: [],          // ページごとの {applied, pending} (辞書に一致した箇所の 置換済み / 未置換 の件数)
  edits3: [],            // ページごとの {removed, borders, covers, texts, turn} (`toEdits`。turn は回した角度)
  phase: 1,             // ウィザード手順 (1=取込 / 2=置換 / 3=編集 / 4=書き出し)
  page: 0,              // 現在ページ (通し index)
  filterFor: { 2: "matched", 3: "all" },   // レールの絞り込み (手順 2: matched|all / 手順 3: all|edited)
  dictCount: null,       // 辞書の用語の件数 (`dict.js` が入れる。まだ分からない間は null)
  collapsed: {},        // "step:fi" -> true (レールのファイル折り畳み)
  tool: null,           // 手順3 ツール (null=無選択 / crop / border / cover / move)。無選択でもクリックでの要素選択は効く
  cropDrag: null,       // 範囲ドラッグ中の状態 {origin,rubber,mode,additive}
  dragMoved: false,     // 直前の mouseup がドラッグ由来か (続けて飛ぶ click を握り潰す)
  coverText: "",        // 文字追加ツールの文字 (空なら四角だけ)
  coverBox: true,       // 文字追加ツールで背景を四角で隠すか
  coverSel: null,       // 文字追加ツールで選んでいる要素 id (null = 未選択。入力欄は次に置く語)
  coverDrag: null,      // 追加した文字の移動・伸縮中の状態 (`rect-overlay.js` が使う)
  exporting: false,     // 書き出しの途中か (ファイルの増減と、次の書き出しを止める)
  svgCache: {},         // "fi:pi" (グレーは "fi:pi:g") -> `pageSvg` の応答
  zoomFor: { 2: 1, 3: 1, 4: 1 },        // 手順2/3/4 のキャンバス内ズーム倍率
  borderColor: "#000000",       // 枠線ツールの色 (未選択のとき = 次に置く枠線の色)
  borderWidth: 1,       // 枠線ツールの太さ (pt。未選択のとき = 次に置く枠線の太さ)
  cropAll: true,        // 範囲削除ツールで線や図形も消すか (false = 文字だけ。ページ・手順の移動では保つ)
  borderSel: null,      // 枠線ツールで選んでいる要素 id (null = 未選択。入力欄は次に置く値)
  borderDrag: null,     // 枠線の移動・伸縮中の状態 (`rect-overlay.js` が使う)
  moveSel: null,        // 「選んで編集」の選択 {elIds, bbox, limit, moveBox, textBox, reflow, pinned, frames, areas, homes} (null = 未選択。意味は `move.js` の冒頭)
  moveBlocked: [],      // ページごとの「移動できない」判定 (`state` の `moveBlocked[]`。スキャン・OCR 文字層のページ)
  clipboard: null,      // 切り取り・コピーの置き場 (`state` の `clipboard`。null = 空 / {kind:"cut"|"copy", fileIndex, pageInFile, elIds})
  expMode: "all",       // 書き出しモード: page/all/spec
  expFile: 0,           // spec モードの対象ファイル
  expFormat: "svg",     // 書き出す形式: "svg" | "pdf"
  lastChanges: [],       // 直近の `planPage` 結果 (`renderConfirm` と SVG 差替え後の再描画で共有)
  // ── グレーモード (図だけをモノクロで書き出す) ──
  gray: false,          // 手順 1 のチェック。ON で手順 2・3 を飛ばし、手順 4 が図の選択画面になる
  grayOut: false,       // 手順 4 のチェック「モノクロで書き出す」。書き出しだけに効く
  figCand: {},          // "fi:pi" -> [{x,y,w,h}] サーバが検出した候補 (取得済みページのみ)
  figSel: {},           // "fi:pi" -> [{x,y,w,h}] 採用した矩形 (検出結果はここへ複製され、以後は利用者のもの)
  figDrag: null,        // ハンドル伸縮・空白ドラッグ中の状態 (figure.js が使う)
};

// ── 2. 導出 (現在ページの別名参照) ──

function pkey() { var pg = S.PAGES[S.page]; return pg.fileIndex + ":" + pg.pageInFile; }
/** サーバへ送る引数。ページ `pg` の指定に `more` を足す。 */
function pageArgs(pg, more) {
  return Object.assign({ fileIndex: pg.fileIndex, pageInFile: pg.pageInFile }, more);
}
/** 開いているページの解析がすべて済んだか。 */
function allParsed() { var p = parseProgress(); return p.done >= p.total; }

function figKey(pg) { return pg.fileIndex + ":" + pg.pageInFile; }
/** ページ SVG キャッシュが取りうる 2 キー (カラー / グレー)。`invalidate` はモードを問わず
 *  両方消したいのでこちらを使い、`svgKey` は現在のモードに応じてどちらか片方を返す
 *  (キー生成の書式をここ 1 箇所にまとめ、2 箇所で手組みして食い違うのを防ぐ)。 */
function svgKeys(fi, pi) { return [fi + ":" + pi, fi + ":" + pi + ":g"]; }
/** ページ SVG キャッシュのキー。グレーは別の SVG なのでキーを分ける (モード切替で混ざらない) */
function svgKey(fi, pi) { return svgKeys(fi, pi)[outGray() ? 1 : 0]; }
/** 灰色で描く・書き出すか。図だけモード (`S.gray`) か、手順 4 のチェック (`S.grayOut`)。
 *  手順 2・3 はチェックを入れたままでもカラーのまま */
function outGray() { return S.gray || (S.grayOut && S.phase === 4); }
/** 通しページ g の採用矩形配列 (無ければ作る)。呼ぶだけで `S.figSel` に空配列を作ってしまうため、
 *  「まだ候補を記録していない」を見分けたい側 (`seedFigSel`) からは使わない (`figSelPeek` を使う)。 */
function figSelOf(g) {
  var pg = S.PAGES[g]; if (!pg) { return []; }
  var k = figKey(pg);
  return (S.figSel[k] = S.figSel[k] || []);
}
/** 通しページ g の採用矩形配列を作らずに覗く (無ければ空配列を返すだけ) */
function figSelPeek(g) {
  var pg = S.PAGES[g]; if (!pg) { return []; }
  return S.figSel[figKey(pg)] || [];
}
function figCount() { var n = 0; S.PAGES.forEach(function (pg, g) { n += figSelPeek(g).length; }); return n; }
/** サーバの候補を記録し、まだ候補を記録していないページだけ採用へ複製する。
 *  採用を複製するのは候補を初めて記録するときだけ。以後の再取得は利用者の採用を触らない
 *  (判定は `S.figSel` の有無ではなく `S.figCand` の Array 判定で行う。取得中に置く `null` の
 *  途中経過も未記録として扱いたいため、`undefined` と `null` の両方を「初回」とみなす)。 */
function seedFigSel(g, rects) {
  var pg = S.PAGES[g]; if (!pg) { return; }
  var k = figKey(pg);
  var firstTime = !Array.isArray(S.figCand[k]);
  S.figCand[k] = rects.map(function (r) { return { x: r.x, y: r.y, w: r.w, h: r.h }; });
  if (firstTime) { // 候補が届く前に手で引いた範囲は残す
    var drawn = S.figSel[k] || [];
    var fresh = S.figCand[k].filter(function (r) { return !drawn.some(function (d) { return isSameFigure(d, r); }); });
    S.figSel[k] = drawn.concat(fresh.map(function (r) { return Object.assign({}, r); }));
  }
}

// ── 3. 状態遷移 ──

// 旧ページ列と新ページ列が同一かを判定する。箇所単位の戻す/置換は 1 要素だけ変えて
// `state` を取り直すため、ファイル追加・削除が絡まない限りページ列自体は変わらない。
// この判定を通ったときだけ折り畳み・図の候補・採用を引き継ぐ (`applyState` 参照)。
function samePageList(oldPages, newPages) {
  if (oldPages.length !== newPages.length) { return false; }
  return oldPages.every(function (pg, i) {
    return pg.fileIndex === newPages[i].fileIndex && pg.pageInFile === newPages[i].pageInFile;
  });
}

/** サーバの `state` RPC 結果を取り込み、派生列 (FILE_START) とキャッシュを組み直す。
 *
 * ページの確認状態は持たないので、件数 (`matches2` / `edits3`) とスキャン判定 (`scanned`) は
 * 毎回そのまま取り込む。旧形式 (列なし) や短い列は 0 件・非スキャン扱いへ倒す (例外にしない)。
 * ファイル追加・削除でページ列が変わったときだけ、通し index をキーに持つ折り畳み・図の
 * 候補・採用を捨てる (持ち越すと別のページ・別のファイルを指す)。
 */
function applyState(st) {
  var samePages = samePageList(S.PAGES, st.pages);
  S.FILES = st.files; S.PAGES = st.pages; S.TOTAL = st.total;
  S.clipboard = st.clipboard || null;
  var before = S.edits3;
  S.parsed = []; S.matches2 = []; S.edits3 = []; S.scanned = []; S.moveBlocked = [];
  S.PAGES.forEach(function (_pg, g) { setPage(g, pageInfoAt(st, g)); });
  if (!samePages) { S.collapsed = {}; S.figCand = {}; S.figSel = {}; }
  else {
    // 図の範囲は採用したときの座標なので、向きが変わったページ (Undo・Redo を含む) の分は捨てる
    S.PAGES.forEach(function (pg, g) {
      if (!before[g] || before[g].turn === S.edits3[g].turn) { return; }
      delete S.figCand[figKey(pg)]; delete S.figSel[figKey(pg)];
    });
  }
  S.FILE_START = []; var s = 0;
  S.FILES.forEach(function (f, i) { S.FILE_START[i] = s; s += f.pages; });
  S.svgCache = {};
  if (S.page >= S.TOTAL) { S.page = 0; }
}

/** `state` の応答から通しページ g の分を取り出し、`parsePages` の 1 ページ分と同じ形にする。
 *  `parsed` を返さない古い応答 (テストの固定データ) は、全ページ解析済みとみなす。 */
function pageInfoAt(st, g) {
  function at(name) { return st[name] && st[name][g]; }
  return {
    parsed: st.parsed ? !!at("parsed") : true,
    matches2: at("matches2"), edits3: at("edits3"), scanned: at("scanned"), moveBlocked: at("moveBlocked"),
  };
}

/** サーバから届いた 1 ページ分 (`rpc_methods.py` の `_page_info`) を写す。無い項目は 0 と偽 */
function setPage(g, info) {
  var m = info.matches2 || [];
  S.parsed[g] = info.parsed !== false;
  S.matches2[g] = { applied: m[0] | 0, pending: m[1] | 0 };
  S.edits3[g] = toEdits(info.edits3);
  S.scanned[g] = !!info.scanned;
  S.moveBlocked[g] = !!info.moveBlocked;
}

/** 応答の `edits3` の 1 ページ分 `[削除, 枠線, 文字追加, 文字修正, 回した角度]` を読む。無い列は 0 */
function toEdits(e) {
  e = e || [];
  return { removed: e[0] | 0, borders: e[1] | 0, covers: e[2] | 0, texts: e[3] | 0, turn: e[4] | 0 };
}

/** 通しページ g の辞書一致の件数 (置換済み + 未置換)。0 なら「辞書に一致しないページ」 */
function matchCount(g) { var m = S.matches2[g]; return m ? m.applied + m.pending : 0; }
/** 通しページ g の編集の件数 (削除 + 枠線 + 文字追加 + 文字修正 + 向き)。0 なら「編集していないページ」 */
function editCount(g) { var e = S.edits3[g]; return e ? e.removed + e.borders + e.covers + e.texts + (e.turn ? 1 : 0) : 0; }

/** 辞書に用語が 1 件も無く、置き換えた所も無いか。件数が分からない間 (`null`) は空とみなさない */
function dictIsBlank() {
  return S.dictCount === 0 && !S.matches2.some(function (m) { return m.applied || m.pending; });
}

/** レールに出す通しページ index の配列。絞り込み (`S.filterFor`) を通した結果で、
 *  手順 2 はスキャンページを絞り込みに関わらず出さない (辞書が構造的に当たらないため)。
 *  辞書が空の間は一致するページが無いので、絞り込まずに出す。手順 3 はスキャンページも出す (文字追加の対象になる)。レールの行・ファイル行の件数はここを通す。 */
function railPages(phase) {
  var filt = phase === 2 && dictIsBlank() ? "all" : S.filterFor[phase]; var out = [];
  S.PAGES.forEach(function (_pg, g) {
    if (phase === 2) {
      if (S.scanned[g]) { return; }
      if (filt === "matched" && !matchCount(g)) { return; }
    } else if (filt === "edited" && !editCount(g)) { return; }
    out.push(g);
  });
  return out;
}
/** 手順 2 の「次の一致ページ」。from より後ろで辞書に一致 (スキャン以外) のページ、無ければ先頭から。
 *  無ければ -1 */
function nextMatched(from) {
  for (var i = from + 1; i < S.TOTAL; i++) { if (!S.scanned[i] && matchCount(i)) { return i; } }
  for (var j = 0; j < from; j++) { if (!S.scanned[j] && matchCount(j)) { return j; } }
  return -1;
}
/** ファイル fi のスキャンページ数 (手順 1 のカードのバッジ) */
function scannedCountOf(fi) {
  var f = S.FILES[fi]; if (!f) { return 0; }
  var start = S.FILE_START[fi] || 0; var n = 0;
  for (var p = 0; p < f.pages; p++) { if (S.scanned[start + p]) { n++; } }
  return n;
}
/** スキャンページの総数 (手順 1 のバナー・手順 2 の見出し) */
function scannedTotal() { return S.scanned.filter(Boolean).length; }
/** 手順 2 のまとめ: 置換済み・未置換の箇所数、一致のあるページ数、スキャンページ数 */
function matchTotals() {
  var t = { applied: 0, pending: 0, pages: 0, scanned: scannedTotal() };
  S.matches2.forEach(function (m, g) {
    if (S.scanned[g]) { return; }
    t.applied += m.applied; t.pending += m.pending;
    if (matchCount(g)) { t.pages++; }
  });
  return t;
}
/** 手順 3 のまとめ: 編集したページ数と、種類ごとの件数 (`turned` は向きを変えたページ数) */
function editTotals() {
  var t = { pages: 0, removed: 0, borders: 0, covers: 0, texts: 0, turned: 0 };
  S.edits3.forEach(function (e, g) {
    t.removed += e.removed; t.borders += e.borders; t.covers += e.covers; t.texts += e.texts;
    if (e.turn) { t.turned++; }
    if (editCount(g)) { t.pages++; }
  });
  return t;
}

/** 全ページが純スキャンか。ページが無ければ false (手順 1 の「次へ」は別途無効) */
function skipsPhase2() { return S.TOTAL > 0 && S.scanned.every(Boolean); }
/** 手順 2 に入ったとき表示するページ: 辞書に一致 (スキャン以外) の最初、無ければスキャン以外の最初、
 *  無ければ 0 */
function firstEditablePage2() {
  for (var i = 0; i < S.TOTAL; i++) { if (!S.scanned[i] && matchCount(i)) { return i; } }
  for (var j = 0; j < S.TOTAL; j++) { if (!S.scanned[j]) { return j; } }
  return 0;
}
/** 手順 2 に入る直前に呼ぶ。表示中のページがスキャンならレールに出ているページへ差し替える
 *  (レールに無いページに立つと、キャンバスに画像だけが出て何の画面か分からない)。スキャン以外に
 *  居るときは動かさない (「戻る」で見ていたページを保つ)。 */
function landOnPhase2() { if (S.scanned[S.page]) { S.page = firstEditablePage2();  }}
/** 手順 1 の「次へ」の行き先。グレーモードが最優先、次に手順 2 の省略。
 *  解析が終わる前は、解析済みにスキャンでないページが 1 つでもあれば手順 2 が要ると確定するので 2。
 *  解析済みが全部スキャン (または 0 ページ) で未解析が残るときは、手順 2 を省くか決められないので
 *  "wait" を返す。呼び出し側は解析が進んで "wait" でなくなるまで待つ。
 *  @returns {1|2|3|4|"wait"} */
function phaseAfterLoad() {
  if (S.gray) { return 4; }
  if (S.parsed.every(Boolean)) { return skipsPhase2() ? 3 : 2; }
  var anyText = S.PAGES.some(function (_pg, g) { return S.parsed[g] && !S.scanned[g]; });
  return anyText ? 2 : "wait";
}

/** 解析の進み具合 (全ファイルの合計)。 */
function parseProgress() {
  return { done: S.parsed.filter(Boolean).length, total: S.TOTAL };
}

/** `state` の応答のうち、画面がまだ未解析とみなしているのにサーバでは解析済みのページだけ件数を
 *  写す。表示 (`pageSvg` など) のついでにサーバが解析したページは `parsePages` の応答に載らない
 *  ので、解析ループがこれで追いつく。`applyState` と違い `svgCache` などは消さない。
 *  ページの並びが変わっていたら (ファイルの追加・削除の行き違い) `applyState` で全部取り直す。 */
function syncParsed(st) {
  if (!samePageList(S.PAGES, st.pages)) { applyState(st); return; }
  S.FILES = st.files;
  S.PAGES.forEach(function (_pg, g) {
    if (!S.parsed[g] && st.parsed[g]) { setPage(g, pageInfoAt(st, g)); }
  });
}

/** `parsePages` の応答で、解析したページの位置だけ件数を書き換える。`applyState` と違い
 *  `svgCache` などは消さない (解析は表示中のページの見た目を変えないため)。
 *  ファイルは `fileIndex` でなく `fileId` で探す。ファイルの削除と応答が行き違うと、応答の
 *  `fileIndex` (サーバの今の並び) と画面の並びがずれるため。見つからなければ何もしない。 */
function applyParsed(res) {
  var fi = S.FILES.findIndex(function (f) { return f.fileId === res.fileId; });
  if (fi < 0) { return; }
  var base = S.FILE_START[fi];
  res.pages.forEach(function (p) { setPage(base + p.pageInFile, p); });
}
/** 手順 3 の「戻る」の行き先。手順 2 を省略していれば手順 1 へ */
function phaseBeforeTrim() { return skipsPhase2() ? 1 : 2; }
/** 手順 4 の「戻る」の行き先 */
function phaseBeforeExport() { return S.gray ? 1 : 3; }
/** ステップバーのクリックで移ってよい手順か */
function stepAllowed(n) {
  if (S.gray) { return n === 1 || n === 4; }
  if (skipsPhase2() && n === 2) { return false; }
  return true;
}

/** 手順を移るときに、手順 3 の編集で使う一時状態を既定へ戻す。再描画は呼び出し側。
 *
 * 対象は「選んで編集」の選択・追加した文字の選択 (緑枠)・枠線の選択・ツール・`dragMoved` の 5 つ。手順を
 * またいで選択・ツールを残すと、戻った直後のクリックが残っていた選択を外して「削除」が効かなく
 * なり、ツールも「文字追加」や「範囲削除」のまま始まってしまう。`dragMoved` も一時状態の一つで、
 * ページ外の余白で mouseup したドラッグの直後は `wireEditTools` を経由せずここでツールが
 * `null` に戻ることがあり (「次へ」「戻る」・ステップバー)、そのときにフラグを残すと手順 3 へ
 * 戻ってからの最初の要素クリックが握り潰される。手順を移る経路 (「次へ」・「戻る」・ステップバー)
 * はすべてここを通す。表示中のページ (`S.page`) はここでは触らない (戻ったときに
 * 見ていたページを保つため)。
 */
function resetPhaseUi() {
  S.coverSel = null;
  S.borderSel = null;
  S.moveSel = null;
  S.tool = null;
  S.dragMoved = false;
}

/** 手順を 1 つ進める (2→3 / 3→4)。手順 3 の一時状態も戻す。再描画は呼び出し側 */
function advancePhase() {
  resetPhaseUi();
  if (S.phase === 2) { S.phase = 3; S.page = 0; } else if (S.phase === 3) { S.phase = 4; }
}

// ── 4. 書き出し範囲の算出 (spec 入力値は引数で受ける — DOM 非依存) ──

/** 現在のモードで書き出す [{fileIndex, pageInFile}] を返す (page モードは対象外) */
function exportPageList(specValue, parseSpecFn) {
  if (S.expMode === "all") { return S.PAGES.slice(); }
  if (S.expMode === "spec") {
    var fi = S.expFile; if (!S.FILES[fi]) { return []; }
    return parseSpecFn(specValue, S.FILES[fi].pages)
      .map(function (n) { return { fileIndex: fi, pageInFile: n - 1 }; });
  }
  return []; // page モードは `exportItems` (`export.js`) が 1 ページだけを組む
}

function expCount(specValue, parseSpecFn) {
  return S.expMode === "page" ? (S.TOTAL ? 1 : 0) : exportPageList(specValue, parseSpecFn).length;
}

/** グレーモードの書き出し対象: 採用矩形を 1 図 = 1 SVG に展開する (page モードは表示中のページだけ) */
function exportFigureList() {
  var pages = S.expMode === "page" ? [S.page] : S.PAGES.map(function (_pg, g) { return g; });
  var out = [];
  pages.forEach(function (g) {
    var pg = S.PAGES[g]; if (!pg) { return; }
    figSelPeek(g).forEach(function (r, i) {
      out.push({ fileIndex: pg.fileIndex, pageInFile: pg.pageInFile,
        clip: { x: r.x, y: r.y, w: r.w, h: r.h }, figIndex: i + 1, grayscale: true });
    });
  });
  return out;
}

/** 手順 4 右ペイン「採用した図」一覧: 採用矩形を `{fileIndex, pageInFile, figIndex, rect}` に
 *  展開する (DOM 非依存。`figSelPeek` 経由で読むだけなので非破壊)。`exportFigureList` は
 *  書き出し範囲 (`S.expMode`) で対象を絞るのに対し、一覧は「今なにを採用済みか」を見せる
 *  ものなので `S.expMode` に関係なく常に全ページ分を返す。 */
function adoptedFigures() {
  var out = [];
  S.PAGES.forEach(function (pg, g) {
    figSelPeek(g).forEach(function (r, i) {
      out.push({ fileIndex: pg.fileIndex, pageInFile: pg.pageInFile, figIndex: i + 1,
        rect: { x: r.x, y: r.y, w: r.w, h: r.h } });
    });
  });
  return out;
}

/** 項目列を送信サイズ予算で塊へ分ける。`sizeOf` は 1 件のバイト数を返す関数。
 *
 * ZIP 集約 (`zipEntries`) は SVG 本文をまるごと 1 リクエストで送るため、サーバの
 * RPC 本文上限を超えると書き出しごと失敗する。予算に収まる塊へ分けて ZIP を複数本に
 * する。1 件だけで予算を超える項目は塊に入れず、`big` に分けて返す (ZIP にせず保存する)。
 */
function chunkBySize(items, sizeOf, budget) {
  var chunks = [];
  var big = [];
  var cur = [];
  var sum = 0;
  items.forEach(function (it) {
    var n = sizeOf(it);
    if (n > budget) { big.push(it); return; }
    if (cur.length && sum + n > budget) { chunks.push(cur); cur = []; sum = 0; }
    cur.push(it); sum += n;
  });
  if (cur.length) { chunks.push(cur); }
  return { chunks: chunks, big: big };
}

/** ZIP のファイル名。対象が 1 PDF ならその名前を継ぎ、複数ファイル混在なら汎用名にする。
 *  グレー (`gray`。書き出しの開始時に採った `outGray()`) は `_gray` を挟み、Downloads でカラー版と
 *  衝突させない */
function zipName(list, gray) {
  var fis = {};
  list.forEach(function (it) { fis[it.fileIndex] = 1; });
  var keys = Object.keys(fis);
  var suffix = gray ? "_gray_svg.zip" : "_svg.zip";
  if (keys.length === 1 && S.FILES[+keys[0]]) {
    return S.FILES[+keys[0]].name.replace(/\.pdf$/i, "") + suffix;
  }
  return gray ? "svg_export_gray.zip" : "svg_export.zip";
}

/** 書き出す SVG 1 個の名前のうち、元ファイル名 (か利用者の名前) の後ろに付く部分。
 *  サーバの `exportSvg` の命名と同じ */
function svgNameTail(it) {
  return "_p" + (it.pageInFile + 1) + (it.figIndex ? "_fig" + it.figIndex : "") + (outGray() ? "_gray" : "");
}

/** 実際に書き出す形式 ("svg" | "pdf")。グレーモードは図ごとの SVG だけを書き出すので、
 *  選んだ形式 (`S.expFormat`) によらず "svg"。`S.expFormat` は書き換えないので、通常モードへ
 *  戻れば元の選択が効く。 */
function exportFormat() { return S.gray ? "svg" : S.expFormat; }

/** PDF 書き出しの仕事の割り振り: 書き出す一覧を元ファイル (`fileIndex`) ごとにまとめる。
 *  ファイルの並びは最初に現れた順、ファイルの中はページ (図) の並びのまま。サーバは 1 ファイルを
 *  書き終えてから次へ進み、書き終えたファイルへは戻れないため、先にまとめておく。
 *  各項目は `exportPdfAdd` の `items` の形 (`pageInFile` と、図なら `clip` / `figIndex`)。 */
function pdfJobs(list) {
  var jobs = [];
  var byFile = {};
  list.forEach(function (it) {
    var job = byFile[it.fileIndex];
    if (!job) {
      job = byFile[it.fileIndex] = { fileIndex: it.fileIndex, items: [] };
      jobs.push(job);
    }
    var item = { pageInFile: it.pageInFile };
    if (it.clip) { item.clip = it.clip; item.figIndex = it.figIndex; }
    job.items.push(item);
  });
  return jobs;
}

export {
  S, pkey, pageArgs, allParsed, outGray,
  figKey, svgKey, svgKeys, figSelOf, figSelPeek, figCount, seedFigSel, exportFigureList, adoptedFigures,
  matchCount, dictIsBlank, editCount, railPages, nextMatched, scannedCountOf, scannedTotal, matchTotals, editTotals,
  phaseAfterLoad, phaseBeforeExport, phaseBeforeTrim, stepAllowed, skipsPhase2, firstEditablePage2, landOnPhase2,
  applyState, applyParsed, syncParsed, parseProgress, resetPhaseUi, advancePhase,
  exportPageList, expCount, zipName, chunkBySize, pdfJobs, exportFormat, svgNameTail,
};
