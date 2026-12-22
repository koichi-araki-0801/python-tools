# SVG ラベル位置エディタ（LabelEditor）

pie-chart が生成した円グラフ SVG を読み込み、**ラベル（文字）と引出線をマウスで動かして位置を微調整**し、修正版の SVG を保存するデスクトップアプリです。`LabelEditor.exe` をダブルクリックすると、Windows 標準の Microsoft Edge がアプリ窓として開きます。配布物は exe 1 つだけで、追加のインストールは要りません。

## 使う人

使い方は `docs/graph-editor/graph-editor_手引き.html`（操作手順書）にあります。

## 配る人

exe のビルド・配布・トラブル対応は、`docs/graph-editor/src/デプロイ運用手順書.md` にあります。

## 直す人

| 知りたいこと | 読むもの |
|---|---|
| 環境の準備、ソースからの起動、どこを直すか、テストの流し方 | `docs/pdftosvg/src/保守の手引き.md`（PdfToSvg と共通） |
| 変えてはいけないことと理由 | `docs/graph-editor/src/設計正典.md` |
| 仕組み、ファイルごとの役割 | `docs/graph-editor/src/設計書.md` |
| 画面項目と入出力の一覧 | `docs/graph-editor/src/LabelEditor_仕様一覧.md` |

主なファイルは次のとおりです。

| ファイル | 役割 |
|---|---|
| `app.py` | 画面を配信する小さなサーバ（標準ライブラリだけ）。Edge の起動と終了もここ |
| `resources/web/` | 画面。`ui.html`・`styles.css`・`js/`（編集の処理）・`lib/leader_geom.cjs`（引出線の計算） |
| `scripts/build.bat` | exe を作る |
| `setup-dev.bat` | 開発用の環境を作る |
| `test/` | テスト |
