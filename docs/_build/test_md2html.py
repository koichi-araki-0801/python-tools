# -*- coding: utf-8 -*-
"""md2html.py の HTML コメント除去・script 終端エスケープの単体テスト。

実行: `python -m pytest docs/_build/test_md2html.py`。
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import md2html  # noqa: E402


def test_strip_comments_removes_midline_outside_fence():
    # 行頭に限らず行中のコメントも除去する。
    body = "before <!-- drop me --> after"
    assert md2html._strip_comments(body) == "before  after"


def test_strip_comments_keeps_backtick_fence_content():
    body = "```\nkept <!-- inside --> as is\n```"
    assert md2html._strip_comments(body) == body


def test_strip_comments_keeps_tilde_fence_content():
    # ~~~ フェンスも ``` と同様に保護対象。
    body = "~~~\nkept <!-- inside --> as is\n~~~"
    assert md2html._strip_comments(body) == body


def test_strip_comments_spans_multiple_lines():
    body = "head <!-- line1\nline2 --> tail"
    assert md2html._strip_comments(body) == "head  tail"


def test_strip_comments_leaves_unclosed_comment_visible():
    # 閉じていないコメントは除去しない（読者にリテラル表示される現行挙動を維持）。
    body = "tail <!-- unclosed to eof\nnext line"
    assert md2html._strip_comments(body) == body


def test_script_close_re_is_case_insensitive():
    js = 'document.write("</SCRIPT>"); document.write("</script>");'
    out = md2html._SCRIPT_CLOSE_RE.sub("<\\/", js)
    assert "</SCRIPT>" not in out
    assert "</script>" not in out
    assert out == 'document.write("<\\/SCRIPT>"); document.write("<\\/script>");'


def test_parse_frontmatter_names_the_source_on_invalid_yaml():
    import pytest

    bad = "---\ntitle: [unclosed\n---\nbody\n"
    with pytest.raises(ValueError, match=r"^設計書\.md: front-matter"):
        md2html.parse_frontmatter(bad, src_name="設計書.md")


def test_audience_of_tolerates_yaml_bool_value(tmp_path):
    src = tmp_path / "設計書.md"
    # YAML は `yes` を bool にする。文字列として扱えず落ちるのではなく名前推定へ倒す
    assert md2html.audience_of(src, {"audience": True}) == "spec"
    assert (
        md2html.audience_of(tmp_path / "操作手順書.md", {"audience": True}) == "guide"
    )


def test_page_embeds_canonical_stamp(tmp_path):
    # HTML だけを配ることがあるので、原稿の場所と生成日を末尾に必ず入れる
    out = tmp_path / "stamp.html"
    md2html._page("刻印テスト", "book-guide", "", "<p>本文</p>", False, out, [])
    html = out.read_text(encoding="utf-8")
    assert "この文書の正典は python-tools リポジトリ" in html
    assert "生成日:" in html


def test_callout_keeps_lists_as_lists(tmp_path):
    body = "> [!INFO] 次の点が違います。\n> - 一つめ\n> - 二つめ\n>\n> 続きの段落"
    html, _toc = md2html._render_markdown(body, 0, tmp_path, [], "x.md")
    assert html == (
        '<div class="callout callout-INFO"><span class="callout-tag">INFO</span>'
        "次の点が違います。<ul><li>一つめ</li><li>二つめ</li></ul>続きの段落</div>"
    )


def test_toc_drops_markdown_marks(tmp_path):
    _html, toc = md2html._render_markdown(
        "## 3.1 `a.py` の **表**", 0, tmp_path, [], "x"
    )
    assert [text for *_rest, text in toc] == ["3.1 a.py の 表"]
