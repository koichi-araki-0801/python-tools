---
audience: spec
title: PdfToSvg 仕様一覧（画面項目 / 入出力 / RPC・HTTP / テスト）
---

対象: PDF→SVG 変換ツール PdfToSvg（Edge シェル）・ 版 1.0 ・ 出典: pdftosvg/ 実装コード・テスト（DB なし）

# 画面項目定義

| No | ステップ | 項目 | コントロール | 説明 |
|:--:|---|---|---|---|
| 1 | 1. PDF選択 | ドロップゾーン | `D&D / ピッカー` | 複数PDF選択可 |
| 2 | 1. PDF選択 | ファイルリスト | `list（削除可）` | 選択PDF一覧 |
| 3 | 1. PDF選択 | 次へ | `button` | 1件以上で有効化 |
| 3.1 | 1. PDF選択 | 書き出し方 | `#mode-normal` / `#mode-gray` | ラジオ 2 択のカード（`.mode-card.on` が選択中）。「ページを SVG にする」（既定）と「図だけをグレースケールで書き出す」。グレーは手順 2・3 を省略して手順 4 へ直行（サーバ側の状態には影響しない）。通常側の流れ表示の「2 用語」（`#flow-step2`）は手順 2 を省略するとき打ち消し |
| 3.2 | 1. PDF選択 | スキャン画像のバナー | `#scan-banner` | スキャンページが 1 ページ以上あるとき、ファイル一覧の見出しとカードの間に常設。文言は全ページ用と混在用の 2 系統（グレーモードでは出さない）。全ページが純スキャンなら「次へ」は案内を出さず手順 3 へ直行し、ステップバーの 2 は非表示（`.stepbar.skip2`。注記は `#scan-skipnote`）・クリック不可、手順 3 の「戻る」は手順 1 へ |
| 3.3 | 1. PDF選択 | ファイルカードのバッジ | `.file-card .chip` | スキャンページを持つファイルに「スキャン画像 n / m ページ」（n = そのファイルのスキャンページ数、m = ページ数） |
| 4 | 2. 用語置換 | ページプレビュー | `SVG表示（ズーム）` | 中央キャンバス |
| 4.1 | 2. 用語置換 | ページレール | `#pagenav` | 絞り込みの既定は「辞書に一致したページだけ」（もう一方は「すべてのページ」）。各行の右端に「置換 a ・ 未置換 b」（0 の側は省略）。純スキャンページはどちらの絞り込みでも行を出さない。見出しに「全 N ページ　辞書に一致 n ページ　対象外 k」（対象外はスキャンページが 1 ページ以上のときだけ）。行が 1 つも出ないときは「この絞り込みに該当するページはありません」（手順 3 と共通の文言） |
| 4.2 | 2. 用語置換 / 3. 削除・枠線 | ページへ移動 | `#pgnav-2` / `#pgnav-3`（`.page-jump`） | キャンバス下。ファイル選択 + ページ番号 + 「移動」+ 前後（‹ ›）。レールの絞り込みに出ていないページへも番号で移れる |
| 4.3 | 2. 用語置換 | 件数カード | `.count-card` | 「このページで置き換えた語」の数。中立の背景で 0 件でも緑にしない。説明文で未置換の残り件数を示す |
| 4.4 | 2. 用語置換 | ページ送り | `#prev-page-2` / `#next-match-2` | 右パネル下部。「前のページ」は通し −1、「次の一致ページ」は `nextMatched` で表示中より後ろの一致のあるページへ（末尾まで無ければ先頭から探す）。いずれも該当が無ければ無効 |
| 5 | 2. 用語置換 | 確認タブ | `置換一覧` | クリックでハイライト・枠超過の警告（「枠の幅を超えています」/「枠の高さを超えています」。`planPage` の `warning` の種類で出し分け）。置換後の改行は薄い `↵` の印で 1 行に表示。行ごとに番号マーカーと対応（No.12）、戻す/置換ボタンで箇所単位に取消・適用（No.11） |
| 6 | 2. 用語置換 | 元の語 | `#dict-src` | 辞書追加フォーム |
| 7 | 2. 用語置換 | 置換後 | `#dict-tgt`（`textarea`） | 辞書追加フォーム。Enter で改行、Ctrl+Enter で「辞書に追加」。高さは 2 行から内容に合わせて 4 行まで伸び、それ以上はスクロール |
| 7.1 | 2. 用語置換 | 辞書の一覧 | `#dict-rows` | 登録した語の一覧。見出し行を固定したまま行だけが縦にスクロールする（上限 20,000 件）。改行は `↵` の印で 1 行に表示 |
| 8 | 2. 用語置換 | クリック取り込みで折返しを連結 | `#chk-suggest-join` | suggest_join フラグ（既定 OFF。ON で連結取り込み・連結由来を記録） |
| 9 | 2. 用語置換 | このページのみ再適用 | `#btn-reapply-page` | 主ボタン（既定）。表示中ページへ辞書適用（ヘッダ・本文を問わず全文） |
| 10 | 2. 用語置換 | 全ファイルに再適用 | `#btn-reapply` | 明示選択で辞書変更を全PDFへ |
| 11 | 2. 用語置換 | 戻す / 置換 | `.change-row .act-revert` / `.act-apply` | 確認一覧の行ごとに 1 箇所だけ置換前へ戻す / 1 箇所だけ置換する（Undo 可） |
| 12 | 2. 用語置換 | 番号マーカー | `#doc-master svg [data-editor-marks]` | 一覧の通し番号をページ上の該当箇所へ描く（表示用のみ・書き出しには含めない）。行ホバーで枠強調 |
| 13 | 2. 用語置換 | 辞書の保存 / 辞書の取込 | `#btn-dict-export / import` | 辞書の JSON 入出力（連結由来 joined を保持） |
| 14 | 3. 削除・枠線 | ツール | `範囲削除 / 枠線 / 文字追加 / 移動・編集` | 編集モード切替（初期は無選択。押下中のタブを再度押すと無選択へ戻る。「移動・編集」以外では、ツールに関係なく要素のクリックで青枠（「削除」の対象）が付く） |
| 14.0 | 3. 削除・枠線 | 線や図形も消す | `#crop-all`（`#crop-opts`） | 「範囲削除」を選んだときだけ、右パネルの先頭に出るチェック。既定は外れていて、範囲削除は文字（手動の上書きを含む）だけを消す。入れると罫線・図形・枠線も消す。手順・ページを移っても保つ。外れていて何も消えなかったときはフッターに「文字がありません（線や図形も消すときはチェックを入れてください）」 |
| 14.1 | 3. 削除・枠線 | 追加する文字 | `#cover-text`（`textarea`） / `#cover-box` | 「文字追加」を選んだときだけ、右パネルの先頭に出る。プレースホルダ「文字（空欄なら四角のみ）」と、チェック「背景を四角で隠す」（既定で入。文字が空欄なら外せない）。200 文字まで、空なら矩形のみの上書き。Enter で改行、Ctrl+Enter で確定。枠の幅を超える語は枠の中で折り返し、行数に合わせて字を小さくする（下限 4pt） |
| 14.2 | 3. 削除・枠線 | このページの編集 | `#trim-dyn .edit-row` | 削除・枠線・上書きの一覧（`data-kind` で種別）。削除の行は「戻す」、枠線・上書きの行は「削除」。1 件も無ければ「このページに編集はありません」 |
| 14.3 | 3. 削除・枠線 | 使い方 | `.howto` | 右パネル下部の箇条書き。表示中のページがスキャン画像かどうかで文言を切り替える |
| 14.4 | 3. 削除・枠線 | ページ送り | `#prev-page-3` / `#next-page-3` | 右パネル下部。「前のページ」「次のページ」は通しページで ±1（端で無効）。一致の有無は見ない |
| 14.5 | 3. 削除・枠線 | ページレール | `#pagenav-3` | 絞り込みの既定は「すべてのページ」（もう一方は「編集したページだけ」）。各行の右端に「削除 a ・ 枠線 b ・ 上書き c」（0 の項目は省略）。見出しに「全 N ページ　編集したページ n」。スキャンページも行に出す（上書きの対象になるため）。行が 1 つも出ないときは「この絞り込みに該当するページはありません」（手順 2 と共通の文言） |
| 14.5.1 | 3. 削除・枠線 | クリックでの選択 | `#trim-stage` | 「移動・編集」で要素をクリックすると、その 1 つを選ぶ。Ctrl / Shift で足す・外す（囲むときは足す）。選択枠の中のクリックは下の要素を選び直し、すき間なら保つ。ページの半分以上に描かれた要素は空白とみなす。押した点から 4px 以内の動きはクリックとみなす |
| 14.6 | 3. 削除・枠線 | 移動の選択枠 | `.move-box` | 「移動・編集」で囲んだ範囲に、描かれた大きさかモデルの箱が完全に入った要素の、描かれた大きさの外接矩形。中をドラッグで移動（プレビューはクライアントだけ、離して確定）、矢印キーで 1pt・Shift+矢印で 10pt。外の空白クリック・Esc で解除。0 件なら「範囲に完全に入る要素がありません」 |
| 14.6.1 | 3. 削除・枠線 | 拡大縮小のつまみ | `.move-box .h` | 選択枠の四隅と辺の中央の外側。四隅は対角を基準に縦横を別々に、辺は反対の辺を基準にその向きだけを伸ばす。線・罫線 1 本のときは長さの向きの 2 つだけ。線の太さは変えない。ページの端と、幅・高さそれぞれ 4pt で止まる。離して確定、Esc で取り消し |
| 14.6.2 | 3. 削除・枠線 | 拡大縮小の数値 | `#scale-w` / `#scale-h` | 「移動・編集」を選んだときだけ、右パネルの先頭に見出し「拡大縮小」で出る。今の大きさに対する幅・高さの %（10〜1000）。Enter か 2 つの欄を離れると当たり、100 へ戻る。確定前に枠・つまみ・空白を触ると捨てる。基準は選択枠の左上。2 つの欄は連動しない（同じ値を入れると形を保つ）。線・罫線 1 本のときは、太さの向きの欄を押せない。ページに収めるため丸めたときは当たった大きさをトーストで出す |
| 14.7 | 3. 削除・枠線 | 動かせないページ | `state` の `moveBlocked` | 背景画像・透明な OCR 文字層のページでは、置換した文字と追加した文字だけをクリックで選べる（直す・削除だけ。つまみは出ない）。囲むと「スキャンした画像のページでは、範囲で選択できません。…」、画像の字のクリックは「画像の中の文字は選択できません。「文字追加」で直してください。」 |
| 14.8 | 3. 削除・枠線 | 文字の欄 | `#textedit-opts` | 「移動・編集」で文字を 1 つだけ選んでいる間、「拡大縮小」の下に出る。元の文字・置換した文字・追加した文字のどれでも直せる。置換していない透明な OCR 文字は対象外。適用していない入力は、別の要素を選ぶと捨てる（空白のクリックでは選択ごと残す）。右パネルは収まらないときだけ縦にスクロール |
| 14.9 | 3. 削除・枠線 | 文言 | `#te-text`（`textarea`） | 200 文字まで。Enter で改行、Ctrl+Enter で「この箇所に適用」。空にできるのは追加した文字だけ（四角だけになる） |
| 14.9.1 | 3. 削除・枠線 | 背景を四角で隠す | `#te-box` | 文字の後ろに背景色の四角を描く。画像の字の上に描く置換では外せない。文字が空欄のときも外せない |
| 14.9.2 | 3. 削除・枠線 | 元の文字に戻す | `#te-revert` | 直した元の文字を選んでいるときだけ出る。文言・書体・大きさ・太さ・四角を戻す（位置と拡大縮小は戻さない） |
| 14.10 | 3. 削除・枠線 | フォント | `#te-family` | 見出し「フォント」。先頭「元のフォント（既定）」、続いて BIZ UDPゴシック / Noto Serif JP / MS ゴシック / MS Pゴシック / MS 明朝 / MS P明朝 / メイリオ / 游ゴシック / 游明朝 |
| 14.11 | 3. 削除・枠線 | 大きさ | `#te-size-mode` + `#te-size` | 「自動 / 指定」と数値（4〜72・0.5 刻み）+「pt」。「自動」のときは数値を押せない。自動から「指定」へ切り替えたときの初期値は表示中の大きさ |
| 14.12 | 3. 削除・枠線 | 太字 | `#te-bold`（「B」のアイコンのチェック） | 太字の無い書体（MS ゴシック・MS Pゴシック・MS 明朝・MS P明朝・游明朝）では外れて押せない。「元のフォント」では元の書体で決まる。押せないときもチェックは描く太さを映す |
| 14.13 | 3. 削除・枠線 | 適用 | `#te-apply-one` / `#te-apply-page` | 「この箇所に適用」「このページの同じ語すべてに適用」（同じ語が 2 つ以上のときだけ押せる）。欄で変えた項目だけを当て、Ctrl+Z 1 回で戻る。手順 3 の件数・手順 4 のまとめには数えない |
| 15 | 3. 削除・枠線 | 枠線色 | `#border-color` | カラーピッカー。枠線を選んでいる間は選択中の枠線の色を変える |
| 16 | 3. 削除・枠線 | 枠線幅 | `#border-width` | 0.5〜20 pt。枠線を選んでいる間は選択中の枠線の太さを変える |
| 16.1 | 3. 削除・枠線 | 枠線のオーバーレイ | `.border-box` / `.border-box.sel` | 置いた枠線を箱で重ねる。クリックで選択、本体ドラッグで移動、角ハンドルで伸縮 |
| 17 | 3. 削除・枠線 | 削除 | `#btn-deletesel` | 選択要素・選択中の上書き・選択中の枠線の削除。何も選んでいない間は `disabled` |
| 18.0 | 4. 書き出し | 書き出す形式 | `#exp-format` | 「SVG」「PDF」の切り替え（既定 SVG）。PDF を選ぶとステップ名と書き出しボタンが「PDFに書き出す」に、見出しとリード文が「PDF に書き出す」に、件数の単位が「ページ」に替わる。グレーモードでは出さない（常に SVG） |
| 18 | 4. 書き出し | 書き出す範囲 | `ボタン群（排他）` | 表示中のページのみ / 全ページ / ページを指定（SVG・PDF 共通） |
| 18.1 | 4. 書き出し（グレーモード） | ページレール | `#pagenav-4` | 各ページの候補数バッジ（採用ありは緑）。クリックでページ移動 |
| 18.2 | 4. 書き出し（グレーモード） | 図の編集キャンバス | `#fig-stage` | グレースケールのページプレビューに候補矩形を重ねる |
| 18.3 | 4. 書き出し（グレーモード） | 候補／採用矩形 | `.fig-cand` / `.fig-cand.sel` | 点線=未採用の候補（クリックで採用）、実線=採用済み（角ハンドルで伸縮、× で採用解除）。空白ドラッグで自前の矩形を追加 |
| 18.4 | 4. 書き出し（グレーモード） | 書き出す範囲 | `#exp-modes-gray` | 表示中のページの図 / 全ページの採用した図 の 2 択。「ページを指定」は無く、その案内文（`#exp-range-note`）も出さない（通常モードの 3 択 `#exp-modes` は非表示） |
| 18.5 | 4. 書き出し（グレーモード） | 採用した図の一覧 | `#fig-selist-box` / `#fig-selist` | 採用済みの図を書き出しファイル名（`<元名>_p<N>_fig<k>_gray.svg`。名前の欄を書き換えるとその名前）と pt 寸法で全ページ分列挙（`S.expMode` に関係なく常に全件）。クリックでそのページへ移動。0 件時は案内文を表示 |
| 19 | 4. 書き出し | SVGに書き出す / PDFに書き出す | `button` | SVG のファイル名は <元名>_pN.svg（グレーモードは <元名>_pN_figK_gray.svg）。2 個以上は <元名>_svg.zip（グレーモードは <元名>_gray_svg.zip。元が複数なら svg_export.zip / svg_export_gray.zip）。PDF は元の PDF 1 本につき 1 本（<元名>_抽出.pdf）、元が複数なら pdf_export.zip（グレーモードは PDF を書き出さない） |
| 19.0 | 4. 書き出し | ファイル名 | `#exp-name` / `#exp-name-suffix` | 書き出す元ファイルが 1 本のときだけ「ファイル名：」の案内の代わりに出す入力欄と、その後ろに自動で付く部分。既定は PDF が `<元名>_抽出`、SVG が 1 個なら `<元名>_pN`（グレーモードは `<元名>_pN_figK_gray`）、2 個以上なら `<元名>`。SVG 1 個は入れた名前のまま、2 個以上は ZIP と中の SVG の前半になる。書き換えた名前は、対象の元ファイル・形式・「1 個か複数か」が替わると既定値に戻す。フッターの案内は「n ページを 1 個の PDF に保存します」（元が複数なら「n 個の PDF を zip にまとめて保存します」、0 件なら「書き出すページがありません」） |
| 19.1 | 4. 書き出し | まとめ | `#export-summary`（`.sum-table`） | 3 行の表。PDF：F ファイル・全 N ページ／用語の置換：置換 a か所（p ページ）・未置換 b か所・対象外（スキャン画像）k ページ（0 の項目は省略）／削除・枠線：編集したページ n・削除 x・枠線 y・上書き z（0 件なら「編集したページはありません」） |
| 19.2 | 4. 書き出し | 注記 | `.note-line` | 「文字は文字のまま書き出します（後から検索・再編集できます）。」「使ったフォントだけを埋め込みます。」の 1 行注記 |
| 20 | トップバー | Undo/Redo | `#btn-undo` / `#btn-redo` | アイコンの右に「元に戻す」「やり直し」の文字ラベル付き。Ctrl+Z / Ctrl+Y でも同じ |
| 21 | 共通 | 通知 | `#toast`（`.toast-body` / `.toast-close`） | 失敗（`toast(msg, "error")`）は × を押すまで残り、文を選択・コピーできる（`.toast.sticky`）。知らせは 3.2 秒 + 1 文字 0.08 秒（上限 10 秒）で消える。次の通知が来たら置き換える |

# 入出力定義

| No | 区分 | 項目 | 型/形式 | 説明 |
|:--:|:--:|---|---|---|
| 1 | 入力 | PDFファイル | `バイト列` | POST /upload?name= で受領 |
| 2 | 入力 | 辞書JSON | `[{source, target, enabled, joined}]` | data/dictionary.json。NFKC正規化。joined=連結由来（旧形式キー無しは false）。`target` は改行 `\n` を含みうる（登録・読み込みの入口で `\r\n` / `\r` を `\n` に揃え、前後と連続の空行を詰める） |
| 3 | 入力 | フォント | `同梱フォント自動解決` | BIZ UDPゴシック / Noto Serif JP |
| 4 | 入力 | suggest_join | `bool（既定 false）` | クリック取り込みで折返し 2 行を連結するか |
| 5 | 入力 | 枠線色/幅 | `hex / 0.5〜20pt` | 枠線追加 |
| 6 | 入力 | 書き出す範囲 | `表示中のページのみ / 全ページ / ページを指定` | ページ選別 |
| 6.1 | 入力 | 上書きの矩形/置換語 | `{x,y,w,h}` / 200 文字まで | 手動の上書き。置換語の改行は辞書と同じく正規化する |
| 6.2 | 入力 | 移動量 | `{elIds, dx, dy}`（pt） | 範囲の移動。ページ外へ出る分はサーバでも丸める |
| 7 | 出力 | SVGファイル | `決定的SVG` | 実<text>保持・使用グリフのみWOFF2埋込 |
| 7.1 | 出力 | 複数行の置換語 | `<text>` の中に行ごとの `<tspan x y>` | 改行または自動折返しで 2 行以上になった置換語。y は行ごとの絶対値。折返し連結は行数が元以下なら下揃え・超えたら上揃え、1 行の語は箱の縦中央から下へ、上書きは枠の縦中央。1 行のときは `<tspan>` を使わない（従来出力のまま）。括弧のまとまり（中身に空白を含まないもの）は途中で折らない。折返し連結で元の行数を超えるときは字を小さくして収める（0.55 倍まで、0.05 刻み。行の間隔は元のまま）。語が割れているだけのときは縮めず、元の大きさで語の単位に折り直す（漢字の連なりとカタカナの連なりの境目は語の境目） |
| 7.2 | 出力 | PDFファイル | `PDF`（元の PDF 1 本につき 1 本、複数なら ZIP） | 描画命令から PyMuPDF で書く。文字は文字のまま、使った字だけにサブセットした書体を埋め込む（書体は同梱フォント → 処理する PC のフォントの順に選ぶ）。図だけのグレー書き出しは SVG だけ（PDF にはしない）。未置換の透明な OCR 文字は描かない |
| 8 | 出力 | PNG背景 | `ラスタ（_SCAN_RENDER_SCALE=2.0）` | スキャンページ背景 |
| 8.1 | 出力 | 上書き矩形 | `<g><rect><text>` | 不可視OCR文字の置換箇所・手動の上書き。色は画像から採色 |
| 8.2 | 出力 | 小さな塗り四角のまとめ | `<path>`（四角 1 個 = サブパス 1 個） | 重なり順が続いている同じ色の小さな四角（16 個以上。幅・高さが 0 以上 5pt 以下・線なし・不透明）を、書き出しでは 1 つの図形にまとめる。1 マスずつ別々に塗られた QR コードのセル間に白い線が出ない。同じ条件を満たす点線・網点もまとまる（見た目は変わらない）。横に続くセルを 1 本の四角で描いた QR や、セルが 5pt を超える QR は対象外。編集画面ではセルごとに選べる（プレビューには白い線が残る） |
| 9 | 設定 | config.py | `frozen exe / ソース共通` | データ置き場（既定 %LOCALAPPDATA%\PdfToSvg\data）に辞書・ログ・作業領域。`PDFTOSVG_DATA_DIR` で明示指定可 |
| 10 | 出力 | グレー書き出しファイル名 | `<元ファイル名>_p<N>_fig<k>_gray.svg` / `<元ファイル名>_gray_svg.zip` | 図だけをグレースケールで書き出すモードの命名。`k` は同ページ内の採用順（1 始まり）。カラー版の `_pN.svg` と衝突しない |

# RPC・HTTP

| No | 種別 | 名称 | 説明 |
|:--:|:--:|---|---|
| 1 | HTTP | `GET /` | 静的配信（resources/web） |
| 2 | HTTP | `POST /rpc` | JSON-RPC ディスパッチ |
| 3 | HTTP | `POST /upload` | PDF 読み込み（バイト列。辞書は適用しない。適用は再適用 RPC のみ）。ページは解析せずページ数だけ数えて応答し、解析は `parsePages` RPC で少しずつ行う。失敗の文言は日本語（ページ数の上限 2,500・大きさの上限 64 MB・壊れた PDF・想定外のエラー） |
| 4 | HTTP | `POST /quit` | 終了ビーコン |
| 5 | HTTP | `POST /ping` | ハートビート |
| 6 | RPC | `state` | ファイル一覧・ページ一覧・総ページ数と、ページごとの件数の列を返す。`matches2: [[置換済み, 未置換], ...]`、`edits3: [[削除, 枠線, 文字追加, 文字修正], ...]`、`scanned: bool[]`（ページ単位の純スキャン判定。文字要素を持たないページ）と `scannedPages`（その件数）、`moveBlocked: bool[]`（移動できないページ。背景画像または透明な OCR 文字層を持つ）、`unreadableText`（ToUnicode の無いフォントの文字を戻しきれず、化けた文字が残っているページの数。0 でなければ画面がトーストで知らせる）。ページごとの確認状態は返さない |
| 6.1 | RPC | `figureCandidates` | スチュワードシップ図の候補矩形を取得。引数 `fileIndex`, `pageInFile`。返り値 `{rects: [{x, y, w, h}]}`（0 または 1 件）。検出の想定外例外はページ単位で握って候補なしにする |
| 7 | RPC | `pageSvg` | ページSVG取得（annotate 付き）。引数に `grayscale: bool = false`, `clip: {x,y,w,h}`（省略時 null）を追加。`clip` の検査は `parse_rect_arg`（ページ内を要求） |
| 8 | RPC | `planPage` | 置換予定の算出。確認一覧の行を出現順に返し、各行に `state`（applied/pending）と `warning`（`"width_overflow"` / `"height_overflow"` / null）を含める |
| 9 | RPC | `removedList` | 削除要素一覧 |
| 10 | RPC | `dictList / dictAdd / dictDelete` | 辞書 参照 / 追加 / 削除 |
| 11 | RPC | `dictSuggest` | ページ上の文字クリックから「元の語」候補を返す（suggest_join ON なら折返し行を連結） |
| 12 | RPC | `reapplyDict / reapplyDictPage` | 辞書の全ファイル / 単一ページ再適用（連結照合は joined エントリのみ） |
| 13 | RPC | `revertDictMatch` | 指定要素の置換を 1 箇所だけ戻す（`dict_revert` から復元、`RevertDictMatchCommand`。次の再適用ではまた置換される） |
| 14 | RPC | `applyDictMatch` | 指定要素 1 件だけ辞書を当てる（1 マクロ） |
| 15 | RPC | `dictJson / dictImportJson` | 辞書JSONの文字列受け渡し（ファイル保存/読込はブラウザ側） |
| 16 | RPC | `setSuggestJoin` | クリック取り込み連結フラグ更新 |
| 17 | RPC | `applyDelete / deleteRegion / restoreElements / addBorder / borderList / updateBorder` | 削除 / 範囲削除 / 削除一覧の行ごとの戻し / 枠線の追加・一覧・変更（いずれも Undo へ push）。`deleteRegion` は `textOnly`（省略時 true）が true なら文字（`TextElement`）だけを消し、`{deleted: n}` を返す（0 件なら Undo へ積まない）。矩形を取る `deleteRegion`/`addBorder`/`updateBorder` は `parse_rect_arg` の 1 本で検査し（数値 4 つの有限性・正の寸法は常に要求）、範囲削除だけはページ外の矩形も許す（`inside_page=False`。矩形自体は成果物に残らず、重なる要素を選ぶだけのため）。枠線はページ内を要求する。太さの範囲検査は `_border_width` を `addBorder` と `updateBorder` が共有する。一覧・変更の対象は `manual_border` の印が付いた未削除の枠線だけ |
| 17.1 | RPC | `addCover` | 手動の上書きを 1 つ追加（引数 `fileIndex, pageInFile, rect, text`。不可視かつ置換済み扱いの `TextElement` を作り Undo へ push）。文字の向き（`rotation`）は矩形と重なりの面積が最大の文字要素から継ぎ、重なる文字が無ければ横書き。`rect` の検査は `parse_rect_arg`（ページ内を要求） |
| 17.2 | RPC | `coverList` | 指定ページの手動の上書き一覧を取得（引数 `fileIndex, pageInFile`。返り値 `{covers: [{elId, rect, text, coverBox}]}`） |
| 17.3 | RPC | `updateCover` | 手動の上書きの矩形/置換語を変更（引数 `fileIndex, pageInFile, elId` + 任意で `rect, text`。`UpdateCoverCommand` で Undo へ push）。`rect` の検査は `addCover` と同じ `parse_rect_arg` |
| 17.3.1 | RPC | `textFontChoices` | 文字の欄の書体の選択肢（引数なし。返り値 `{fonts: [{family, label, bold}]}`。先頭は「元のフォント（既定）」で `family: null`。`bold` は太字を選べるか） |
| 17.3.2 | RPC | `editableText` | 編集欄に出す今の値（引数 `fileIndex, pageInFile, elId`。返り値 `{elId, text, family, size, bold, origBold, origBoldAllowed, sameCount, coverBox, coverBoxLocked, canRevert}`。null は「元のフォント」「自動」）。消した文字と、置換していない透明な OCR 文字は拒否 |
| 17.3.3 | RPC | `editText` | 文字の文言・書体・大きさ・太字・背景の四角を変える（引数 `fileIndex, pageInFile, elId, scope, changes`。`scope` は `"one"` / `"page"`（このページの同じ語すべて）、`changes` は変える項目だけの `{text?, family?, size?, bold?, coverBox?}` で null は「元のフォント」「自動」へ戻す。`EditTextCommand` 1 本で Undo へ push し、`{count}` を返す）。大きさは 4〜72、太字の無い書体への `bold: true`・追加した文字以外を空にする指定・文字も四角も無くなる指定・画像の字の上に描く置換から四角を外す指定は拒否 |
| 17.3.4 | RPC | `revertText` | 直した元の文字を元の文言と書体へ戻す（引数 `fileIndex, pageInFile, elId`。Undo 可）。それ以外の文字は拒否 |
| 17.3.5 | RPC | `editedList` | 直した元の文字の一覧（引数 `fileIndex, pageInFile`。返り値 `{edited: [{elId, text, original, joined}]}`。`joined` は行をつないだ文字か） |
| 17.4 | RPC | `selectRegion` | 矩形に完全に入る live 要素を返す（読み取りのみ。引数 `fileIndex, pageInFile, rect, drawnIds?`。`drawnIds` は画面に描かれた大きさで範囲に入った要素の id で、箱が入らなくても選ぶ。返り値 `{elIds, bbox, reflow}`、0 件なら `bbox` は null。`reflow` は左右の辺で行を分け直せる選択か）。`rect` はページ外へはみ出してよい。`drawnIds` が 1 つ以上あれば `rect` を省ける |
| 17.5 | RPC | `moveElements` | 選んだ要素を平行移動（引数 `fileIndex, pageInFile, elIds, dx, dy`。`MoveCommand` で Undo へ push）。id がそのページの live 要素か・移動量が有限の数かを検査し、ページ外へ出ない量に丸めて実際の量 `{dx, dy}` を返す。`moveBlocked` のページでは拒否 |
| 17.5.1 | RPC | `scaleElements` | 選んだ要素を点 (`ox`, `oy`) を基準に拡大縮小（引数 `fileIndex, pageInFile, elIds, ox, oy, sx, sy`。`ScaleCommand` で Undo へ push）。ページに収まり小さくなりすぎない比へ丸め、`{sx, sy, bbox}`（実際の比と動いた後の箱の和）を返す。変化が無ければ `{sx: 1, sy: 1}` で何も積まない。0 以下・有限でない比、`moveBlocked` のページは拒否 |
| 17.5.2 | RPC | `reflowText` | 折り返した文字の箱を横 `x0`〜`x1` に引き直し、字を伸ばさずに行を分け直す（引数 `fileIndex, pageInFile, elIds, x0, x1`。`ReflowCommand` で Undo へ push）。元の文字の続き行を 2 つ以上選んでいれば 1 つにつなぐ。返り値 `{elIds, bbox, reflow}`。分け直せない選択・`moveBlocked` のページ・有限でない値は拒否 |
| 17.6 | RPC | `copyElements / cutElements / clearClipboard` | 選んだ要素を置き場（セッションに 1 件）へ入れる / 空にする（引数は `moveElements` から `dx, dy` を除いたもの。`moveElements` と同じ検査）。コピーはその時点の写しを持ち、切り取りは要素を動かさず貼るまで元のページに残す。`state` の `clipboard` に種類・位置・id を載せる。同じ PDF の中だけで、ファイルを外すと消える |
| 17.7 | RPC | `pasteElements` | 置き場の要素を指定ページへ貼る（引数 `fileIndex, pageInFile`。`TransferCommand` / `PasteCopyCommand` で 1 回の Undo）。切り取りは別ページへ移して置き場を空にし、同じページでは何もせず置き場だけ空にする。コピーは別ページへは同座標、同じページへは右下へ 10pt ずらし、ページの中へ寄せる（何回でも貼れる）。別の PDF・`moveBlocked` のページ・要素数の上限では拒否 |
| 18 | RPC | `undo / redo` | 操作の取消 / やり直し（触ったページを `pages` で返す。表示中でないページの操作なら画面はページを移さず知らせるだけ） |
| 19 | RPC | `exportSvg` | 範囲指定で SVG 書き出し。省略できる `name` と `nameAs`（`file` = その名前のまま / `prefix` = 元名の代わり）で名前を決める。引数に `grayscale`, `clip`, `figIndex: int = 1` を追加。`clip` があれば `_fig<k>`、`grayscale` が真なら `_gray` を独立して付け加える（`<stem>_p<N>[_fig<k>][_gray].svg`）。UI のグレーモードは常に両方を送るため成果物は `<stem>_p<N>_fig<k>_gray.svg` |
| 20 | RPC | `zipEntries` | 複数 SVG を ZIP 1 本にまとめて base64 で返す。省略できる `name`（と `grayscale`）を渡すと、整えた ZIP のファイル名も返す |
| 21 | RPC | `removeFile` | 選択ファイルを一覧から除去 |
| 22 | RPC | `exportPdfBegin / exportPdfAdd / exportPdfEnd / exportPdfAbort` | PDF 書き出し。開始（`grayscale`。前の仕事を捨て `jobId` を返す）→ 元ファイルごとのページ追加（`fileIndex, items, last, name`。1 回 1〜200 件、1 本 2,500 ページまで。画面は 20 ページずつ送る）→ 完了（1 本なら PDF、複数なら ZIP を base64 で返す）。PDF はサーバの一時フォルダ（`config.run_tmp_dir()` の下）に置き、ブラウザから送り返させない。途中の失敗は `exportPdfAbort` で捨てる。仕事はセッションに 1 本で、ファイルを外す・アップロード・終了でも捨てる |

# テスト仕様

| No | テスト | テスト観点 | 期待結果 | 結果 |
|:--:|---|---|---|:--:|
| 1 | `test_pipeline.py` | 抽出→辞書→SVG・ペイント順序・textLength | E2E が一致 | 未 |
| 2 | `test_web_rpc.py` | RPC の状態変更（削除/編集/Undo・FakeUndo） | 状態遷移が正しい | 未 |
| 3 | `test_fonts.py` | フォント名マッピング・ウェイト・幅オーバーフロー | フォント解決が正しい | 未 |
| 4 | `test_undo_stack.py` | マクロ化Undo（複数コマンド1ステップ） | Undo が一括で戻る | 未 |
| 5 | `test_wrap_header.py` | 折返しセルの畳み込み（複数行→1行。連結は joined エントリのみ。行数が元以下なら下揃え・超えたら上揃え + 元の行揃え踏襲） | セルが1行化、置換語の行数に応じて据え方が切り替わる | 未 |
| 6 | `test_normalize.py` | NFKC 正規化（全角/半角差吸収） | 正規化が一致 | 未 |
| 7 | `test_store_matcher.py` | 辞書ストア照合ロジック | マッチングが正しい | 未 |
| 8 | `test_seqno_match.py` | ペイント順序と抽出要素の対応付け | 順序対応が正しい | 未 |
| 9 | `test_font_weight.py` | ウェイト保持とCSS出力 | Light/Regular/Bold保持 | 未 |
| 10 | `test_scan_ocr.py` | スキャン判定・ラスタ化 | スキャン処理が正しい | 未 |
| 11 | `test_shell_rpc.py` | RPC ディスパッチのJSON化可能性 | JSON化できる | 未 |
| 12 | `test_figure_detect.py` | スチュワードシップ図の文字アンカー検出（見出し・ラベル数・背景/帯の除外・不動点ループの停止） | 合成ページで矩形検出が正しい | 未 |
| 13 | `test_grayscale.py` | 色hex・色名・alpha・`none`/`currentColor`のグレー化、画像RGB→L/RGBA→LA、巨大画素・壊れたバイトは原本、`lru_cache` | Pillowの`convert("L")`と一致 | 未 |
| 14 | `test_export_clip.py` | `clip`のviewBox/width/height、交差外要素の除外、`<clipPath>`、`grayscale=True`でカラーhexが残らないこと、既定OFFのバイト一致、画像の`clip_d`の`<defs>`集約・同一形状の重複排除・`annotate`との併存・ページclipとの組合せ | クロップ・グレー化出力が正しい | 未 |
| 15 | `test_pdftosvg_app_flow_e2e.py::test_gray_figure_flow` | チェックON→手順4直行→候補が採用済み→書き出しファイル名に`_fig1_gray`が付く（E2E） | 一連の動線が通る | 未 |
| 16 | `test_image_clip.py` | クリップ下で描かれた画像に`clip_d`が入る、SVGに`<clipPath>`と`clip-path`が出る、クリップ無しの画像は`clip_d`が空、items が矩形1個だけのclipは索引へ入れない | 切り抜き形状が再現される | 未 |
| 17 | `test_ocr_layer.py` | 不可視span への`invisible`付与、未置換の書き出し省略/編集画面の透明描画、置換済みの`<g><rect><text>`と採色（帯色・単色領域の黒白倒し）、グレー化での灰色化、`MAX_GRAY_IMAGE_PIXELS`超過時の白フォールバックと`ExportReport.cover_fallback`、不可視文字を持たないPDFのバイト一致、書き出さない不可視文字をフォント埋込対象から除外、スキャン背景からの採色 | 不可視OCR文字層の検出・隠し描画が正しい | 未 |
| 18 | `test_cover.py` | 量子化16階調での最頻色/次点色の決定性、代表色は箱の平均値、`_MIN_CONTRAST`未満での黒/白への倒し、bboxの画像範囲へのクランプ、`MAX_GRAY_IMAGE_PIXELS`超過・壊れた画像の`None`化 | `cover.py`の採色ロジックが正しい | 未 |
| 19 | `test_pdftosvg_app_flow_e2e.py::test_ocr_layer_upload_notifies` | 画像+不可視OCR文字層のPDFアップロード時のトースト通知（E2E） | 検出ページ数が通知される | 未 |
| 20 | `test_pdftosvg_app_flow_e2e.py::test_manual_cover_tool_places_cover` ほか | 「文字追加」ツールでのドラッグ配置、角ハンドルでの伸縮、置換語の変更（選択中の編集が次の上書きへ漏れないこと含む）、Undoでの巻き戻し（E2E） | 手動の上書きの配置・編集が正しく反映される | 未 |
| 21 | `test_ocr_layer.py::test_grayscale_cover_matches_the_grayscaled_image` ほか | グレー書き出しの上書き矩形の色が、書き出しに乗るグレー化後の画像から採った色と一致する（元のカラー画像から採らない）、カラー書き出しの採色は従来どおり元画像から採ったまま変わらない（`test_color_cover_is_unchanged_by_the_grayscale_fix`） | 採色元と書き出し画像の色が一致 | 未 |
| 22 | `test_cover.py::test_transparent_pixels_composite_onto_white` ほか | 透過を持つ画像（RGBA等）はRGB化の前に白へ合成してから採色する（透明画素が黒い当て板にならない） | 透明部分は白として採る | 未 |
| 23 | `test_web_rpc.py::test_update_cover_rejects_a_deleted_cover` | 削除済みの上書き要素に対する`updateCover`が例外で拒否される | 削除済み要素を書き換えない | 未 |
| 24 | `test_pdftosvg_geometry_js.py` | `figure.js`から`geometry.js`へ移した矩形ヘルパ（`copyRect`/`clampToPage`/`MIN_SIZE_PT`/`pageSizeOf`）の単体 | 移動後も挙動が変わらない | 未 |
| 25 | `test_cover.py::test_grayscale_output_is_la_and_composites_to_white` ほか | グレー化後の`LA`画像・透過付きパレット画像（`P`+`transparency`）も白へ合成すること（透明を持つかの判定は`grayscale.has_alpha_channel`を`cover.decode_image`と共有し、二重実装を持たない） | 他形式の透明も白へ合成される | 未 |
| 26 | `test_ocr_layer.py::test_degraded_seqno_index_leaves_text_visible` | seqno索引が候補数上限で照合を諦めた（`degraded`）ページで、文字に不可視判定を与えないこと | 索引degrade時も文字が可視のまま抽出される | 未 |
| 27 | `test_pdftosvg_geometry_js.py::test_resizebycorner_*` ほか、`test_pdftosvg_app_flow_e2e.py::test_gray_figure_flow` | 角ハンドルの伸縮計算`resizeByCorner`（掴んだ角の移動・反対角の固定・反対辺を越えた入替・`MIN_SIZE_PT`未満へのクランプ）とハンドルのマークアップ`CORNER_HANDLES_HTML`の単体、手順4での伸縮操作が実際に矩形の幅・高さへ反映されること（E2E） | 伸縮計算が正しく、画面上の伸縮にも反映される | 未 |
| 28 | `test_pdftosvg_geometry_js.py::test_rectfromdrag_*` | ドラッグの2点からページ内の矩形を作る`rectFromDrag`（ページ外へのはみ出しをページ内へ収める・引く向きの正規化・`MIN_SIZE_PT`未満の誤クリック拒否・収めた結果が`MIN_SIZE_PT`未満になる場合も拒否） | 手順3・4が共有する矩形確定ロジックが正しい | 未 |
| 29 | `test_web_rpc.py::test_rect_arg_rejects_non_finite_values` ほか | 矩形検査の一本化`parse_rect_arg`（非有限値は`deleteRegion`/`addBorder`のどちらからでも拒否、範囲削除はページ外の矩形も許容、枠線は同じ矩形をページ外として拒否） | 矩形検査がRPC全体で揃っている | 未 |
| 30 | `test_resource_limits.py::test_raster_and_gray_pixel_caps_stay_equal` | `pdf_engine`（PyMuPDF の import 隔離のため複製）と`grayscale`が持つラスタ化の画素上限`MAX_RASTER_PIXELS`/`MAX_GRAY_IMAGE_PIXELS`の等値 | 対で保守する定数がずれていない | 未 |
| 31 | `test_pdftosvg_app_flow_e2e.py::test_manual_cover_drag_past_the_page_edge_still_places_a_cover` | ページの端をまたいでドラッグしても上書きが置かれること（`rectFromDrag`のページ内クランプが効く）（E2E） | ページ外へ引いても上書きが成立する | 未 |
| 32 | `test_pdftosvg_app_flow_e2e.py::test_manual_cover_delete_button_removes_cover_selected_with_cover_tool` ほか、`test_pdftosvg_state_js.py::test_transition_resetphaseui_*` ほか | 上書きツールのまま選んだ上書きを削除ボタンで消せること、ツール切替で要素の選択が解けること、手順を戻っても表示中のページが保たれツール・選択が既定へ戻ること（戻るボタンの4→3・3→2、ステップバーの4→3。2ページのPDFを使う）（E2E）と、`resetPhaseUi`の単体 | 手順を行き来したあとも上書きを削除でき、見ていたページへ戻れる | 未 |
| 33 | `test_web_rpc.py::test_border_list_returns_manual_borders_only` ほか | 枠線の一覧・変更 RPC（印の付いた未削除の枠線だけを返す、位置・色・太さの変更と Undo、太さだけの変更、無変更の呼び出し・削除済み要素・PDF 由来要素・ページ外の矩形・範囲外の太さの拒否） | 置いた枠線だけを後から安全に編集できる | 未 |
| 34 | `test_pdftosvg_app_flow_e2e.py::test_border_overlay_resize_and_width_change` ほか | 枠線オーバーレイの伸縮・選択して太さ変更・Undo、選択中の編集が次に置く枠線へ漏れないこと、枠線ツールのまま選んだ枠線を削除ボタンで消せること（E2E） | 枠線の後編集が画面で成立する | 未 |
| 35 | `test_pdftosvg_app_flow_e2e.py::test_element_click_selection_works_while_a_tool_is_active` ほか、`test_pdftosvg_state_js.py::test_transition_resetphaseui_*` | 選択タブ廃止後もどのツール中でもクリックで要素を選んで削除できること、押下中のタブの再クリックで無選択へ戻ること、何も選んでいない間は削除ボタンが `disabled` であること（E2E）と、`resetPhaseUi` がツールを無選択へ戻す単体 | 選択タブが無くても削除の導線が成立する | 未 |
| 36 | `test_pdftosvg_app_flow_e2e.py::test_undo_after_typing_a_word_then_placing_a_cover_undoes_the_cover` ほか | 入力欄に値を打ってから範囲を引いて置き、そのまま Ctrl+Z で戻ること（上書き・枠線それぞれ）。範囲を引いた時点で入力欄のフォーカスが外れ、Ctrl+Z がアプリの Undo に届く（E2E）。ジッター E2E にも Ctrl+Z 時点でフォーカスが無いことの明示的な確認を足し、実行順への依存を断つ | 値を打った直後の Ctrl+Z がアプリの Undo として効く | 未 |
| 37 | `test_pdftosvg_rect_overlay_js.py::test_draw_discards_a_stale_list_that_arrives_after_a_newer_one` | `rect-overlay.js` の `draw()` が同じページで 2 回重なり、先に出した一覧 RPC の応答が後から届いても、古い一覧で箱を作り直さないこと（`ui.rpc` を外から resolve できる Promise に差し替えて届く順を制御。実ブラウザ単体） | 追い越された古い応答が箱を重複させない | 未 |
| 38 | `test_e2e_server.py::test_port_zero_writes_the_actual_port_to_the_file_and_serves_there` ほか | E2E 用サーバをポート 0 で起動すると OS が選んだ実ポートがファイルに書かれそこで応答すること、2 本同時起動で別ポートになること、子が起動前に死んだら `wait_for_port_file` が待ち続けず `RuntimeError` になること（Edge 不使用の単体） | E2E が並走しても混線しない | 未 |
| 39 | `test_pdftosvg_app_flow_e2e.py::test_click_after_offpage_drag_and_overlay_select_selects_in_one_click`、`test_pdftosvg_rect_overlay_js.py` の `ro` fixture の teardown | ページ外へはみ出すドラッグで枠線を置いた直後にその箱をクリックして選んでも `S.dragMoved` が消費されずに残らないこと（`window.__state` で直接確認）、続けて要素をクリックすれば1回で選べること（E2E）。`rect-overlay.js` 単体テストは `isActive` を `opts` で渡すだけで `S` を触らないため、teardown は共有の `edge_page` を汚さないよう `host` と `window.__ro` を消すだけでよい | オーバーレイの mousedown 経由でもクリック握り潰しが再発しない、テストの実行順に依存しない | 未 |
| 40 | `test_pdftosvg_app_flow_e2e.py::test_border_width_outside_the_html_range_is_rejected_and_the_input_is_restored` | 入力欄の `max` を越える太さを確定すると、JS が HTML の `min`/`max` を読んで弾き、入力欄を直前の妥当な値へ戻すこと（E2E） | 範囲外の太さがサーバへ届かず入力欄に残らない | 未 |
| 41 | `test_pdftosvg_rect_overlay_js.py::test_draw_syncs_the_delete_button_even_when_the_svg_is_missing` / `::test_draw_does_nothing_but_clear_when_not_active`、`test_pdftosvg_app_flow_e2e.py::test_delete_button_is_enabled_by_a_border_selection_and_disabled_right_after_deleting` / `::test_deleting_a_selected_border_restores_the_width_input_to_the_next_value` | `draw()` の早期 return でも押下可否を同期すること、`isActive()` が false なら RPC を呼ばず選択だけ解くこと（実ブラウザ単体）、削除直後に一覧の再取得を待たずボタンが無効に戻ること（E2E）、削除ボタンが選択を `clearSel` 経由で解き、入力欄が「次に置く値」へ戻ること（E2E） | 押下可否の同期に穴が無く、`rect-overlay.js` が `S` に依存しない | 未 |
| 42 | `test_web_rpc.py::test_state_counts_pending_candidates_and_reverted_matches` / `::test_state_counts_removed_borders_and_covers_per_page` / `::test_state_marks_scanned_pages_as_not_replaceable`、`test_pdftosvg_state_js.py::test_railpages_*` / `::test_nextmatched_*` / `::test_skipsphase2_only_when_every_page_is_scanned` / `::test_export_modes_are_page_all_spec_only` ほか | `state` が `matches2`（未適用の候補と戻した箇所を未置換として数える）・`edits3`（削除 / 枠線 / 上書きをページごとに数える）・`scanned` 列と件数を返すこと、レールの絞り込みの既定（手順 2 は「辞書に一致したページだけ」・手順 3 は「すべてのページ」）とスキャンページの除外、「次の一致ページ」の巡回、全ページがスキャンのときだけ `phaseAfterLoad()=3` / `phaseBeforeTrim()=1` / `stepAllowed(2)=false` になること、`landOnPhase2` が対象ページへ寄せること、書き出しモードが `page` / `all` / `spec` の 3 つだけであること | ページごとの確認を持たずに件数から画面を組み立てられ、手順 2 の省略が状態機械で閉じる | 未 |
| 43 | `test_pdftosvg_app_flow_e2e.py::test_all_scanned_pdf_shows_banner_and_skips_step2_without_a_dialog` / `::test_mixed_scanned_and_vector_pdfs_hide_scanned_rows_without_a_dialog` | 全ページ純スキャンなら手順 1 に常設バナーとファイルカードのバッジが出て、モーダルは出ず、「次へ」で止まらずに手順 3 へ進み、ステップバーの 2 が消え、手順 3 の「戻る」が手順 1 へ戻り、手順 4 のまとめに「対象外」が出ること。混在なら手順 2 へ進み、レールにスキャン行が無く表示ページがベクター側になること（E2E） | スキャン画像だけの PDF で手順 2 に迷い込まず、案内が常に画面に出ている | 未 |
| 44 | `test_pdftosvg_page_jump_js.py`、`test_pdftosvg_app_flow_e2e.py::test_page_jump_moves_by_number_and_arrows_including_pages_hidden_from_the_rail` / `::test_page_jump_file_select_resets_number_and_arrows_cross_files` | `resolveJump` がファイル内のページ番号を通し index へ変換し、範囲外は 1〜ページ数へ丸め、数字でない値は 1 とみなし、未知のファイルは -1 を返すこと（実ブラウザ単体）。実画面で番号入力・「移動」・前後ボタンによりページが変わり、レールの絞り込みに出ていないページへも移れること、ファイル選択を変えると番号と上限だけが戻り「移動」で確定すること、前後ボタンがファイルの境をまたぐこと（E2E） | レールに出ないページへも確実にたどり着ける | 未 |
| 45 | `test_export_rect_merge.py` | 書き出し（`annotate=False`）で、z 順に途切れず続く各辺 5pt 以下・線なし・不透明な同色の塗り矩形が 16 個以上あれば 1 本の `<path>` になること。15 個以下（書き出し範囲外のセルは数えず、範囲外の要素が間に挟まっても途切れない）・幅または高さが 5pt 超・負の幅/高さ・線あり・半透明（`#rgba` / `#rrggbbaa`、前後の空白付きを含む）・色違い・大きな矩形や文字（不可視 OCR 文字を含む）が挟まる場合はまとめないこと、色が切り替わると並びごとに `<path>` を z 順に出すこと、`annotate=True` はセルごとの `<rect data-el>` のまま、グレー化・切り出し・削除済みセルとの組み合わせ、1 セルずつ描いた QR 風 PDF（`qr_cells_pdf`）の抽出から書き出しまで | 1 セル 1 四角・各辺 5pt 以下の QR のセル間に白い格子線が出ず、条件を満たさない図形（帯・棒グラフ・表の罫線など）は個別の図形のまま | 未 |
| 46 | `test_resource_limits.py::test_listen_backlog_holds_a_full_burst_while_accept_is_behind` | accept していない間に同時接続の上限（`_MAX_CONNECTIONS` = 32）本を張っても、listen の待ち行列で 1 本も拒否されないこと | 負荷で accept が遅れても Edge の静的資産の同時取得が落ちず、画面が白いまま起動しない事態にならない | 未 |
| 47 | `test_resource_limits.py`（クライアントに先に閉じさせる） | 応答後にサーバから閉じずクライアントの FIN を待つ（期限は接続単位で 2 秒、少しずつ送っても延びない）、閉じない相手は期限で閉じて枠を返す、大きな要求の直後に同じ接続元ポートで接続し直しても無視されない（`test_resource_limits.py::test_server_lets_the_client_close_first` ほか 3 本） | アップロード直後の要求が 1 秒で失敗しない | 未 |
| 48 | `test_text_wrap.py` | 改行の正規化（`\r\n`・前後と連続の空行）、和文の 1 文字単位の折返しと行頭・行末の禁則、欧文の空白での折返しと長い語の文字単位の折返し、許容倍率（1.05 倍）の内側の語を折らないこと、警告の種類（高さ優先・行数が元と同じなら高さ超過にしない・1 行の語の改行は高さ超過） | 書き出しと警告が同じ行分けで判定される | 未 |
| 49 | `test_wrap_header.py::test_wrapped_target_with_newline_renders_tspans_bottom_aligned` ほか | 折返し連結の置換で行情報（行間・1 行目のベースライン・行数）を記録すること、改行を含む置換語を `<tspan>` で描くこと（k ≤ n は下揃え、k > n は上揃え）、幅を超える連結の自動折返し、1 行の語の改行、改行を含まない長い 1 行の語の出力が変わらないこと、上書きの 2 行が枠の縦中央に並ぶこと | 行数に応じた据え方で描かれ、改行の無い置換は従来出力のまま | 未 |
| 50 | `test_web_rpc.py::test_plan_page_warning_kind_for_applied_and_pending` ほか | `planPage` の `warning` が置換済み・未適用の両方で種類の文字列になること、行数が元と同じなら高さ超過にしないこと、1 行の語の改行は高さ超過、`_apply_plans` 経由で行情報が記録されること、辞書登録・上書き・JSON 読み込みで改行が正規化されること（`test_store_matcher.py::test_import_json_normalizes_target_newlines` を含む） | 枠超過の種類が正しく返り、改行が 1 種に揃う | 未 |
| 51 | `test_web_rpc.py::test_cover_font_size_halves_for_two_lines` ほか、`test_cover.py::test_cover_rect_grows_to_cover_all_lines` | 上書きの字の大きさ（1 行は従来どおり高さ × 0.7、2 行で半分、下限 4pt、改行の段数が行数の下限）、語だけを変えても字の大きさを計算し直すこと、背景矩形が描く行の範囲まで広がること | 上書きの語が枠の中に収まり、元の字が透けない | 未 |
| 52 | `test_dict_revert.py::test_replace_command_records_and_undoes_line_info` ほか | `ReplaceTextCommand` が行情報を書いて Undo で戻すこと、「戻す」で行情報が消えること、折返し置換のあとの単独行の置換でも行情報が保たれること | 行情報が置換・Undo・戻しと整合する | 未 |
| 53 | `test_geometry_ops.py` | `map_path_d` が M/L/C/H/V/Z の数値を平行移動し、矩形形・0・負の移動量も扱い、相対座標・円弧のコマンドを拒否すること | path と画像のクリップ形状を正しく動かせる | 未 |
| 54 | `test_move_command.py` | `MoveCommand` が型ごとの座標を平行移動し、z を前後関係を保ったまま最前面へ付け直し、Undo で座標と z を戻すこと、移動後の「戻す」が動いた先に残ること、動かせない path では何も変えず例外になること | 移動が Undo 可能で、他の機能と整合する | 未 |
| 55 | `test_web_rpc.py::test_select_region_only_fully_inside` ほか | `selectRegion` が完全に入る要素だけを返すこと、`moveElements` のページ内への丸め・OCR 文字層のページでの拒否・他ページの id と数でない値の拒否・Undo、`state` の `moveBlocked`、折返し置換→移動→Undo ですべて戻ること | 移動の RPC がクライアントを信用せずに安全に動く | 未 |
| 56 | `test_pdftosvg_move_js.py` | `clampDelta` がページの四辺で移動量を止めること、矢印キーの移動量（1pt / Shift で 10pt、矢印以外は null）と定数（実ブラウザ単体） | プレビューの位置が確定後の位置とそろう | 未 |
| 57 | `test_pdftosvg_app_flow_e2e.py::test_move_tool_drag_moves_and_undo_restores` ほか | 移動ツールのドラッグでの移動と Undo、矢印キーの 1pt / 10pt、↓キー、OCR 文字層のページでボタンが押せないこと、要素の無い範囲でのトーストと Esc での解除、ドラッグ中の Esc でプレビューが戻ること（E2E） | 移動ツールが画面で成立する | 未 |
| 58 | `test_pdftosvg_app_flow_e2e.py::test_dict_target_textarea_enter_newline_ctrl_enter_adds` ほか | 置換後の欄で Enter が改行・Ctrl+Enter が追加になること、欄の高さが 2〜4 行に収まること、確認一覧に `↵` の印が出ること、辞書を 30 件登録しても一覧をホイールで最後の行まで見られること（E2E） | 改行の入力と辞書一覧のスクロールが画面で成立する | 未 |
| 59 | `test_pdftosvg_app_flow_e2e.py::test_error_toast_stays_until_closed` ほか | 失敗の通知が × を押すまで残ること、知らせの通知が時間で消えること、知らせが残っていた失敗の通知を置き換えること（E2E） | 失敗の理由を読み切れる | 未 |
| 60 | `test_resource_limits.py::test_page_limit_message_is_japanese` ほか | ページ数の上限・大きすぎるアップロード・壊れた PDF・大きすぎる RPC・RPC の想定外の例外で、日本語の文言が返ること（想定外の例外は原文がログに残ること）。`test_web_rpc.py::test_rect_arg_errors_are_japanese` ほかが引数検査の文言を見る | 画面に英語のメッセージが出ない | 未 |
| 61 | `test_lazy_pdf.py` | 開くときにページを解析せずページ数だけを数えること、1 ページずつの解析が全ページまとめた解析と同じ結果になること、ページ数の上限 2,500 と壊れた PDF の拒否、予算の戻し、閉じる処理を 2 回呼んでも安全なこと | 大きな PDF をすぐ開ける | 未 |
| 62 | `test_parse_pages_rpc.py` | アップロードと `state` が解析しないこと、表示・書き出し・再適用が未解析のページを先に解析すること、`parsePages` の順序・件数・応答の項目・件数と時間の上限・`fileId` での指し方、1 ページの解析失敗で止まらないこと、ファイルを外す・全ページを解析し終える・終了時に PDF を閉じること | 裏の解析が取りこぼしなく進み、開いた PDF を手放す | 未 |
| 63 | `test_state_match_cache.py` | 辞書の一致数の覚え置きが編集のたびに数え直しと一致すること、2 回目の `state` で数え直さないこと、辞書を変えると数え直すこと、指紋が文字の横位置の変化を拾うこと | 大きな PDF でも件数が正しく、画面の応答が遅くならない | 未 |
| 64 | `test_pdftosvg_lazy_load_e2e.py` | 300 ページの PDF がすぐ開いて裏で解析されること、全ページの書き出しが解析を待つこと、解析中のファイルの削除、表示のついでに解析されたページで進み具合が止まらないこと、解析中と解析の終わりに編集中のページを作り直さないこと、解析待ちを重ねたときの待ち画面（E2E） | 解析中も画面の操作が切れない | 未 |
| 65 | `test_pdftosvg_state_js.py::test_apply_parsed_places_pages_by_file_id` ほか | `parsePages` の応答を `fileId` で探したファイルの位置へ書き込むこと、知らないファイルの応答は無視すること、表示のついでに解析されたページを `state` から写すこと（実ブラウザ単体） | ファイルの削除と解析が行き違っても件数の位置がずれない | 未 |
| 66 | `test_build_bundle_guard.py` | exe の `_internal` に onnxruntime・numpy・pymupdf4llm・pymupdf_layout、PyMuPDF のデータ（`layout`・`mupdf-devel`）があるとき、PYZ に pymupdf4llm・pymupdf.layout があるとき、PYZ の一覧が無い・読めないときにビルドを失敗にすること | 配布物に使わない依存とデータが入らない | 未 |
| 67 | `test_paste_command.py` | `TransferCommand` が別ページへ要素を移し Undo で元の添字へ戻すこと、折返し置換の後続行と「戻す」の復元元も移ること、`clone_for_paste` が新しい id を振り `dict_revert` を持たせず手動の上書きも複製すること、`PasteCopyCommand` の Undo、`fit_move` がページの中へ寄せ、ページより大きいときは左上へ置くこと | ページを跨ぐ貼り付けが Undo 可能で、元の要素と整合する | 未 |
| 68 | `test_web_rpc.py::test_cut_paste_moves_to_other_page_and_clears` ほか、`test_pdftosvg_app_flow_e2e.py::test_move_tool_cut_paste_to_next_page_and_undo` ほか | 切り取り・コピー・貼り付けの RPC（別ページへの移動と同じページでの何もしない貼り付け、コピーの 10pt のずれ・同座標・ページの中への寄せ、写しが後の編集に影響されないこと、拒否の各場合、予算の消費、ファイルを外したあとの置き場）と、移動ツールでの切り取り→貼り付け→Undo、切り取りの印と Esc、「貼り付け」ボタンの可否（E2E） | 範囲をページを跨いで移す・複製する操作が画面で成立する | 未 |
| 69 | `test_page_rotation.py` | `/Rotate` が 0・90・180・270 のページの抽出で、文字・図形の箱が表示上のページ内に収まり、線の端点・矩形・パスの点もページ内かつ箱の内へ写ること、中身を逆に回した文字が `rotation` 0・回していない文字が表示上の向きになること、描画順の照合が保たれること、CropBox の原点がずれたページで線と塗り矩形が実装と別に求めた座標へ写ること、`local_box` の縦横の入れ替え、向きのある文字が折返し連結・見出しにならないこと（横書きの 2 行の間に挟まっても横書きの連結を妨げず、走査の上限にも数えない）、上書きが継ぐ向きの選び方（削除済みと手動の上書きは数えない・重なりの面積が最大の文字・同じ面積ならページの並びで先の文字）、指紋が `rotation` を拾うこと | 回転ページの文字・図形が正しい位置と向きで描かれ、辞書の照合も崩れない | 未 |
| 70 | `test_export_rotation.py` | 向きのある文字の書き出し（未編集は原点中心の `rotate` と進む向きの長さの `textLength`、置換後は bbox 中心の `rotate` と回転前の箱での組み方、複数行の上書きと背景矩形の広がり、全角約物の寄せ先、候補の幅の警告が回転前の箱で測られること）、横書きの文字の出力が変わらないこと | 縦の軸ラベルや回転ページの文字が細く潰れず、置換しても向きが保たれる | 未 |
| 71 | `test_image_orient.py` | 回転ページ（90・180・270）のスキャン画像の `orient`、`<image>` の `transform` と外側の `<g>` のクリップ、覆い隠しの色が向きを戻して採られること（90・180・270 の各ページ）、回転ページに重ねた OCR 文字層が正しい向きに見えること、既定の向きの画像の出力が変わらないこと | 回転ページのスキャン画像が正しい向きで描かれ、上書きの背景色が隠す場所の色になる | 未 |
| 72 | `test_pdftosvg_rotation_e2e.py`、`test_web_rpc.py::test_add_cover_inherits_rotation` ほか | 回転ページの文字が潰れずに描かれること、縦の軸ラベルへの辞書置換と上書きが同じ向きで描かれ、変更一覧の番号マーカーが表示上の左上（回す前の箱を `rotate` 属性どおりに回した箱の左上）に付き、`getScreenCTM` が null のときも回す前の箱の左上に描かれること、移動後の `rotate` の中心が新しい原点と一致すること（E2E）。上書きが下の文字の向きを継ぎ、下に文字が無ければ横書き、`updateCover` でも向きを保つこと | 向きのある文字を画面で置換・上書き・移動できる | 未 |
| 73 | `test_sys_fonts.py` | 埋め込みフォント・システムのフォントから GID → 文字・送り幅の表を作ること（PostScript 名での照合、置き場が無いときの空の一覧、1 つの GID に複数の文字があるときは印字可能な ASCII を優先し使えない文字（サロゲート・非文字を含む）を除くこと、cmap の無いフォント、1000 単位の送り幅、壊れたバイト列、cmap の件数の上限と範囲の広い副表・多数重ねた副表を展開させないこと、記号フォントの文字コード、`.ttc` の中のフォントを名前で引くこと）、31 文字で切られた名前を前方一致で引き、指す先が 2 つ以上なら引かないこと、輪郭の一致と、部品を繰り返し参照する字形を上限で止めること | 端末のフォントと信頼できない埋め込みフォントから、上限の内で正しい表が作れる | 未 |
| 74 | `test_tounicode_repair.py`、`test_web_rpc.py::test_state_counts_unreadable_text` | ToUnicode の無い Type0 フォントの文字を、埋め込みの cmap・システムの同名フォントから戻すこと、幅が合わない・幅の種類が少なく輪郭も合わないときは戻さず印を立てること、輪郭が合えば戻すこと、Symbol / Wingdings の記号を対応表で戻すこと（表に無い文字コードは印、BMP の外の記号も書き出せる）、戻した記号と CambriaMath の文字だけを `Segoe UI Symbol` で描き、ToUnicode を持つ同じ名前のフォントの書体は変えないこと、壊れた `/W`・巨大な範囲を拒否し大きい配列も速く読むこと、Adobe-Japan1 と ToUnicode を持つフォントを触らないこと、31 文字で切られた名前、`CIDToGIDMap` がストリーム・`Identity-V`・合成の空白・壊れたフォントと正常なフォントの混在・表に無い GID の扱い、復元の途中の例外でページを白紙にしないこと、`state` の `unreadableText` | 化けていた文字が確かめられたときだけ本当の文字に戻り、戻せないページは利用者に知らされる | 未 |
| 75 | `test_text_wrap.py::test_wrap_keeps_fullwidth_paren_unit` ほか | 括弧のまとまりを途中で折らないこと（全角・半角・入れ子は外側でまとめる）、閉じの無い括弧と中身に空白を含む括弧はまとめないこと | 置換語の括弧書きが行をまたいで割れない | 未 |
| 76 | `test_wrap_fit.py` | 折返し連結の置換を字を小さくして元の行数へ収めること（語の単位を保つ折り方を先に試す、行数は収まるが語が割れるときは縮めずに元の大きさで折り直す、中黒の後ろと漢字とカタカナの境目の折れは割れていない、下限を下回るなら元の大きさ、明示の改行の段数が元の行数を超えるなら縮めない）、SVG が縮めた大きさで描くこと、単独行の置換・収まっていて割れていない連結置換・本文セルの連結の出力が変わらないこと | 連結置換が元の行数に収まり、従来の出力は変わらない | 未 |
| 77 | `test_web_rpc.py::test_delete_region_keeps_rules_by_default` ほか、`test_pdftosvg_app_flow_e2e.py::test_delete_region_keeps_rules_by_default` ほか | 範囲削除の既定が文字だけで罫線を残すこと、`textOnly: false` で全部消すこと、手動の上書きは消えて枠線は残ること、bool 以外の `textOnly` の拒否、何も消えなければ Undo へ積まないこと。画面では「線や図形も消す」で罫線も消え、文字の無い範囲で案内が出ること（E2E） | 文字だけを消しても罫線が残る | 未 |
| 78 | `test_pdf_fonts.py` | PDF 書き出しの書体の選び方（欧文と和文の混ざる行を書体ごとの連なりに分ける、Bold / Italic / Demibold の名前と通常への戻り、同梱の静的な太さの区分、字を持たない書体・埋め込み禁止の書体を飛ばす、記号だけの行、serif の最後は Noto Serif JP、TTC の中の 1 つ、書体の寸法、可変フォントのインスタンスの太さ） | 字ごとに使える書体が選ばれる | 未 |
| 79 | `test_pdf_layout.py` | ページを描画命令にしたときの座標が SVG と一致すること（線・矩形・パス・小さな塗り矩形のまとめ・画像の回転と反転とクリップ・スキャン背景、未編集の文字・置換した語・縮めた連結置換・手動の上書き・向きのある文字・欧文と和文の混在・全角の開き括弧の寄せ）、採色の白への倒しの件数、未置換の透明な OCR 文字を描かないこと、グレー化、`clip` | PDF の位置が SVG と食い違わない | 未 |
| 80 | `test_pdf_write.py` | `PdfWriter` で書いた PDF を読み直し、ページ数・順・大きさ、置換した語が元の箱の中にあること、書体を 1 回だけサブセットすること、太字・回転・縮め率・画像のクリップと回転の向き・図形・重なりの順・ベジエのパス、文字だけのページが小さいこと、交互に並ぶページで内容を数え直さないこと、同じ縮め率の行を 1 回で書くこと、書いた文字が別の文字（空白 → NBSP、`-` → U+2011 など）として読まれないこと、等幅フラグの書体でも字送りが崩れないこと | 書いた PDF の文字・位置・書体が正しい | 未 |
| 81 | `test_export_pdf_rpc.py` | PDF 書き出しの RPC（1 本なら PDF・既定の名前、複数なら順を保った ZIP、グレーの ZIP の名前、200 件を超える分を同じファイルへ続ける、件数とページ数の上限、違う `jobId`・書きかけの別ファイル・誤った指定の拒否、`clip` のページの大きさ、採色の件数、`exportPdfAbort` で一時フォルダが消える、新しく始める・ファイルを外す・アップロード・終了で前の仕事を捨てる、ファイル名の整え方） | 大きな書き出しでも PDF をブラウザへ往復させずに返す | 未 |
| 82 | `test_pdftosvg_app_flow_e2e.py::test_pdf_export_all_pages_uses_default_name` ほか、`test_pdftosvg_state_js.py::test_pdf_jobs_groups_by_file_keeping_order` ほか | 画面で PDF を選んで書き出すこと（全ページを既定の名前で、入力欄の名前、ページを指定、表示中のページのみ、2 本の元ファイルの ZIP、途中の失敗で書きかけを捨てる、SVG へ戻すと従来どおり、グレーモードでは形式の切り替えが出ずに SVG で書き、通常モードへ戻ると PDF の選択が残る）（E2E）と、`pdfJobs` が元ファイルごとに順を保ってまとめ、図の `clip` を保つこと、`exportFormat` がグレーモードで SVG を返し選んだ形式を書き換えないこと（実ブラウザ単体） | SVG / PDF の切り替えが画面で成立する | 未 |
| 83 | `test_text_style.py` | 文字の欄の描く値（手の値が無ければ元の値）、文言だけ直しても手で編集した印になること、編集の対象、書体の表、行の間隔の伸縮、太字を選べるか、太字の無い手の書体で描く太さを抑えること、手で固定した大きさでは連結置換を縮めないこと | 手の値が描く値に正しく反映される | 未 |
| 84 | `test_text_edit_export.py` | 手の書体・太さ・大きさで SVG を書き出すこと、1 行の語で固定した大きさが幅を超えると `textLength` で詰めること、手の値の無い要素の出力が変わらないこと、PDF の命令の座標が SVG と一致し手の書体を先に試すこと、太字の無い書体では SVG も PDF も細字のこと | 画面・SVG・PDF で同じ書体・大きさ・位置になる | 未 |
| 85 | `test_text_edit_rpc.py` | `textFontChoices` / `editableText` / `editText` の値と検査（未置換・太字の無い書体・大きさの範囲・空の文言の拒否）、太字の無い書体へ替えても太さを書かず「元のフォント」で元の太字に戻ること、Undo、まとめて当てるのは変えた項目だけ、再適用・「戻す」・上書きの枠の変更・貼り付けとの組み合わせ | 手の編集が意図どおり残る・戻る | 未 |
| 86 | `test_pdftosvg_text_edit_e2e.py` | 実 Edge で、置換した文字を選んで書体と大きさを変えると表示に出ること、未置換の文字で案内が出ること、太字の無い書体で太字が押せないこと、「指定」で数値が空なら大きさを変えないこと、Ctrl+Z で戻ること、削除の選択にならないこと（E2E） | 手順 3 で置換した文字を手で直せる | 未 |
| 87 | `test_scale_command.py` | `ScaleCommand` / `scaleElements`: 型ごとの座標と太さ、罫線の塗り矩形の太さ、字の大きさ・行間・伸び率、どの描き方でも描く位置が拡大縮小した点になり行分けが変わらないこと、「戻す」・Undo・複製、ページと下限での丸め、罫線 1 本が太さの向きにずれないこと、不正な値の拒否 | 拡大縮小が Undo 可能で、ほかの機能と整合する | 未 |
| 88 | `test_export_stretch.py` | 横に伸ばした文字の SVG の行列と PDF の命令の一致、`transform` が 1 つにまとまること、幅がちょうど箱と等しい語の行分けと警告が拡大の前後で同じこと、比を変えた画像だけ `preserveAspectRatio="none"` になること | 伸ばした文字と画像が SVG と PDF で同じに見える | 未 |
| 89 | `test_pdftosvg_scale_js.py` | 四隅と辺のつまみの計算（反対側の固定・引かない軸は変えない・反転しない・高さ 0）と、ページに収める軸ごとの丸めがサーバと同じ表で一致すること | つまんでいる間の見た目と確定後がそろう | 未 |
| 90 | `test_raw_text_edit.py` | 元の文字の書き直しと「元へ戻す」・Undo・複製、件数と一覧、書体だけなら左右の端が動かず辞書の候補に残ること、折返しの 1 行だけ直しても候補が消えないこと、背景の四角の付け外し（SVG と PDF で同じ）と外せない場合、`selectRegion` の id だけの指定、切り取り待ちの要素を消したときの置き場 | 元の文字を直しても、辞書・件数・書き出しと食い違わない | 未 |
| 91 | `test_pdftosvg_app_flow_e2e.py::test_svg_export_uses_the_typed_name` ほか、`test_web_rpc.py::test_export_svg_uses_the_given_name`、`test_zip_entries.py` | SVG のファイル名を決めたときの 1 個・複数（ZIP と中身）・グレーモード・ZIP が分かれたときの名前、ページ指定の打ち直しとページの移動で名前が残ること、元が 2 つなら欄が出ないこと、使えない文字と空の扱い（E2E と単体） | 決めた名前で保存され、変えなければ従来と同じ名前になる | 未 |
| 92 | `test_reflow.py`、`test_pdftosvg_app_flow_e2e.py::test_side_handle_joins_two_lines_and_splits_them_again` ほか | 左右の辺での行の分け直し: 1 行になる・行が増える・字の大きさが変わらない、元の行をつなぐ条件、「戻す」・Undo・複製・別ページ・辞書との組み合わせ、罫線を含む選択は今までどおり伸びること、引いている間は枠だけが動くこと（単体と E2E） | 折り返した文字を、字を伸ばさずに 1 行へ直せる | 未 |
| 93 | `test_commands.py` | 編集の操作を表で回し、取り消しで要素が丸ごと元に戻ること、やり直しで同じ結果になること | 取り消しとやり直しが正しい | 未 |
