// =============================================================================
// ping-worker.js — アプリが開いていることをサーバへ知らせ続ける (Web Worker)
// =============================================================================
// サーバ (`src/app.py`) は、知らせが 60 秒とだえると終了する。画面の側のタイマーは、閉じる前の確認を
// 出している間は止まるので、止まらない Worker から送る。
// サーバが終了の合図を受けてから待つ長さ (`src/web/server.py` の `_QUIT_GRACE`) より短くする
var PING_INTERVAL_MS = 3000;

/** `app.js` が送り方 (トークンの入ったヘッダ) を 1 回渡す。 */
self.onmessage = function (e) {
  function ping() { fetch("/ping", { method: "POST", headers: e.data }).catch(function () {}); }
  ping(); // 再読み込みの直後に、終了の合図を取り消す
  setInterval(ping, PING_INTERVAL_MS);
};
