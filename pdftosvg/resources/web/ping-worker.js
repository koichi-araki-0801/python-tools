// =============================================================================
// ping-worker.js — アプリが開いていることをサーバへ知らせ続ける (Web Worker)
// =============================================================================
// サーバ (`src/app.py`) は、知らせが 60 秒とだえると終了する。画面の側のタイマーは、閉じる前の確認を
// 出している間は止まるので、止まらない Worker から送る。
var PING_INTERVAL_MS = 10000;

/** `app.js` が送り方 (トークンの入ったヘッダ) を 1 回渡す。 */
self.onmessage = function (e) {
  setInterval(function () {
    fetch("/ping", { method: "POST", headers: e.data }).catch(function () {});
  }, PING_INTERVAL_MS);
};
