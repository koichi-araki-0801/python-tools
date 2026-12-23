"""Web UI レイヤ: ローカル HTTP サーバ上のフロントエンドと Python バックエンドの橋渡し。

- `server`     : ローカル HTTP サーバ (静的配信 + /rpc + /upload + ライフサイクル)。
- `rpc_methods`: RPC (画面から呼ばれる関数) の表と、状態・ページの表示・辞書。
- `rpc_edit`   : 手順 3「移動・編集」の RPC。
- `rpc_export` : 手順 4「書き出し」の RPC。
- `rpc_common` : RPC が共有する状態 (`WebSession`) と引数の検査。
- `loader`     : アップロードされた PDF バイト列を `Document` へ。
- `commands`   : 編集操作のコマンド群 (redo/undo を持つ素の Python クラス)。
- `reflow`     : 行の分け直し (分け直せる選択かの判定と、その操作)。
- `rotate`     : 90 度の回転 (ページを中身ごと・選んだ要素だけ)。
- `undo_stack` : Undo/Redo のスタック (複数の操作を 1 回にまとめられる)。
"""
