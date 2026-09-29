# 残作業の解消（設計正典の要約の同期検査のコミット・不安定な E2E） Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 作業ツリーに未コミットで残っている「設計正典の要約の同期検査」をテスト付きでコミットし、monorepo 側の同じ仕組みとの対応を確かめ、2026-09-29 のタグ push で 2 回落ちた pdf-to-svg の E2E の原因を突き止めて直す。

**Architecture:** Task 1 は `scripts/check_canon_summary.py` と `scripts/hooks/pre_push.py` の単体テストを `scripts/test_python_tools_scripts.py` へ足し、README の pre-push 節を実態に合わせてから、関連 4 ファイルを 1 コミットにする。Task 2 は monorepo `scripts/check-canon-summary.mjs` との挙動差を同じ入力で突き合わせ、差があれば両方を揃える（monorepo へのコミットはユーザー確認後）。Task 3 は不安定な E2E を負荷をかけた反復実行で再現し、Playwright のトレースで原因を確定してから、原因に応じた待ち合わせをテスト（または画面側）に入れる。

**Tech Stack:** Python 3.13、pytest、Playwright（msedge、headless）、Node（monorepo 側の `.mjs` の実行だけ）。

**Spec:** 本計画の「背景」節（2026-09-29 のセッションで確認した事実）。

## 背景

- 未コミットの 4 ファイル（別作業の途中。中身は 2026-09-29 に確認済み）:
  - `scripts/check_canon_summary.py`（未追跡、148 行）: `.claude/rules/design-canon-summary.md` の `canon-sync` マーカーの sha256 を抜粋元の節と比べ、「却下」系の節は項目数も比べる。`--update` で sha を貼り直す。要約が無い環境ではスキップ。
  - `scripts/hooks/pre_push.py`: `run_check_canon_summary()` を足し、`main()` で `check_comments` → `check_canon_summary` → pytest 一式の順に実行する。
  - `.gitignore`: `AGENTS.md` を追跡対象外に追加。
  - `docs/_build/md2html.py`: コメント 2 か所の「CLAUDE.md へ @import」を「AGENTS.md へ @import」に直しただけ。
- 抜けている点:
  - `check_canon_summary.py` の単体テストが無い。
  - 既存の `test_main_runs_pytest_suite_after_check_comments_passes` は `run_check_canon_summary` を差し替えていないので、テスト中に本物の検査がサブプロセスで走る（今は要約が同期しているので偶然通る）。
  - README「開発フロー」節の pre-push の手順列挙に、`check_comments` も `check_canon_summary` も載っていない。
  - `pre_push.py` だけがコミットされると、`check_canon_summary.py` の無い clone で pre-push が落ちる（2 つは同じコミットに入れる）。
- monorepo（`C:\Users\caads\workspace`）側:
  - `scripts/check-canon-summary.mjs` も未追跡で、`package.json`（未コミットの変更あり）の `ci` / `ci:editor` / `ci:pie-chart` がすでに `check:canon-summary` を呼んでいる。ほかに `.gitignore` と pdf-to-svg の生成 HTML 2 枚も未コミットで変更されている（本計画の対象外）。
  - AGENTS.md の相互反映ルールは「同じ仕組みを各リポの流儀で実装したもの。仕組みを変えるときは両方を合わせる」。
  - 読み比べで見つけた差: 行の分割が Python は `str.splitlines()`（`\x0b` `\x0c` `\x1c`〜`\x1e` `\x85` `\u2028` `\u2029` でも分割）、JS は `/\r?\n/`。それ以外（見出しの切り出し、行末空白と末尾空行の正規化、`- **` と `1. ` の数え方、マーカーの正規表現）は同じ。
- 不安定な E2E（2026-09-29 のタグ push で観測）:
  - 1 回目: `test_pdftosvg_app_flow_e2e.py::test_undo_after_typing_a_word_then_placing_a_cover_undoes_the_cover` が 672 行 `expect(page.locator("#trim-stage .cover-box")).to_have_count(1)` で失敗（ドラッグで置いたはずの上書きが 0 個）。単独 5 回・E2E 一式 1 回は全通過。
  - 2 回目: 別の E2E が `Page.click: Timeout 30000ms exceeded.` で失敗（テスト名は取れていない）。直後の手動実行は全通過。
  - どちらも編集画面の操作で、塗り矩形のまとめ（`annotate=False` のみ）は通らない。
  - 同じテストの流れ（`_goto_step3` → ツール選択 → `#trim-stage svg` の `bounding_box()` を読んでドラッグ）は、`#trim-stage svg` が「見えた」直後に座標を読む。描き直しやレイアウトの確定前に座標を読むと、ドラッグが図の外や別位置に落ちうる（仮説 H1）。ほかに、共有サーバのセッションに前のテストの状態が残る（H2）、負荷で RPC が遅れボタンが押せる状態になる前に `click` が走る（H3）が考えられる。

## Global Constraints

- Python は `py -3.13`。pytest はディレクトリを個別指定（`scripts` / `docs/_build` / `pdf-to-svg` / `graph-editor` を 1 回の呼び出しに混ぜない）。`xdist` / `pytest-randomly` は入れない。
- 新規スクリプトは Python（`.ps1` 禁止）。
- コミットメッセージに Co-Authored-By や Claude-Session の行を付けない。`git add` はファイルを明示する。
- コミットすると post-commit の auto-push が pre-push 一式（約 2 分）を同期的に走らせる。失敗したら `py -3.13 scripts/hooks/pre_push.py` を前景で実行して段を特定し、前景の `git push`（timeout 600000）で送る。`--no-verify` は使わない。
- monorepo（`C:\Users\caads\workspace`）への変更とコミットは、実行前にユーザーへ確認する（別リポで、本計画の対象外の未コミット変更が同居しているため）。
- E2E を並走させない。反復実行は 1 本ずつ直列に回す。
- 不安定なテストを `@pytest.mark.flaky` や再試行で黙らせない。原因を確定してから直す。

## Review Focus

1. 要約ファイルが CRLF で保存されている → マーカーの検出・sha の比較が LF の場合と同じ結果になる。`test_canon_summary_crlf_summary_and_source_match_lf` で固定する（Task 1）。
2. 抜粋元の節が最後の節（後ろに `## ` が無い）→ ファイル末尾までを節とみなす。`test_extract_section_runs_to_end_of_file` で固定する（Task 1）。
3. `--update` を付けたが節の見出しが見つからない（節の改名・削除）→ NG を出して終了コード 1 になるべき。現実装は `--update` 時に常に 0 を返して見逃すので、`test_update_does_not_hide_missing_section` で固定して直す（Task 1）。
4. 「却下」系の節で項目数も sha も両方ずれている → NG が 2 行出て終了コード 1。`test_rejected_section_reports_count_and_sha_mismatch` で固定する（Task 1）。
5. pre-push で `check_canon_summary` が失敗 → pytest 一式は走らない。`test_main_stops_before_pytest_when_canon_summary_fails` で固定する（Task 1）。

---

### Task 1: 要約の同期検査にテストを足し、README を直して 4 ファイルをコミットする

**Files:**
- Modify: `scripts/test_python_tools_scripts.py`（import に `check_canon_summary` を追加。末尾の pre_push 節の前に `check_canon_summary` 節を追加。既存の `test_main_*` 2 本を直す）
- Modify: `scripts/check_canon_summary.py`（Review Focus 3 が失敗した場合だけ `main()` を直す）
- Modify: `README.md`（「開発フロー」節の pre-push の手順列挙）
- Commit: 上記 + `scripts/hooks/pre_push.py` / `.gitignore` / `docs/_build/md2html.py`

**Interfaces:**
- Consumes: `check_canon_summary.ROOT` / `SUMMARY`（モジュール定数。テストは `monkeypatch.setattr` で `tmp_path` へ差し替える）、`extract_section(src, heading) -> tuple[list[str] | None, str | None]`、`digest(body) -> str`、`count_summary_items(text, marker_end) -> int`、`main() -> int`（`sys.argv` の `--update` を見る）。`pre_push.run_check_canon_summary(*, cwd) -> int`、`pre_push.CHECK_CANON_SUMMARY_SCRIPT`。
- Produces: なし（後続タスクは本タスクのテストを使わない）。

- [ ] **Step 1: テストを書く**

`scripts/test_python_tools_scripts.py` の import 群（`import pre_push` の直前）に 1 行足す:

```python
import check_canon_summary  # noqa: E402
```

`# scripts/hooks/pre_push.py(check_comments と pytest 一式を順に実行する)` の節見出しブロックの直前に、次の節を足す:

```python
# ═══════════════════════════════════════════════════════════════════════════
# scripts/check_canon_summary.py(設計正典の要約の同期検査)
# ═══════════════════════════════════════════════════════════════════════════

_CANON = """# 設計正典

## 却下済み設計

- **案 A**: 理由。
- **案 B**: 理由。

## 触る前のチェックリスト

1. テストを流す。
"""


def _canon_repo(tmp_path, monkeypatch, canon=_CANON, newline="\n"):
    """tmp_path に正典と要約を置き、check_canon_summary の ROOT / SUMMARY を向け直す。
    要約の sha は正典の現在値で埋める(=同期済みの状態)。"""
    src = tmp_path / "docs" / "canon.md"
    src.parent.mkdir(parents=True)
    src.write_text(canon, encoding="utf-8", newline=newline)
    monkeypatch.setattr(check_canon_summary, "ROOT", tmp_path)
    summary = tmp_path / ".claude" / "rules" / "summary.md"
    summary.parent.mkdir(parents=True)
    monkeypatch.setattr(check_canon_summary, "SUMMARY", summary)
    rej, _ = check_canon_summary.extract_section("docs/canon.md", "却下済み設計")
    chk, _ = check_canon_summary.extract_section("docs/canon.md", "触る前のチェックリスト")
    text = (
        f'<!-- canon-sync src="docs/canon.md" section="却下済み設計" sha256="{check_canon_summary.digest(rej)}" -->\n'
        "\n1. 案 A\n2. 案 B\n\n---\n\n"
        f'<!-- canon-sync src="docs/canon.md" section="触る前のチェックリスト" sha256="{check_canon_summary.digest(chk)}" -->\n'
        "\n1. テストを流す。\n"
    )
    summary.write_text(text, encoding="utf-8", newline=newline)
    return src, summary


def _run_canon(monkeypatch, *args):
    monkeypatch.setattr(check_canon_summary.sys, "argv", ["check_canon_summary.py", *args])
    return check_canon_summary.main()


def test_canon_summary_in_sync_passes(tmp_path, monkeypatch, capsys):
    _canon_repo(tmp_path, monkeypatch)
    assert _run_canon(monkeypatch) == 0
    assert capsys.readouterr().out.count("OK:") == 2


def test_canon_summary_skips_when_summary_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(check_canon_summary, "ROOT", tmp_path)
    monkeypatch.setattr(check_canon_summary, "SUMMARY", tmp_path / "none.md")
    assert _run_canon(monkeypatch) == 0


def test_canon_summary_without_markers_fails(tmp_path, monkeypatch):
    _, summary = _canon_repo(tmp_path, monkeypatch)
    summary.write_text("1. マーカーなし\n", encoding="utf-8")
    assert _run_canon(monkeypatch) == 1


def test_canon_summary_detects_changed_section(tmp_path, monkeypatch, capsys):
    src, _ = _canon_repo(tmp_path, monkeypatch)
    src.write_text(_CANON.replace("1. テストを流す。", "1. テストを 2 回流す。"), encoding="utf-8")
    assert _run_canon(monkeypatch) == 1
    assert "が変更されています" in capsys.readouterr().out


def test_canon_summary_ignores_trailing_whitespace_and_blank_lines(tmp_path, monkeypatch):
    src, _ = _canon_repo(tmp_path, monkeypatch)
    src.write_text(_CANON.replace("1. テストを流す。", "1. テストを流す。   ") + "\n\n\n", encoding="utf-8")
    assert _run_canon(monkeypatch) == 0


def test_canon_summary_crlf_summary_and_source_match_lf(tmp_path, monkeypatch):
    _canon_repo(tmp_path, monkeypatch, newline="\r\n")
    assert _run_canon(monkeypatch) == 0


def test_extract_section_runs_to_end_of_file(tmp_path, monkeypatch):
    _canon_repo(tmp_path, monkeypatch)
    body, err = check_canon_summary.extract_section("docs/canon.md", "触る前のチェックリスト")
    assert err is None
    assert "1. テストを流す。" in body


def test_extract_section_reports_missing_heading_and_file(tmp_path, monkeypatch):
    _canon_repo(tmp_path, monkeypatch)
    assert check_canon_summary.extract_section("docs/canon.md", "無い節")[1].startswith("節が見つかりません")
    assert check_canon_summary.extract_section("docs/none.md", "x")[1].startswith("抜粋元が見つかりません")


def test_canon_summary_detects_added_rejected_item(tmp_path, monkeypatch, capsys):
    src, _ = _canon_repo(tmp_path, monkeypatch)
    src.write_text(_CANON.replace("- **案 B**: 理由。", "- **案 B**: 理由。\n- **案 C**: 理由。"), encoding="utf-8")
    assert _run_canon(monkeypatch) == 1
    assert "項目数が一致しません(正典 3 件 / 要約 2 件)" in capsys.readouterr().out


def test_rejected_section_reports_count_and_sha_mismatch(tmp_path, monkeypatch, capsys):
    src, _ = _canon_repo(tmp_path, monkeypatch)
    src.write_text(_CANON.replace("- **案 B**: 理由。", "- **案 B**: 理由。\n- **案 C**: 理由。"), encoding="utf-8")
    assert _run_canon(monkeypatch) == 1
    out = capsys.readouterr().out
    assert "項目数が一致しません" in out and "が変更されています" in out


def test_update_rewrites_sha_and_then_passes(tmp_path, monkeypatch):
    src, summary = _canon_repo(tmp_path, monkeypatch)
    src.write_text(_CANON.replace("1. テストを流す。", "1. テストを 2 回流す。"), encoding="utf-8")
    assert _run_canon(monkeypatch, "--update") == 0
    assert _run_canon(monkeypatch) == 0
    assert "\r\n" not in summary.read_bytes().decode("utf-8")


def test_update_does_not_hide_missing_section(tmp_path, monkeypatch):
    src, _ = _canon_repo(tmp_path, monkeypatch)
    src.write_text(_CANON.replace("## 触る前のチェックリスト", "## 改名した節"), encoding="utf-8")
    assert _run_canon(monkeypatch, "--update") == 1
```

pre_push 節の既存 2 本（`test_main_runs_check_comments_before_pytest_suite_and_stops_on_failure` と `test_main_runs_pytest_suite_after_check_comments_passes`）を次の 4 本に置き換える:

```python
def _stub_pre_push_steps(monkeypatch, comments=0, canon=0, suite=0):
    calls: list[str] = []
    monkeypatch.setattr(pre_push, "run_check_comments", lambda: calls.append("check_comments") or comments)
    monkeypatch.setattr(pre_push, "run_check_canon_summary", lambda: calls.append("check_canon_summary") or canon)
    monkeypatch.setattr(pre_push, "run_pytest_suite", lambda: calls.append("pytest_suite") or suite)
    return calls


def test_main_runs_check_comments_before_pytest_suite_and_stops_on_failure(monkeypatch):
    # check_comments が失敗したら、後続(要約の検査・pytest 一式)は 1 つも走らせない。
    calls = _stub_pre_push_steps(monkeypatch, comments=1)
    assert pre_push.main() == 1
    assert calls == ["check_comments"]


def test_main_stops_before_pytest_when_canon_summary_fails(monkeypatch):
    calls = _stub_pre_push_steps(monkeypatch, canon=1)
    assert pre_push.main() == 1
    assert calls == ["check_comments", "check_canon_summary"]


def test_main_runs_all_steps_in_order_when_all_pass(monkeypatch):
    calls = _stub_pre_push_steps(monkeypatch)
    assert pre_push.main() == 0
    assert calls == ["check_comments", "check_canon_summary", "pytest_suite"]


def test_run_check_canon_summary_invokes_script(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=1)

    monkeypatch.setattr(pre_push.subprocess, "run", fake_run)
    assert pre_push.run_check_canon_summary(cwd=tmp_path) == 1
    assert calls == [[sys.executable, str(pre_push.CHECK_CANON_SUMMARY_SCRIPT)]]
```

- [ ] **Step 2: テストを実行する**

Run: `py -3.13 -m pytest scripts -q`
Expected: `test_update_does_not_hide_missing_section` だけ FAIL（現実装は `--update` 時に見出し欠落があっても 0 を返す）。それ以外は PASS。ほかに落ちるものがあれば、テストか実装のどちらが間違っているかを確かめてから進む。

- [ ] **Step 3: `--update` で見出し欠落を見逃さないようにする**

`scripts/check_canon_summary.py` の `main()` 末尾の `if update:` ブロックの `return 0` を次に変える:

```python
        # 見出しや抜粋元が見つからない節は sha を貼り直せない。0 を返すと、節の改名・削除を
        # --update で黙って通してしまう。
        return 1 if failed else 0
```

（`failed` は `--update` 時には `extract_section` のエラーと件数不一致でだけ立つ。sha のずれは `--update` の対象なので立たない。）

- [ ] **Step 4: テストを通す**

Run: `py -3.13 -m pytest scripts -q`
Expected: 全 PASS。

- [ ] **Step 5: 実物で動作を確かめる**

Run: `py -3.13 scripts/check_canon_summary.py`
Expected: OK 4 行、exit 0。

- [ ] **Step 6: README の pre-push 節を実態に合わせる**

`README.md` の「開発フロー」節の次の 3 行:

```markdown
  毎回次を順に実行し、1 つでも失敗すれば push を中止する:
  `pytest scripts` → `pytest docs/_build` → `pytest pdf-to-svg` → `pytest graph-editor` →
  `pytest pdf-to-svg -m e2e` → `pytest graph-editor -m e2e`。
```

を次に置き換える:

```markdown
  毎回次を順に実行し、1 つでも失敗すれば push を中止する:
  `scripts/check_comments.py`(フルツリーのコメント規約検査) →
  `scripts/check_canon_summary.py`(`.claude/rules/design-canon-summary.md` が設計正典と
  同期しているかの検査。`.claude/` は git 管理外で CI では検査できず、ここが唯一のゲート。
  要約が無い環境ではスキップ) → `pytest scripts` → `pytest docs/_build` →
  `pytest pdf-to-svg` → `pytest graph-editor` → `pytest pdf-to-svg -m e2e` →
  `pytest graph-editor -m e2e`。
```

- [ ] **Step 7: コミットする**

```bash
git add scripts/check_canon_summary.py scripts/hooks/pre_push.py scripts/test_python_tools_scripts.py .gitignore docs/_build/md2html.py README.md
git commit -m "feat(scripts): 設計正典の要約の同期検査を pre-push に組み込み、--update で節の欠落を見逃さないようにし、単体テストと README の手順を足す"
```

`.gitignore` と `md2html.py` の変更（AGENTS.md への移行に伴う追従）も同じコミットに入れる。コミットメッセージの本文に 1 行で触れる:「あわせて AGENTS.md を追跡対象外にし、md2html.py のコメントの参照先を AGENTS.md に直す」。

---

### Task 2: monorepo の `check-canon-summary.mjs` と挙動を突き合わせる

**Files:**
- Read: `C:\Users\caads\workspace\scripts\check-canon-summary.mjs`
- Create（スクラッチ、コミットしない）: `<scratchpad>/canon_parity/` の入力ファイル群と比較スクリプト
- Modify（差があった場合のみ・ユーザー確認後）: `scripts/check_canon_summary.py` と monorepo `scripts/check-canon-summary.mjs` のどちらか、または両方

**Interfaces:**
- Consumes: Task 1 のテストで固めた `check_canon_summary.py` の挙動。
- Produces: 差の一覧（無ければ「差なし」）。

- [ ] **Step 1: 同じ入力で両方を実行する比較スクリプトを書く**

スクラッチに `canon_parity.py` を作る。一時ディレクトリに正典と要約を置き、Python 版は `check_canon_summary.ROOT` / `SUMMARY` を差し替えて `main()` を呼ぶ。JS 版は `.mjs` を一時ディレクトリの `scripts/` へコピーして `node scripts/check-canon-summary.mjs` を実行する（`.mjs` の `ROOT` がスクリプト位置から決まるかを先に読んで確かめ、決まらない場合は環境変数や引数の渡し方を合わせる）。比べるのは終了コードと、OK / NG の行の数と種類。入力ケース:

1. 同期済み（LF）
2. 同期済み（CRLF）
3. 節の本文を 1 行変更
4. 行末空白と末尾空行だけ追加
5. 「却下」節に項目を 1 つ追加
6. 節の見出しを改名
7. 節の本文に `\u2028`（LINE SEPARATOR）を含む行
8. 節の本文に `\x0c`（改ページ）を含む行
9. `--update` 付きで 3 と 6

- [ ] **Step 2: 実行して差を記録する**

Run: `py -3.13 <scratchpad>/canon_parity.py`
Expected: 1〜6 は一致。7・8 は `splitlines()` と `/\r?\n/` の違いで sha がずれる可能性がある（読み比べで見つけた差）。9 の 6 は Task 1 Step 3 の修正で Python 版だけ 1 を返すので、JS 版との差になる。

- [ ] **Step 3: 差の扱いをユーザーに確認する**

差ごとに「どちらに揃えるか」を提案してユーザーに確認する。推奨:
- 行の分割（7・8）: Python 版を `text.split("\n")` + 各行の `\r` 除去に変えて JS 版に揃える（正典は Markdown で、`\u2028` を行区切りとみなす理由が無い）。Task 1 のテストに `\u2028` を含むケースを 1 本足す。
- `--update` 時の見出し欠落（9 の 6）: JS 版にも同じ修正を入れる。

monorepo 側を変える場合は、monorepo の未コミット変更（`package.json` / `.gitignore` / 生成 HTML 2 枚 / `scripts/check-canon-summary.mjs` 自体が未追跡）をどう扱うか（`.mjs` と `package.json` だけコミットするか、monorepo の作業の持ち主に任せるか）もあわせて確認する。**確認が取れるまで monorepo は変更しない。**

- [ ] **Step 4: 確認どおりに揃える**

python-tools 側を変えたら `py -3.13 -m pytest scripts -q` を通して 1 コミットにする:

```bash
git add scripts/check_canon_summary.py scripts/test_python_tools_scripts.py
git commit -m "fix(scripts): 要約の同期検査の行分割を monorepo の check-canon-summary.mjs と揃える"
```

差が無かった場合は、このステップを飛ばし、結果（差なし）だけを最終報告に書く。

---

### Task 3: 不安定な pdf-to-svg の E2E を再現して原因を確定し、直す

**Files:**
- Read: `pdf-to-svg/test/test_pdftosvg_app_flow_e2e.py`（`_goto_step3` 484 行付近、`test_undo_after_typing_a_word_then_placing_a_cover_undoes_the_cover` 656 行付近）、`pdf-to-svg/resources/web/app.js`（手順 3 の描画とドラッグ処理）
- Create（スクラッチ、コミットしない）: 反復実行スクリプト、トレースと失敗時スクリーンショット
- Modify: 原因に応じて `pdf-to-svg/test/test_pdftosvg_app_flow_e2e.py` または `pdf-to-svg/resources/web/*.js`

**Interfaces:**
- Consumes: なし。
- Produces: 原因の記録と修正。

- [ ] **Step 1: 失敗を集める反復実行を用意する**

スクラッチに `e2e_loop.py` を作る。`py -3.13 -m pytest pdf-to-svg -m e2e -q -p no:cacheprovider` を**直列に** 10 回実行し、各回の失敗テスト名と失敗行をログへ追記する。負荷の条件を揃えるため、同時に `py -3.13 -m pytest graph-editor -q` を**別プロセスで 1 本だけ**回す版（pre-push で pdf-to-svg の単体テストと graph-editor の単体テストの直後に E2E が走る負荷を再現する）と、回さない版の両方を用意する。E2E 同士は並走させない。

Run: `py -3.13 <scratchpad>/e2e_loop.py --load` と `py -3.13 <scratchpad>/e2e_loop.py`
Expected: 負荷ありで 1 回以上失敗が出る。10 回で 1 回も出なければ回数を 30 に増やす。それでも出なければ、pre-push 一式（`py -3.13 scripts/hooks/pre_push.py`）を 5 回回して集める。

- [ ] **Step 2: 失敗したテストにトレースを付けて再現する**

Step 1 で失敗したテストについて、`e2e_page` と同じ起動のまま Playwright のトレース（`context.tracing.start(screenshots=True, snapshots=True)`）を取る一時版をスクラッチに作り、失敗時にトレースを保存する。見るもの:
- H1: ドラッグ時点の `#trim-stage svg` の位置と、`bounding_box()` を読んだ時点の位置がずれていないか（描き直し・パネルの展開・画像の読み込みでレイアウトが動いていないか）。
- H2: 失敗時に前のテストの文書・辞書・上書きが残っていないか（`reset_session` の後の `state`）。
- H3: `click` が時間切れになった要素が、無効状態・覆い（モーダルやトースト）の下・画面外のどれだったか。

- [ ] **Step 3: 原因を記録してユーザーに報告する**

確定した原因（H1〜H3 のどれか、または別の原因）を、根拠（トレースのどの時点で何が起きたか）とあわせて報告する。直し方がテストの待ち合わせで済むか、画面側（`app.js`）の不具合かで分岐する:
- テストの待ち合わせで済む場合（例: H1 なら、ドラッグ前に `#trim-stage svg` の `bounding_box()` が 2 回続けて同じ値になるまで待つ補助関数 `_stable_box(locator)` を足し、同じパターンの全テストで使う）→ Step 4 へ進む。
- 画面側の不具合の場合（例: 利用者の操作でも起きうる競合）→ 修正方針をユーザーに提示し、承認を得てから Step 4 へ進む。

- [ ] **Step 4: 直して反復で確かめる**

修正後、Step 1 の反復（負荷あり 30 回）で失敗が 0 回であることを確かめる。

Run: `py -3.13 <scratchpad>/e2e_loop.py --load --runs 30`
Expected: 失敗 0 回。

- [ ] **Step 5: コミットする**

```bash
git add pdf-to-svg/test/test_pdftosvg_app_flow_e2e.py   # 画面側を直した場合は該当ファイルも
git commit -m "fix(pdf-to-svg): <確定した原因> で E2E の上書き配置・クリックが負荷時に失敗するのを直す"
```

メッセージの `<確定した原因>` は Step 3 で確定した原因の一文に置き換える（例: 「手順 3 の図のレイアウトが確定する前にドラッグ座標を読んでいた」）。画面側を直して利用者から見える挙動が変わった場合は、設計書・仕様一覧の該当箇所と `pdf-to-svg_設計.html` も同じコミットで更新する。
