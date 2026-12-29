// =============================================================================
// rpc.js — ローカル HTTP サーバ (`app.py` / `server.py`) の /rpc を叩くクライアント
// =============================================================================
// `window.rpc(method, args)` -> Promise を公開する。`app.js` は起動時に `window.__rpcReady`
// を待つ (接続の手続きは無いので、すぐ済む)。
//
// 認可: サーバは非安全メソッド (`/rpc` `/upload` `/quit` `/ping`) に**起動ごとの
// セッショントークン**を要求する (`web/origin_guard.py` の G6)。値は `app.py` が
// `--app=` の URL クエリでこの窓にだけ渡すので、ここで一度だけ読み取って公開する。
// `rpc.js` は `index.html` の最初の `<script>` なので、`app.js` から必ず参照できる。
(function () {
  "use strict";

  // URL からトークンを取る。**クエリから消さない** (`history.replaceState` で除くと、
  // 利用者が窓を再読込した瞬間にトークンを失いアプリが動かなくなる)。
  var TOKEN = new URLSearchParams(window.location.search).get("token") || "";

  // トークンを載せた fetch ヘッダを組む。`extra` は Content-Type 等の追加分。
  window.__authHeaders = function (extra) {
    var h = { "X-Session-Token": TOKEN };
    if (extra) { Object.keys(extra).forEach(function (k) { h[k] = extra[k]; }); }
    return h;
  };

  // `navigator.sendBeacon` はヘッダを付けられないので、そこだけクエリでトークンを送る
  // (サーバはヘッダ・クエリのどちらでも受ける)。
  window.__authUrl = function (path) {
    return path + (path.indexOf("?") < 0 ? "?" : "&") + "token=" + encodeURIComponent(TOKEN);
  };

  window.__rpcReady = Promise.resolve();

  // 編集の RPC。欄を書き換えてすぐ「削除」や Ctrl+Z を押すと、応答を待たずに次の RPC が出る。別々の
  // 接続なので、そのまま送ると、遅い PC ではサーバに届く順が入れ替わり、消した要素への更新が失敗したり、
  // 1 つ前の操作が戻ったりする。編集の後に出た RPC は、どれも編集の応答を待ってから送る。
  var EDITS = [
    "addBorder", "updateBorder", "addCover", "updateCover", "editText", "revertText",
    "moveElements", "scaleElements", "reflowText", "rotateElements", "rotatePage",
    "applyDelete", "restoreElements", "deleteRegion",
    "copyElements", "cutElements", "pasteElements", "clearClipboard",
    "applyDictMatch", "revertDictMatch", "reapplyDict", "reapplyDictPage",
    "dictAdd", "dictDelete", "dictImportJson", "setSuggestJoin",
    "undo", "redo", "removeFile",
  ];
  var edits = Promise.resolve(); // 送った編集の応答 (失敗したものも済んだとみなす)

  window.rpc = function (method, args) {
    var sent = edits.then(function () { return send(method, args); });
    if (EDITS.indexOf(method) >= 0) { edits = sent.catch(function () {}); }
    return sent;
  };

  async function send(method, args) {
    var res;
    try {
      res = await fetch("/rpc", {
        method: "POST",
        headers: window.__authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ method: method, args: args || {} }),
      });
    } catch (_e) {
      throw new Error("アプリと通信できませんでした。アプリを起動し直してください。");
    }
    var j = await res.json();
    if (j.ok) { return j.data; }
    throw new Error(j.error || "サーバとの通信に失敗しました");
  }
})();
