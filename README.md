# python-tools

帳票図版の加工ツール群。Windows + Python 3.13 + Microsoft Edge で動く。

- `pdftosvg/`（PdfToSvg）: PDF から図版を SVG として抜き出し、文字を辞書で置き換えるツール。運用報告書の「当社のスチュワードシップ活動」の図だけをグレースケールの SVG にする専用モードがある。
- `graph-editor/`（LabelEditor）: 円グラフ SVG のラベルと引出線を手で微調整するツール。
- `docs/`: 各ツールの原稿（`docs/<名前>/src/`）と、そこから作った HTML。`docs/_build/` が HTML を作る。
- `scripts/`: 開発用の環境の準備と、コミット・push のときに走る検査。

## 読むもの

| 知りたいこと | 読むもの |
|---|---|
| 使い方 | `docs/pdftosvg/pdftosvg_手引き.html`、`docs/graph-editor/graph-editor_手引き.html` |
| 環境の準備、どこを直すか、テストの流し方、検査で止まったとき | [保守の手引き](docs/pdftosvg/src/保守の手引き.md)（両方のツールで共通） |
| 各ツールの概要と原稿の一覧 | [pdftosvg/README.md](pdftosvg/README.md)、[graph-editor/README.md](graph-editor/README.md) |
| コメントの書き方 | [docs/コメント規約.md](docs/コメント規約.md) |

## CI（GitHub Actions）

`.github/workflows/ci.yml` が、main への push と PR のたびに ubuntu-latest + Python 3.13 で次のジョブを流す。

- `checks`: 依存を使わない検査（コメント規約、JS の波括弧、requirements と pin ファイルの形式）。venv の作成に失敗しても結果が見えるように、venv を作らずに走らせる。
- `plan`: 変わったファイルから、検査するプロジェクトを決める。判定は手元の push 前の検査と同じ `scripts/lib/dev_projects.py` の表で行う。比べる元が取れないとき（最初の push、force push の後など）は全部を対象にする。
- `root`（いつも）・`pdftosvg`・`graph-editor`（`plan` が対象にしたときだけ）: 開発機と同じ `scripts/setup_dev.py` に `--ci` を付けて venv を作り、テストを流す。`root` では ruff の検査も流す。E2E（`-m e2e`）は CI では流さず、手元の push 前の検査で流す。

## リリース

GitHub のリリースは、ソースコードのスナップショットだけを配る。exe は添付しない。タグは日付（例 `2026.12.22`）で切る。
