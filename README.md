# python-tools

帳票図版の加工ツール群(`pdf-to-svg` / `graph-editor`)。Python 専用。

- `pdf-to-svg`: PDF から SVG への変換・辞書置換ツール(Edge シェル UI)。
  - 運用報告書の「当社のスチュワードシップ活動」の図だけを切り出してグレースケール SVG にする専用モードあり。
- `graph-editor`(旧 LabelEditor): SVG ラベル・引出線の手動微調整ツール(Edge シェル UI)。
- `docs/`: 各ツールの設計書・操作手順書・移植対応表。
- `docs/_build/`: ドキュメント生成エンジン(Markdown → HTML)。

## 必要環境

- Windows + `py -3.13`(Python ランチャ経由で 3.13 系を起動できること)。`py -3.13` を直接使うのは
  `setup-dev.bat` が開発用の `.venv` を、各 `scripts\build.bat` が exe ビルド用の `.venv-build` を
  作るときと、`scripts\check-requirements.bat` だけで、開発とテストはリポジトリ直下の `.venv` の Python(`.venv\Scripts\python.exe`)で行う。
- Microsoft Edge(`pdf-to-svg` / `graph-editor` は Edge シェル UI が前提)。

## セットアップ

```bat
setup-dev.bat
```

行うこと:

1. `py -3.13` と Edge の存在確認。
2. requirements と pin ファイルの形式検査(`scripts/check_requirements.py`)。
3. リポジトリ直下に `.venv` を作り、`scripts/setup_dev.py` の `REQUIREMENTS`(明示リスト)に
   挙げた requirements 一式を PyPI から導入する。続けて `PINS` に挙げた
   `pdf-to-svg/pymupdf-pin.txt`(PyMuPDF だけを固定するファイル)を `pip install --no-deps -r`
   で入れる。PyMuPDF のフル版は onnxruntime・numpy などを依存に持つが、pdf-to-svg はそれらを
   使わないので、依存ごとは入れない(exe のビルドも同じ入れ方をする。理由は pdf-to-svg の
   設計書 14 章)。requirements や pin ファイルを新設・移動したらこの一覧も更新する(更新漏れは
   `scripts/test_python_tools_scripts.py` が落とす)。
4. 導入がすべて成功したら、requirements と pin ファイルのダイジェストを
   `.venv/python-tools-setup.json` に書く。次回からは、これが今の requirements と一致すれば
   導入を省く。一致しなければ `.venv` を消して作り直す(上書きで入れ直すと、requirements から
   消した依存が残るため)。
5. docs の mermaid ランタイムを GitHub Releases から取得する(下記「docs の mermaid
   ランタイム」節)。取得できなくても警告に留めてセットアップは続行する。
6. `git config core.hooksPath scripts/hooks` — 下記「開発フロー」節の 3 フックを
   有効化する。

requirements が変わっていなくても作り直したいときは `setup-dev.bat --clean` を使う。
`--ci` は CI 用(`python scripts/setup_dev.py --ci`)で、Edge の確認・docs の mermaid ランタイムの取得・
`core.hooksPath` の設定を省く。

### `.venv` を使う決まり

フック・bat ランチャ(`pdf-to-svg\run.bat`・各 `scripts\build.bat`・`docs\_build\build_all.bat`
など)・CI は `.venv` の Python で動く。`.venv` が無いとき、または requirements と pin ファイルが
`.venv` を作ったときから変わっているとき(`scripts/lib/dev_venv.py --check` が判定する)は、
`setup-dev.bat` を実行するよう案内して止まる。グローバルの Python へは戻らない。

テストも `.venv` で流す。

```bat
.venv\Scripts\python.exe -m pytest pdf-to-svg
```

グローバルの Python で pdf-to-svg のテストを流すと、PyMuPDF の依存(onnxruntime など)が
入っていないことを確かめる `pdf-to-svg/test/test_pymupdf_no_deps.py` が落ちる。グローバルに
PyMuPDF を依存ごと入れていると、そこで条件が崩れるためである。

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
  `scripts/check_canon_summary.py`(`.claude/rules/design-canon-summary.md` が設計正典と
  同期しているかの検査。`.claude/` は git 管理外で CI では検査できず、ここが唯一のゲート。
  要約が無い環境ではスキップ) → `pytest scripts` → `pytest docs/_build` →
  `pytest pdf-to-svg` → `pytest graph-editor` → `pytest pdf-to-svg -m e2e` →
  `pytest graph-editor -m e2e`。

  **実測(2026-08-29・全件緑の状態)**: 合計 **約 100 秒**(scripts 2.1s / docs/_build 0.6s /
  pdf-to-svg 39.3s / graph-editor 31.5s / pdf-to-svg e2e 9.7s / graph-editor e2e 16.8s)。
  想定していた 2-4 分より短く収まったため、e2e 2 種を pre-push から外す退避判断は
  **不要**と判断した(このまま維持する)。将来テストが増えて重くなった場合は、e2e 2 種を
  pre-push から外し `.venv\Scripts\python.exe -m pytest <pdf-to-svg|graph-editor> -m e2e` による明示実行へ
  切り替える(その場合は本節と CI 実測の記録も更新すること)。

## CI(GitHub Actions)

`.github/workflows/ci.yml` は push / PR のたび ubuntu-latest + Python 3.13 で実行する:
コメント規約の検査(`check_comments.py`)→ requirements と pin ファイルの形式検査
(`check_requirements.py ... --pin ...`)→ `python scripts/setup_dev.py --ci` で `.venv` を作り
依存を導入(PyMuPDF は開発機と同じく `--no-deps`)→
`.venv/bin/python -m playwright install --with-deps msedge` → `.venv/bin/python -m pytest` で
`scripts` / `pdf-to-svg` / `graph-editor` / `docs/_build`(既定収集。`browser` マーカーは含み
`e2e` は addopts で除外)。先頭の 2 つの検査は依存を使わないので、`.venv` を作る前に
ランナーの `python` で走らせる(`.venv` の作成に失敗しても結果が見えるようにするため)。

## コメント規約

コメントの書き方は `docs/コメント規約.md` が唯一の正典。機械判定できる項目
(`.ps1` を持たない方針・レビュー所見番号の残存・装飾ボックスヘッダ有無)は
`scripts/check_comments.py` が検査する(単独実行も可):

```bat
.venv\Scripts\python.exe scripts\check_comments.py
```
