# python-tools

帳票図版の加工ツール群(`pdftosvg` / `graph-editor`)。Python 専用。

- `pdftosvg`: PDF から SVG への変換・辞書置換ツール(Edge シェル UI)。
  - 運用報告書の「当社のスチュワードシップ活動」の図だけを切り出してグレースケール SVG にする専用モードあり。
- `graph-editor`(旧 LabelEditor): SVG ラベル・引出線の手動微調整ツール(Edge シェル UI)。
- `docs/`: 各ツールの設計書・操作手順書・移植対応表。
- `docs/_build/`: ドキュメント生成エンジン(Markdown → HTML)。

## 必要環境

- Windows + Python 3.13。`py -3.13`(Python ランチャ)を優先し、ランチャが無い端末では PATH の
  `python` を使う(その場合は `python` が 3.13 系であること。違えば setup が止まる)。venv の外の
  Python を直接使うのは各 `setup-dev.bat` が開発用の venv を、各 `scripts\build.bat` が exe ビルド用の `.venv-build` を
  作るときと、`scripts\check-requirements.bat` だけで、開発とテストはプロジェクトごとの開発用 venv の
  Python で行う(下記「開発用 venv の分け方」)。
- Microsoft Edge(`pdftosvg` / `graph-editor` は Edge シェル UI が前提)。

## セットアップ

### 開発用 venv の分け方

開発用 venv はプロジェクトごとに分かれている。各プロジェクトが自分の requirements だけで動くことを
保証するためで、どの venv にどの requirements を入れるかは `scripts/lib/dev_projects.py` の表が
唯一の正である。

| venv | 使うもの | 作る bat |
| --- | --- | --- |
| `.venv`(リポジトリ直下) | `scripts/`・`docs/_build/`・Git フック | `setup-dev.bat` |
| `pdftosvg\.venv` | pdftosvg(PyMuPDF を含む) | `pdftosvg\setup-dev.bat` |
| `graph-editor\.venv` | graph-editor | `graph-editor\setup-dev.bat` |

直下の `.venv` はフックが使うので、どのプロジェクトを触る人も最初に作る。プロジェクトの venv は、
そのプロジェクトを触るときだけ作ればよい(全部を一度に作る bat は置かない)。

```bat
rem 最初に一度だけ(フックと docs のビルド用)
setup-dev.bat
rem pdftosvg を触るとき
pdftosvg\setup-dev.bat
rem graph-editor を触るとき
graph-editor\setup-dev.bat
```

各 bat が行うこと(中身はどれも `scripts/setup_dev.py --project <名前>`):

1. 基になる Python(`py -3.13`、無ければ `python`)が 3.13 系であることの確認。Edge を使うプロジェクト(pdftosvg・graph-editor)では Edge の存在も確かめる。
2. requirements と pin ファイルの形式検査(`scripts/check_requirements.py`)。
3. その venv を作り、表に挙げた requirements を PyPI から導入する。pdftosvg の venv には
   続けて `pdftosvg/pymupdf-pin.txt`(PyMuPDF だけを固定するファイル)を `--no-deps` で入れる。
   PyMuPDF のフル版は onnxruntime・numpy などを依存に持つが、pdftosvg はそれらを使わない
   ので、依存ごとは入れない(exe のビルドも同じ入れ方をする。理由は pdftosvg の設計書 14 章)。
   requirements や pin ファイルを新設・移動したら表も更新する(更新漏れは
   `scripts/test_python_tools_scripts.py` が落とす)。
4. 分離の検査(`scripts/lib/venv_isolation.py`)。入った配布物が requirements の依存の閉包に
   収まり、`pip check` が PyMuPDF の行を除いて何も出さないことを確かめる。通らなければ stamp を
   書かずに止まる。
5. 導入と検査がすべて通ったら、その venv の requirements と pin ファイルのダイジェストを
   `<venv>/python-tools-setup.json` に書く。次回からは、これが今の requirements と一致すれば
   導入を省く。一致しなければ venv を消して作り直す(上書きで入れ直すと、requirements から
   消した依存が残るため)。
6. 直下の `setup-dev.bat` だけが、続けて docs の mermaid ランタイムを GitHub Releases から
   取得し(下記「docs の mermaid ランタイム」節。取得できなくても警告に留めて続行する)、
   `git config core.hooksPath scripts/hooks` で下記「開発フロー」節の 3 フックを有効化する。

requirements が変わっていなくても作り直したいときは、その bat に `--clean` を付ける。
`--ci` は CI 用(`python scripts/setup_dev.py --ci --project <名前>`)で、Edge の確認・docs の
mermaid ランタイムの取得・`core.hooksPath` の設定を省く。

### venv を使う決まり

フック・bat ランチャ・CI は、それぞれが使うプロジェクトの venv の Python で動く(フックと
`docs\_build\build_all.bat` は直下の `.venv`、`pdftosvg\run.bat`・`pdftosvg\scripts\build.bat`・
`docs\pdftosvg\_build\capture_screens.bat` は `pdftosvg\.venv`、`graph-editor\scripts\build.bat` は
`graph-editor\.venv`)。venv が無いとき、または requirements と pin ファイルが venv を作ったときから
変わっているとき(`scripts/lib/dev_venv.py --check --project <名前>` が判定する)は、そのプロジェクトの
`setup-dev.bat` を実行するよう案内して止まる。グローバルの Python へは戻らない。

テストも、そのプロジェクトの venv で流す。

```bat
.venv\Scripts\python.exe -m pytest scripts
pdftosvg\.venv\Scripts\python.exe -m pytest pdftosvg
graph-editor\.venv\Scripts\python.exe -m pytest graph-editor
```

グローバルの Python で pdftosvg のテストを流すと、PyMuPDF の依存(onnxruntime など)が
入っていないことを確かめる `pdftosvg/test/test_pymupdf_no_deps.py` が落ちる。グローバルに
PyMuPDF を依存ごと入れていると、そこで条件が崩れるためである。graph-editor の venv には
PyMuPDF が入っていないことを `graph-editor/test/test_no_pymupdf.py` が確かめる。

### docs の mermaid ランタイム

`docs/_build/vendor/` の `mermaid.min.js` / `mermaid-layout-elk.min.js`(合わせて約 4MB)は
git に入れず、GitHub Releases(タグ `docs-vendor-v1`)の `docs-vendor.tar.gz` として配布する。
`setup-dev.bat` が `scripts/fetch_docs_vendor.py` を呼んで取得し、git 管理下の
`docs/_build/vendor/manifest.txt` に書かれた sha256 と全件一致したときだけ配置する。
既に一致していれば取得しない。

取得できなくてもセットアップは成功で終わる。この 2 ファイルは docs の HTML ビルドだけが要る
依存で、未配置のときは mermaid 図が整形コード表示になる(`md2html.py` が警告を積む)。

`mermaid-layout-elk.min.js` は `@mermaid-js/layout-elk` を esbuild で単一 IIFE へ自前バンドル
したもので、CDN に同一物は無い。版を差し替えるときはリポジトリ所有者が次を行う。

```bat
tar -czf docs-vendor.tar.gz -C docs\_build\vendor mermaid.min.js mermaid-layout-elk.min.js
gh release upload docs-vendor-v1 docs-vendor.tar.gz --clobber
```

併せて `docs/_build/vendor/manifest.txt` の sha256 を新しい実体の値へ更新してコミットする。
更新を忘れると他端末の取得は sha256 不一致で配置されず警告が出る(黙って違う実体を使うことはない)。

## 開発フロー(Git hooks)

`scripts/hooks/`(sh シム + 同名 `.py` の対)に 3 フックを置く。有効化は上記セットアップの
手順4(`git config core.hooksPath scripts/hooks`)。

- **pre-commit**: ステージ済みファイルへコメント規約検査
  (`scripts/check_comments.py --staged`)を掛ける。
- **post-commit**: commit のたび次を**ベストエフォート**で実行する(失敗してもコミット
  自体は成立させる)。
  1. auto-push: 現在ブランチを upstream へ push する(force はしない。non-fast-forward で
     拒否された場合は警告を出すのみで、復旧は `git push --force-with-lease` を手動で行う)。
- **pre-push**: auto-push の `git push` を経由して**毎コミット同期的に**発火する。
  毎回次を順に実行し、1 つでも失敗すれば push を中止する:
  `scripts/check_comments.py`(フルツリーのコメント規約検査) →
  `local-only/hooks/` の手元だけの検査(git 管理外。置き場が無い端末では何もしない) →
  `scripts/check_blocks.py` →
  `scripts/check_ruff.py`(会社の複製で流している ruff と同じ規則の lint と format の検査。
  `--fix` を付けて手で流すと直す) →
  `pytest scripts` → `pytest docs/_build` →
  `pytest pdftosvg` → `pytest graph-editor` → `pytest pdftosvg -m e2e` →
  `pytest graph-editor -m e2e`。

  pytest の段は**push する変更に関係するプロジェクトだけ**を、そのプロジェクトの venv の Python で
  回す。push するコミットが変えたファイルを `scripts/lib/dev_projects.py` の表に照らして対象を
  決める(`scripts`・`docs/_build` は常に対象。`scripts/` や `.github/` など共有のファイルを
  変えたとき、差分が分からないとき、手で直接起動したときは全部)。対象外のプロジェクトは
  飛ばし、`[pre-push] <名前> は変更が無いので飛ばしました` と出す。対象のプロジェクトの venv が
  無い・古いときは、検査を始める前にそのプロジェクトの `setup-dev.bat` を案内して止まる。

  **実測(2026-08-29・全件緑の状態)**: 合計 **約 100 秒**(scripts 2.1s / docs/_build 0.6s /
  pdftosvg 39.3s / graph-editor 31.5s / pdftosvg e2e 9.7s / graph-editor e2e 16.8s)。
  想定していた 2-4 分より短く収まったため、e2e 2 種を pre-push から外す退避判断は
  **不要**と判断した(このまま維持する)。将来テストが増えて重くなった場合は、e2e 2 種を
  pre-push から外し `<pdftosvg|graph-editor>\.venv\Scripts\python.exe -m pytest <pdftosvg|graph-editor> -m e2e` による明示実行へ
  切り替える(その場合は本節と CI 実測の記録も更新すること)。

## CI(GitHub Actions)

`.github/workflows/ci.yml` は push / PR のたび ubuntu-latest + Python 3.13 で、次のジョブに
分けて実行する。

- `checks`: 依存を使わない検査(コメント規約の `check_comments.py`、`check_blocks.py`、
  requirements と pin ファイルの形式検査 `check_requirements.py ... --pin ...`)。venv を作らず
  ランナーの `python` で走らせる(venv の作成に失敗しても結果が見えるようにするため)。
- `plan`: push された範囲の変更から、検査するプロジェクトを決める。判定は pre-push と同じ
  `scripts/lib/dev_projects.py` の表で行う。比べる元が取れないとき(最初の push・force push の
  後など)は全プロジェクト。
- `root`(常に)・`pdftosvg`・`graph-editor`(`plan` が対象としたときだけ): 開発機と同じ
  `python scripts/setup_dev.py --ci --project <名前>` でそのプロジェクトの venv を作り(分離の
  検査も流れる)、そのプロジェクトのテストをその venv で流す(既定収集。`browser` マーカーは
  含み、`e2e` は addopts で除外)。pdftosvg・graph-editor では先に
  `<名前>/.venv/bin/python -m playwright install --with-deps msedge` で Edge を入れる。
  `root` では pytest の前に `scripts/check_ruff.py`(ruff の lint と format の検査)を流す(ruff は直下 `.venv` に
  入るため、依存を使わない `checks` ではなくここに置く)。

## コメント規約

コメントの書き方は `docs/コメント規約.md` が唯一の正典。機械判定できる項目
(`.ps1` を持たない方針・レビュー所見番号の残存・装飾ボックスヘッダ有無)は
`scripts/check_comments.py` が検査する(単独実行も可):

```bat
.venv\Scripts\python.exe scripts\check_comments.py
```
