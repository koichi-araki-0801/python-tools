// =============================================================================
// dom.js — 画面のどこからでも使う小道具 (アプリの状態 `S` は読まない)
// =============================================================================

// インライン SVG アイコン生成。`p`=path 群, `w`=一辺px(任意), `sw`=stroke幅(既定1.7)、
// `cls`=付与する class 属性(任意)。
export function svg(p, w, sw, cls) {
  return (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="' +
    (sw || 1.7) +
    '" stroke-linecap="round" stroke-linejoin="round"' +
    (cls ? ' class="' + cls + '"' : "") +
    (w ? ' style="width:' + w + "px;height:" + w + 'px"' : "") +
    ">" +
    p +
    "</svg>"
  );
}

// HTML 属性/本文へ埋め込む際の最小エスケープ。graph-editor `utils.js` の `escapeHtml`
// と置換表を逐語一致させる(並行実装。片方を変えたら両方)。一致は
// `test_parallel_impl_drift.py` が機械検証する。
export function esc(s) {
  return String(s).replace(/[&<>"']/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
  });
}

// ── アイコン (`svg()` に渡す線の形) ──

export var fileIcon = '<path d="M6 3.5A1.5 1.5 0 0 1 7.5 2h6L19 7.5v13A1.5 1.5 0 0 1 17.5 22h-10A1.5 1.5 0 0 1 6 20.5V3.5Z"/><path d="M13 2v6h6"/>';
export var xIcon = '<path d="m6 6 12 12M18 6 6 18"/>';
export var chevD = '<path d="m10 6 6 6-6 6"/>';
export var chevL = '<path d="m14 6-6 6 6 6"/>';
var checkD = "m4.5 12.5 5 5 10-11";
export var ckMark = svg('<path d="' + checkD + '"/>', 11, 2.4);

// ── 失敗の文言と通知 ──

/** 失敗の理由の文。理由が無いときは `fallback`。 */
export function errText(e, fallback) {
  return String((e && e.message) || fallback || e);
}

/** フッターの案内 (HTML で渡す)。 */
export function setHint(html) { document.getElementById("nav-hint").innerHTML = html; }

// 画面下部の通知 (graph-editor と同型)。フッター文字 (`setHint`) は視線が届きにくい
// ため、完了などの重要イベントはこちらでも知らせる。`aria-live` は index.html 側に付与。
// 知らせ ("info") は文字数に比例した時間で消える。失敗 ("error") は読み終える前に消えると
// 理由が分からなくなるので、× を押すまで残し (`sticky`)、選択やコピーもできるようにする。
const TOAST_MIN_MS = 3200;
const TOAST_PER_CHAR_MS = 80;
const TOAST_MAX_MS = 10000;
let toastTimer = null;
let waitingInfo = null; // 失敗の通知を閉じるまで待たせている、最後のお知らせ
export function toast(msg, kind) {
  var t = document.getElementById("toast");
  if (kind !== "error" && t.classList.contains("sticky")) { waitingInfo = msg; return; }
  t.querySelector(".toast-body").textContent = msg;
  t.classList.add("on");
  clearTimeout(toastTimer);
  if (kind === "error") {
    t.classList.add("sticky");
    return;
  }
  t.classList.remove("sticky");
  var ms = Math.min(TOAST_MAX_MS, TOAST_MIN_MS + TOAST_PER_CHAR_MS * String(msg).length);
  toastTimer = setTimeout(function () { t.classList.remove("on"); }, ms);
}

/** 通知を閉じる (× のボタン)。 */
export function closeToast() {
  clearTimeout(toastTimer);
  document.getElementById("toast").classList.remove("on", "sticky");
  var next = waitingInfo;
  waitingInfo = null;
  if (next !== null) { toast(next); }
}

// ── 要素を示す枠 ──

/** `host` の上に、要素 `target` を囲む青い枠を足して返す。`pad` は要素との間隔 (px)。 */
export function addSelBox(host, target, pad) {
  var hb = host.getBoundingClientRect(), tb = target.getBoundingClientRect();
  var box = document.createElement("div");
  box.className = "sel-box";
  box.style.left = (tb.left - hb.left - pad) + "px"; box.style.top = (tb.top - hb.top - pad) + "px";
  box.style.width = (tb.width + 2 * pad) + "px"; box.style.height = (tb.height + 2 * pad) + "px";
  host.appendChild(box);
  return box;
}

// ── ファイルの受け渡し ──
// File System Access API のネイティブピッカー (`showOpenFilePicker` / `showSaveFilePicker` /
// `showDirectoryPicker`) は VDI/リモートデスクトップの管理された Edge でレンダラごとクラッシュ
// するため一切使わない。開くのは `<input type=file>`、保存は `<a download>` (保存先は
// ダウンロードフォルダ固定) に統一する。

// `<input type=file>` でファイルを開く小ヘルパ (multiple/accept を指定可)。
export function pickViaInput(accept, multiple) {
  return new Promise(function (resolve) {
    var inp = document.createElement("input");
    inp.type = "file"; inp.accept = accept; inp.multiple = !!multiple;
    inp.addEventListener("change", function () { resolve([].slice.call(inp.files)); });
    inp.addEventListener("cancel", function () { resolve([]); });
    inp.click();
  });
}

export function downloadBlob(name, text, mime) {
  var url = URL.createObjectURL(new Blob([text], { type: mime || "application/octet-stream" }));
  var a = document.createElement("a");
  a.href = url; a.download = name; document.body.appendChild(a); a.click();
  setTimeout(function () { a.remove(); URL.revokeObjectURL(url); }, 1000);
}

// 1 ファイルを開いて File を返す。キャンセルで null。
export async function pickOneFile(mime, ext) {
  var files = await pickViaInput(ext + "," + mime, false);
  return files[0] || null;
}

// base64 → Uint8Array。ZIP 等のバイナリを `downloadBlob` (BlobPart) へ渡すための小ヘルパ。
export function b64ToBytes(b64) {
  var bin = atob(b64);
  var out = new Uint8Array(bin.length);
  for (var i = 0; i < bin.length; i++) { out[i] = bin.charCodeAt(i); }
  return out;
}
