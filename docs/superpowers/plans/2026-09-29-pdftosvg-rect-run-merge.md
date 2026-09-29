# 連続する同色の小さな塗り矩形を 1 本のパスにまとめる（QR の継ぎ目対策） Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 書き出した SVG をブラウザや Office で見たとき、1 セルずつ別の四角で描かれたベクタ QR コードのセル間に出る白い格子線とぼけを消す。

**Architecture:** `page_to_svg` の直列化ループで、`annotate=False`（書き出し）のときに限り、z 順で途切れずに続く「各辺 5pt 以下・線なし・同じ不透明な塗り」の `RectElement` が 16 個以上あれば、1 本の `<path>`（矩形 1 個 = サブパス 1 個）として出力する。モデルは変えず、編集画面（`annotate=True`）はこれまでどおりセルごとの `<rect data-el>` を出す。

**Tech Stack:** Python 3.13、PyMuPDF（テスト用 PDF の生成のみ）、pytest。

**Spec:** 本計画の「背景と決定事項」節が設計の記録を兼ねる（2026-09-29 のセッションで dig・実例での比較実験・ユーザー回答により確定）。

## 背景と決定事項

- 実例: 三井住友トラスト・アセットマネジメントの運用報告書 `_id_140823_type_k.pdf` の 8 ページ目にある QR。1.219pt 角の四角 544 個が 1 個ずつ別の塗り（`re f`）で描かれ、描画順（seqno 62〜605）は連続、色はすべて `#231f20`。1 ページ目にも 1.0pt 角 571 個の QR がある。
- 現状は四角 1 個が `RectElement` 1 個になり（`pdf_engine.py:501`）、`<rect>` が 544 個並ぶ。ブラウザは図形ごとにアンチエイリアス（輪郭を半透明でぼかす処理）を掛けるため、隣り合うセルの境目が半透明どうしの重ねになって白く透ける。Chromium で再現済み。
- 544 個を 1 本の `<path>` にまとめると格子線が消え、輪郭もくっきりする（Chromium で確認済み）。1 本のパスの内部では境目が図形の輪郭にならないため。
- 画像 QR の対策（`image-rendering` や最近傍拡大）は不要と判断した。実例の QR は画像ではなく、「輪郭のぼけ」も同じ継ぎ目が原因だった。
- グレースケールは原因ではない。カラー書き出しでも同じ症状が出る。本対策はどちらにも効く。
- まとめる条件の比較実験（同 PDF 全 16 ページ、Chromium で描画して画素比較）:
  - A「各辺 5pt 以下が 16 個以上」: 2 か所・1,115 個。当たるのは QR 2 個だけ。
  - B「大きさを問わず 2 個以上」: 52 か所・1,397 個。QR に加え、ページ端の帯・棒グラフの棒・表の罫線（短い細い四角をつないだもの）までまとまる。
  - QR の見た目の改善は A・B で同じ。B で余分にまとまる図形の見た目はほぼ変わらない（表の罫線の輪郭の濃さが 1〜2 段変わる程度）。B は見た目の得がほぼ無いまま、Illustrator や Office の「図形に変換」で棒・罫線を個別に動かせなくする。
  - 閾値の根拠: QR は最小（21×21 セル）でも黒セルが数百個あり、セルは数 pt 以下。
- ユーザーが決めたこと:
  - 表示先は Office への貼り付けも含める。属性（`shape-rendering` 等）ではなく SVG の構造で直す。
  - まとめるのは書き出し時だけで、利用者向けの切り替えは設けない（書き出しのたびに自動で掛かる）。編集画面はセル単位のまま（プレビューには格子線が残る）。
  - 条件は A。

## Global Constraints

- まとめる条件（すべて満たすこと）:
  - `annotate=False`。
  - 要素が `RectElement`。
  - 線なし（`stroke` が `None` または `"none"`）。
  - 塗りがある（`fill` が `None` / `"none"` / `"transparent"` でない）。
  - 塗りが不透明（`#rgba` / `#rrggbbaa` の 4 桁・8 桁 hex は除外）。
  - 矩形の幅・高さがどちらも `MERGE_MAX_CELL = 5.0`（pt）以下。
  - 直前の矩形と `fill` が文字列として同一。
  - 書き出し対象（`_intersects_export` が真）の要素の並びの中で途切れずに連続している。
  - 並びの長さが `MERGE_MIN_RUN = 16` 個以上。
- 半透明を除く理由: 重なった矩形を 1 本のパスにすると、重なり部分の塗りが 1 回分になり、見た目の濃さが変わる。
- 並びが 16 個未満なら、各矩形を従来と 1 バイトも変わらない `<rect>` で出す。
- `<path>` の `d` は既存の `re` 直列化（`pdf_engine._items_to_path_d`）と同じ形 `M{x0},{y0}H{x1}V{y1}H{x0}Z` を、区切りなしで連結する。数値は `_fmt`。属性は `_attr` / `_paint` 経由でのみ組む（`test_export_escaping.py` のガード）。
- 出力は決定的（同一モデル → 同一 SVG）。まとめた `<path>` は並びの先頭の矩形の位置に出す。
- `fitz` を `engine/pdf_engine.py` 以外で import しない（テストの conftest は既存どおり可）。
- Python は `py -3.13`。pytest は `py -3.13 -m pytest pdf-to-svg` のようにディレクトリを個別指定する（一括実行禁止）。
- コミットメッセージに Co-Authored-By や Claude-Session の行を付けない。
- 作業ツリーには本作業と無関係の未コミット変更がある（`.gitignore` / `docs/_build/md2html.py` / `scripts/hooks/pre_push.py` / 未追跡の `scripts/check_canon_summary.py`）。**これらをステージしない**。`git add` はファイルを明示して行う。

## Review Focus

1. 要素の間に書き出されない不可視 OCR 文字が挟まる → 並びが途切れる（安全側）。`test_invisible_text_between_breaks_run` で固定する（Task 1）。
2. 一部のセルだけが書き出し範囲（clip）の外にある → 外のセルは `d` に入らず、範囲内だけで 16 個を数える。`test_clip_excludes_outside_rect_from_run` で固定する（Task 1）。
3. 削除済み（`deleted`）のセルがある → `live_elements` が除くので、前後のセルはまとまる。`test_deleted_rect_is_skipped_and_neighbors_merge` で固定する（Task 1）。
4. 同色の大きな四角（QR の白地や外枠など）が並びの途中に挟まる → 並びが途切れ、大きな四角は `<rect>` のまま。`test_large_rect_breaks_run` で固定する（Task 1）。
5. 閾値ちょうど（16 個 / 辺 5pt）と 1 つ手前（15 個 / 辺 5.01pt）→ 前者はまとまり後者はまとまらない。`test_run_threshold` / `test_cell_size_threshold` で固定する（Task 1）。

---

### Task 1: exporter で連続する同色の小さな塗り矩形を 1 本の `<path>` にまとめる

**Files:**
- Modify: `pdf-to-svg/src/export/svg_exporter.py`（`page_to_svg` の直列化ループ 219〜246 行付近。`_element_to_svg` の直前に定数 2 つと補助関数 2 つを追加）
- Modify: `pdf-to-svg/test/conftest.py`（`qr_cells_pdf` フィクスチャを追加）
- Create: `pdf-to-svg/test/test_export_rect_merge.py`

**Interfaces:**
- Produces: `svg_exporter.MERGE_MIN_RUN: int = 16`、`svg_exporter.MERGE_MAX_CELL: float = 5.0`、`svg_exporter._mergeable_fill(el) -> Optional[str]`、`svg_exporter._merged_rects_svg(run: List[RectElement], color_fn: ColorFn) -> str`、conftest の `qr_cells_pdf` フィクスチャ（7×7 の市松模様、黒セル 25 個を 1 個ずつ別の塗りで描いた PDF）。

- [ ] **Step 1: フィクスチャを追加する**

`pdf-to-svg/test/conftest.py` の `banner_pdf` の直後に追加:

```python
@pytest.fixture(scope="session")
def qr_cells_pdf() -> Path:
    """QR 風に、同色の小さな正方形を 1 セルずつ別の塗りで描いた PDF。

    実例 (運用報告書の QR) は 1.219pt 角のセルを `re f` で 1 個ずつ描いており、抽出すると
    セルの数だけ `RectElement` になる。7×7 の市松模様で黒セルは 25 個。
    """
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "qr_cells_sample.pdf"
    doc = fitz.open()
    page = doc.new_page(width=100, height=100)
    cell = 2.0
    for row in range(7):
        for col in range(7):
            if (row + col) % 2 == 0:
                x, y = 20 + col * cell, 20 + row * cell
                page.draw_rect(fitz.Rect(x, y, x + cell, y + cell), color=None, fill=(0, 0, 0))
    doc.save(str(path))
    doc.close()
    return path
```

- [ ] **Step 2: 失敗するテストを書く**

`pdf-to-svg/test/test_export_rect_merge.py` を新規作成:

```python
"""書き出しで、z 順に連続する同色の小さな塗り矩形を 1 本の <path> にまとめる。

1 セルずつ別の塗りで描かれた QR は、セルごとの <rect> だとブラウザ・Office が図形ごとに
アンチエイリアスを掛け、隣り合うセルの境目が白く透ける。1 本のパスなら境目が輪郭に
ならない。対象は各辺 MERGE_MAX_CELL 以下が MERGE_MIN_RUN 個以上続く並びだけで、
帯・棒グラフ・表の罫線は個別の図形のまま残す。編集画面 (annotate=True) はセルごとの
<rect data-el> を保つ。
"""
from __future__ import annotations

import re

from engine.pdf_engine import load_document
from export.svg_exporter import MERGE_MAX_CELL, MERGE_MIN_RUN, page_to_svg
from model.document import Page
from model.elements import Rect, RectElement, TextElement


def _cell(x: float, y: float, z: int, fill: str = "#231f20", stroke=None, size: float = 2) -> RectElement:
    r = Rect(x, y, size, size)
    return RectElement(bbox=r, rect=r, fill=fill, stroke=stroke, z=z)


def _row(n: int, y: float = 10, z0: int = 0, **kw) -> list:
    """y の行に 2pt 角のセルを x=10 から隙間なく n 個並べる。z は z0 から連番。"""
    return [_cell(10 + 2 * i, y, z0 + i, **kw) for i in range(n)]


def _d(cells) -> str:
    return "".join(f"M{c.rect.x:g},{c.rect.y:g}H{c.rect.x1:g}V{c.rect.y1:g}H{c.rect.x:g}Z" for c in cells)


def _page(*els) -> Page:
    pg = Page(index=0, width_pt=100, height_pt=100)
    pg.elements = list(els)
    return pg


def test_thresholds_are_as_decided():
    assert MERGE_MIN_RUN == 16
    assert MERGE_MAX_CELL == 5.0


def test_long_run_of_small_cells_becomes_one_path():
    cells = _row(16)
    svg = page_to_svg(_page(*cells))
    assert "<rect" not in svg
    paths = re.findall(r"<path [^>]*/>", svg)
    assert len(paths) == 1
    assert f'd="{_d(cells)}"' in paths[0]
    assert 'fill="#231f20"' in paths[0]
    assert 'stroke="none"' in paths[0]


def test_run_threshold():
    assert "<path" not in page_to_svg(_page(*_row(15)))
    assert page_to_svg(_page(*_row(15))).count("<rect") == 15
    assert page_to_svg(_page(*_row(16))).count("<path") == 1


def test_cell_size_threshold():
    at_limit = [_cell(10 + 6 * i, 10, i, size=5.0) for i in range(16)]
    over = [_cell(10 + 6 * i, 10, i, size=5.01) for i in range(16)]
    assert page_to_svg(_page(*at_limit)).count("<path") == 1
    assert page_to_svg(_page(*over)).count("<rect") == 16


def test_short_run_is_unchanged():
    svg = page_to_svg(_page(_cell(10, 10, 0)))
    assert (
        '<rect x="10" y="10" width="2" height="2" fill="#231f20" stroke="none" stroke-width="1"/>'
        in svg
    )
    assert "<path" not in svg


def test_different_fill_breaks_run():
    cells = _row(10) + _row(10, z0=10, fill="#ff0000")
    svg = page_to_svg(_page(*cells))
    assert svg.count("<rect") == 20
    assert "<path" not in svg


def test_large_rect_breaks_run():
    big = RectElement(bbox=Rect(0, 0, 40, 40), rect=Rect(0, 0, 40, 40), fill="#231f20", stroke=None, z=10)
    cells = _row(10) + [big] + _row(10, y=20, z0=11)
    svg = page_to_svg(_page(*cells))
    assert svg.count("<rect") == 21
    assert "<path" not in svg


def test_text_between_breaks_run_and_keeps_order():
    t = TextElement(bbox=Rect(30, 30, 20, 10), text="MID", origin_x=30, origin_y=38, z=10)
    head, tail = _row(10), _row(10, y=20, z0=11)
    svg = page_to_svg(_page(*head, t, *tail))
    assert svg.count("<rect") == 20
    assert svg.index('<rect x="10" y="10"') < svg.index("MID") < svg.index('<rect x="10" y="20"')


def test_invisible_text_between_breaks_run():
    t = TextElement(bbox=Rect(30, 30, 20, 10), text="OCR", origin_x=30, origin_y=38, z=10, invisible=True)
    svg = page_to_svg(_page(*_row(10), t, *_row(10, y=20, z0=11)))
    assert "OCR" not in svg
    assert svg.count("<rect") == 20


def test_stroked_rect_not_merged():
    svg = page_to_svg(_page(*_row(16, stroke="#000000")))
    assert svg.count("<rect") == 16
    assert "<path" not in svg


def test_translucent_fill_not_merged():
    svg = page_to_svg(_page(*_row(16, fill="#231f2080")))
    assert svg.count("<rect") == 16


def test_annotate_keeps_one_rect_per_cell():
    cells = _row(16)
    svg = page_to_svg(_page(*cells), annotate=True)
    assert svg.count("<rect") == 16
    assert all(f'data-el="{c.id}"' in svg for c in cells)


def test_grayscale_merged_fill_is_gray():
    svg = page_to_svg(_page(*_row(16, fill="#ff0000")), grayscale=True)
    # #ff0000 → (255*19595 + 0x8000) >> 16 = 76 = 0x4c
    assert re.search(r'<path [^>]*fill="#4c4c4c"', svg)


def test_clip_excludes_outside_rect_from_run():
    inside = _row(16)
    outside = _cell(90, 90, 16)
    svg = page_to_svg(_page(*inside, outside), clip=Rect(5, 5, 40, 20))
    assert f'd="{_d(inside)}"' in svg
    assert "M90,90" not in svg


def test_deleted_rect_is_skipped_and_neighbors_merge():
    cells = _row(17)
    cells[8].deleted = True
    svg = page_to_svg(_page(*cells))
    kept = cells[:8] + cells[9:]
    assert f'd="{_d(kept)}"' in svg


def test_output_is_deterministic():
    pg = _page(*_row(16))
    assert page_to_svg(pg) == page_to_svg(pg)


def test_qr_cells_pdf_exports_as_one_path(qr_cells_pdf):
    pg = load_document(str(qr_cells_pdf)).pages[0]
    assert sum(1 for e in pg.elements if e.kind == "rect") == 25
    svg = page_to_svg(pg)
    assert "<rect" not in svg
    paths = re.findall(r'<path d="([^"]+)"', svg)
    assert len(paths) == 1
    assert paths[0].count("M") == 25
```

`_d` は `:g` 書式で `_fmt` と同じ表記（`10` / `12` / `10.5`）になる値だけを使う。テストの座標はすべて整数か 0.5 刻みにしておくこと。`test_cell_size_threshold` の 5.01 は `_d` を使わないので問題ない。

- [ ] **Step 3: テストが失敗することを確かめる**

Run: `py -3.13 -m pytest pdf-to-svg/test/test_export_rect_merge.py -v`
Expected: import エラー（`MERGE_MAX_CELL` が無い）で全件 FAIL。

- [ ] **Step 4: 定数と補助関数を追加する**

`pdf-to-svg/src/export/svg_exporter.py` の `def _element_to_svg(` の直前に追加:

```python
# 書き出しで 1 本の <path> へまとめる塗り矩形の並びの条件。QR は最小 (21×21 セル) でも黒セルが
# 数百個あり、セルは数 pt 以下。帯・棒グラフの棒・表の罫線 (短い細い矩形の連結) は、辺が 5pt を
# 超えるか 16 個に届かないので個別の図形のまま残り、Illustrator や Office で 1 本ずつ動かせる。
MERGE_MIN_RUN = 16
MERGE_MAX_CELL = 5.0

# 半透明の塗り (#rgba / #rrggbbaa) はまとめない。重なった矩形を 1 本のパスにすると重なり部分の
# 塗りが 1 回分になり、見た目の濃さが変わる。
_TRANSLUCENT_HEX = re.compile(r"^#(?:[0-9a-fA-F]{4}|[0-9a-fA-F]{8})$")


def _mergeable_fill(el) -> Optional[str]:
    """書き出しで隣の矩形と 1 本の ``<path>`` へまとめてよい塗り矩形なら、その塗り色を返す。

    1 セルずつ別の塗りで描かれた QR コードは、セルごとの ``<rect>`` だとブラウザ・Office が
    図形ごとにアンチエイリアスを掛け、隣り合うセルの境目が白く透ける。1 本のパスの内部では
    境目が輪郭にならないので透けない。対象は線なし・不透明な塗りで、各辺が
    ``MERGE_MAX_CELL`` 以下の ``RectElement`` だけ。
    """
    if not isinstance(el, RectElement) or el.stroke not in (None, "none"):
        return None
    if el.rect.w > MERGE_MAX_CELL or el.rect.h > MERGE_MAX_CELL:
        return None
    fill = el.fill
    if fill is None or fill in ("none", "transparent") or _TRANSLUCENT_HEX.match(fill):
        return None
    return fill


def _merged_rects_svg(run: List[RectElement], color_fn: ColorFn) -> str:
    """同じ塗りの矩形の並びを 1 本の ``<path>`` にする。矩形 1 個 = サブパス 1 個で、形は
    ``pdf_engine._items_to_path_d`` の ``re`` と同じ ``M x0,y0 H x1 V y1 H x0 Z``。"""
    d = "".join(
        f"M{_fmt(r.rect.x)},{_fmt(r.rect.y)}H{_fmt(r.rect.x1)}V{_fmt(r.rect.y1)}H{_fmt(r.rect.x)}Z"
        for r in run
    )
    return (
        "<path "
        + _attr("d", d)
        + " "
        + _paint("fill", run[0].fill, color_fn)
        + " "
        + _paint("stroke", None, color_fn)
        + "/>"
    )
```

- [ ] **Step 5: 直列化ループへ組み込む**

`page_to_svg` の `sampler = _cover_sampler(...)` の行から `for el in live:` ループの終わりまでを次の形にする。ループ本体の既存の分岐は変えず、先頭にまとめ処理を足して、ループ後に `flush()` を呼ぶ:

```python
    sampler = _cover_sampler(live, image_fn, page.background)
    # 書き出し (annotate=False) では、z 順に途切れず続く同色の小さな塗り矩形が MERGE_MIN_RUN
    # 個以上あれば 1 本の <path> にまとめる (`_mergeable_fill`)。編集画面はセルごとに data-el が
    # 要るのでまとめない。
    run: List[RectElement] = []

    def flush() -> None:
        if len(run) >= MERGE_MIN_RUN:
            lines.append(_merged_rects_svg(run, color_fn))
        else:
            lines.extend(_element_to_svg(r, color_fn, image_fn) for r in run)
        run.clear()

    for el in live:
        if not _intersects_export(el.bbox, select):
            continue
        fill = None if annotate else _mergeable_fill(el)
        if fill is not None:
            if run and run[0].fill != fill:
                flush()
            run.append(el)
            continue
        flush()
        if isinstance(el, TextElement) and el.invisible:
            # (以下、既存の分岐をそのまま残す)
```

既存コード（`if el.dict_match is None:` から `text_els.append(el)` まで）は**そのまま**残す。ループの直後（`# 同梱フォント` のコメントの前）に 1 行足す:

```python
    flush()
```

- [ ] **Step 6: テストが通ることを確かめる**

Run: `py -3.13 -m pytest pdf-to-svg/test/test_export_rect_merge.py -v`
Expected: 17 件すべて PASS。

- [ ] **Step 7: pdf-to-svg の全テストを通す**

Run: `py -3.13 -m pytest pdf-to-svg`
Expected: 全 PASS（e2e マーカーは既定で除外）。既存のフィクスチャには小さな同色の塗り矩形が 16 個以上続く箇所が無いので、既存テストの期待は変わらないはず。落ちたら、まとめが効いた結果かどうかを確かめてから報告する（テストの期待を黙って書き換えない）。

- [ ] **Step 8: 実例で確認する（コミット対象外）**

スクラッチ領域の `smtam.pdf`（`https://www.smtam.jp/fund/pdf/_id_140823_type_k.pdf`）を読み込み、全 16 ページを書き出して `<path` のうち `M` を 16 個以上含むものを数える。まとまるのが 1 ページ目（571 個）と 8 ページ目（544 個）の 2 か所だけであること。8 ページ目を `grayscale=True, clip=Rect(130, 606, 50, 50)` で書き出し、Playwright の Chromium で 4 倍表示してスクリーンショットを撮り、セル間の格子線が無いことを目視で確かめる。

- [ ] **Step 9: コミット**

`pdf-to-svg/test/fixtures/qr_cells_sample.pdf` は他のフィクスチャ PDF と同じ扱いにする。`git check-ignore -v pdf-to-svg/test/fixtures/vector_sample.pdf` で無視されていれば追加しない。追跡されていれば一緒に追加する。

```bash
git add pdf-to-svg/src/export/svg_exporter.py pdf-to-svg/test/conftest.py pdf-to-svg/test/test_export_rect_merge.py
git commit -m "fix(pdf-to-svg): 書き出しで z 順に 16 個以上続く同色の小さな塗り矩形を 1 本のパスにまとめ、1 セルずつ描かれた QR のセル間に出る白い格子線を消す"
```

---

### Task 2: 原稿（設計正典・設計書・仕様一覧）と要約を更新し、HTML を再生成する

**Files:**
- Modify: `docs/pdf-to-svg/src/設計正典.md`（79〜80 行の「SVG 出力は決定的」の直後へ 1 項目追加。300〜301 行のチェックリスト 1 の文言）
- Modify: `.claude/rules/design-canon-summary.md`（pdf-to-svg のチェックリスト 1。git 管理外）
- Modify: `docs/pdf-to-svg/src/設計書.md`（5.1 節の手順、1011 行・1034 行の「完全一致」の記述）
- Modify: `docs/pdf-to-svg/src/PdfToSvg_仕様一覧.md`（書き出しの節に 1 項目）
- Modify: `pdf-to-svg/test/test_export_clip.py:3`（docstring の「従来出力とバイト一致 (test_pipeline.py が固定)」は実態と違うので直す）
- 再生成: `docs/pdf-to-svg/*.html`（`docs/_build/build_all.py`）

**Interfaces:**
- Consumes: Task 1 の挙動（`annotate=False` のときだけ、z 順に途切れず続く各辺 5pt 以下・線なし・不透明な同色の塗り矩形が 16 個以上あれば 1 本の `<path>` にまとめる）。

- [ ] **Step 1: 設計正典に原則を追加する**

`設計正典.md` の「**SVG 出力は決定的**」の項目の直後に追加:

```markdown
- **書き出しでは、z 順に連続する同色の小さな塗り矩形を 1 本の `<path>` にまとめる**: 線なし・
  不透明な塗りで各辺 5pt 以下の `RectElement` が途切れずに 16 個以上続くとき、`annotate=False`
  に限り矩形 1 個 = サブパス 1 個の `<path>` として出す（`_mergeable_fill` / `_merged_rects_svg`）。
  1 セルずつ別の塗りで描かれた QR は、セルごとの `<rect>` だとブラウザ・Office が図形ごとに
  アンチエイリアスを掛け、セル間が白い格子線として透ける。表示指定の属性（`shape-rendering`）は
  Office に効かないため、構造で直す。条件を QR に絞るのは、帯・棒グラフの棒・表の罫線まで
  まとめても見た目はほぼ変わらず、Illustrator や Office で個別に動かせなくなるだけだから
  （実例の運用報告書 16 ページで、当たるのは QR 2 個だけ）。半透明の塗りはまとめない（重なり
  部分の濃さが変わる）。モデルは変えず、編集画面はセルごとの `<rect data-el>` のまま。
```

チェックリスト 1 を次に置き換える:

```markdown
1. モデル・エクスポータを触る? → `python -m pytest` 全通過を確認。`annotate=False` の書き出し
   出力は、連続する同色の小さな塗り矩形を 1 本の `<path>` にまとめる点を除き従来と一致が前提
   （`test_pipeline.py` が部分文字列・構造・サイズ上限で、`test_export_rect_merge.py` がまとめの
   条件を検証）。
```

- [ ] **Step 2: 要約を同期する**

`.claude/rules/design-canon-summary.md` の pdf-to-svg「触る前のチェックリスト」1 を、Step 1 のチェックリスト 1 と同じ意味の文言に直す:

```markdown
1. モデル・エクスポータを触るか。`python -m pytest` 全通過を確認する。`annotate=False` の
   書き出し出力は、連続する同色の小さな塗り矩形を 1 本の `<path>` にまとめる点を除き従来と一致が
   前提（`test_pipeline.py` が部分文字列・構造・サイズ上限で、`test_export_rect_merge.py` がまとめの
   条件を検証）。
```

Run: `py -3.13 scripts/check_canon_summary.py --update` を実行し、続けて `py -3.13 scripts/check_canon_summary.py` を実行する。
Expected: 後者が成功（exit 0）。`check_canon_summary.py` は未追跡ファイル（別作業）なので、中身は変えずに実行だけする。

- [ ] **Step 3: 設計書を更新する**

`設計書.md` 5.1 節「`page_to_svg(page, annotate=False)` の手順」の 3 と 4 の間に追加し、以降の番号を 1 つずつ繰り下げる:

```markdown
4. `annotate=False` のときは、z 順に途切れず続く「線なし・不透明な同じ塗りで、各辺 5pt 以下（`MERGE_MAX_CELL`）」の `RectElement` が 16 個以上（`MERGE_MIN_RUN`）あれば、1 本の `<path>`（矩形 1 個 = サブパス `M x0,y0 H x1 V y1 H x0 Z` 1 個）として並びの先頭の位置に出す。1 セルずつ別の塗りで描かれた QR コード（実例: 運用報告書の QR は 1.219pt 角の四角 544 個）は、セルごとの `<rect>` だとブラウザ・Office が図形ごとにアンチエイリアス（輪郭を半透明でぼかす処理）を掛けるため、隣り合うセルの境目が白い格子線として透ける。1 本のパスの内部では境目が輪郭にならないので透けない。`shape-rendering="crispEdges"` のような表示指定の属性は Office に効かないので使わない。大きさと個数で絞るのは、帯・棒グラフの棒・表の罫線（短い細い矩形の連結）まで同色というだけでまとめると、見た目はほぼ変わらないまま Illustrator や Office の「図形に変換」で 1 本ずつ動かせなくなるためである（実例の 16 ページで比較し、この条件で当たるのは QR 2 個だけだった）。半透明の塗り（`#rgba` / `#rrggbbaa`）は、重なり部分の濃さが変わるのでまとめない。並びは書き出し対象の要素の中で数え、間に別の要素（書き出されない不可視 OCR 文字を含む）が挟まれば途切れる。16 個に届かない並びは従来どおり 1 個ずつ `<rect>`。編集画面（`annotate=True`）はセルごとに `data-el` が要るのでまとめず、プレビューには格子線が残る。
```

1011 行を次に置き換える:

```markdown
- モデル・エクスポータを触る変更は、`annotate=False` の書き出し出力が従来と一致すること（`test_pipeline.py` の検証範囲。例外は 5.1 節の小さな塗り矩形のまとめで、条件は `test_export_rect_merge.py` が固定する）を崩さないのが前提条件になる。
```

1034 行の「（`annotate=False` 完全一致）」を「（`annotate=False` の従来一致。5.1 節の小さな塗り矩形のまとめを除く）」に置き換える。

- [ ] **Step 4: 仕様一覧に追記する**

`PdfToSvg_仕様一覧.md` の SVG 書き出しを扱う節を `grep -n "書き出し" docs/pdf-to-svg/src/PdfToSvg_仕様一覧.md` で探し、その節の書式（表または箇条書き）に合わせて 1 項目追加する。内容:「書き出しでは、1 マスずつ別々に塗られた QR コード（重なり順が続いている同じ色の小さな四角が 16 個以上）を 1 つの図形にまとめる。セル間に白い線が出ない。編集画面ではセルごとに選べる（プレビューには白い線が残る）。」

- [ ] **Step 5: test_export_clip の docstring を直す**

`pdf-to-svg/test/test_export_clip.py` の 3 行目:

```python
既定 (両方 OFF) は ``grayscale=False, clip=None`` を明示した場合と同一の出力になる。ON の出力は
```

（「従来出力とバイト一致 (``test_pipeline.py`` が固定)」は、固定するテストが実在しないため削る。）

- [ ] **Step 6: HTML を再生成する**

Run: `py -3.13 docs/_build/build_all.py`
Expected: 成功。`git status` で `docs/pdf-to-svg/*.html` が更新されていること。

- [ ] **Step 7: 検査とテスト**

Run: `py -3.13 scripts/check_comments.py` と `py -3.13 -m pytest docs/_build` と `py -3.13 -m pytest pdf-to-svg`
Expected: エラーなし（WARN は既存の `leader_geom.cjs` のみ）、全 PASS。

- [ ] **Step 8: コミット**

```bash
git add docs/pdf-to-svg/src/設計正典.md docs/pdf-to-svg/src/設計書.md docs/pdf-to-svg/src/PdfToSvg_仕様一覧.md docs/pdf-to-svg/*.html pdf-to-svg/test/test_export_clip.py
git commit -m "docs(pdf-to-svg): 書き出しで同色の小さな塗り矩形を 1 本のパスにまとめる原則を正典・設計書・仕様一覧へ記録し、HTML を再生成する"
```

`.gitignore` / `docs/_build/md2html.py` / `scripts/hooks/pre_push.py` / `scripts/check_canon_summary.py` はステージしない。コミット後の auto-push が失敗したら `py -3.13 scripts/hooks/pre_push.py` を前景で実行して段を特定し、前景の `git push`（timeout 600000）で送る。

- [ ] **Step 9: GitHub リリースの差し替え（ユーザー確認後）**

リリース資材の差し替えは外部公開の操作なので、実行前にユーザーへ確認する。承認が出たら、デプロイ運用手順書の手順に従って差し替える。
