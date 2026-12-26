"""JS の if / for / while / do / else の本体が波括弧で囲まれているかの検査。

コーディング規範の「1 行の ``if`` でも ``{}``」を機械で守らせる。本リポは Node の lint 基盤を持たないので、構文木でなく字句で判定する。
文字列・テンプレートリテラル・コメント・正規表現リテラルを読み飛ばしたうえで、制御構文の
キーワードの後ろ(``(...)`` があればその後ろ)が ``{`` で始まらないものを違反とする。

字句だけで見るので、次の割り切りがある。

- ``/`` が正規表現か割り算かは、直前の字句で決める(``)`` ``]`` 識別子 数値の後ろなら割り算)。
  ``if (a) /re/.test(s)`` のような書き方は取り違えるが、その形自体が違反なので困らない。
- プロパティ名・メソッド名としての ``if`` / ``for`` 等(``obj.if`` ``{ if: 1 }``)は数えない。

対象は ``graph-editor/resources/web`` と ``pdftosvg/resources/web`` の git 管理下の
``.js`` / ``.cjs`` / ``.mjs``(``*.min.js`` を除く)。違反を ``path:line`` で出し、1 件でも
あれば終了コード 1 を返す。pre-push(``scripts/hooks/pre_push.py``)が呼ぶ。

実行: ``.venv/Scripts/python.exe scripts/check_blocks.py``
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_TARGET_DIRS = ("graph-editor/resources/web", "pdftosvg/resources/web")
_TARGET_SUFFIXES = (".js", ".cjs", ".mjs")

# 後ろに `(...)` を取ってから本体が来るキーワード。
_PAREN_KEYWORDS = frozenset({"if", "for", "while"})

# この字句の直後の `/` は正規表現リテラルの始まり(式の途中ではない)。
_REGEX_AFTER_WORDS = frozenset(
    {
        "return",
        "typeof",
        "case",
        "do",
        "else",
        "in",
        "of",
        "new",
        "delete",
        "void",
        "throw",
        "yield",
        "await",
    }
)


@dataclass(frozen=True)
class _Violation:
    line: int
    keyword: str


@dataclass(frozen=True)
class _Token:
    text: str
    line: int


# ── 字句の切り出し ──


def _skip_string(src: str, i: int, quote: str) -> int:
    """`i` は開きクォートの位置。閉じクォートの次の位置を返す。"""
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == quote or c == "\n":
            return i + 1
        i += 1
    return i


def _skip_template(src: str, i: int) -> int:
    """`i` は開きバッククォートの位置。`${ ... }` の入れ子を数え、閉じの次の位置を返す。"""
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "`":
            return i + 1
        if src.startswith("${", i):
            i = _skip_braced_expr(src, i + 2)
            continue
        i += 1
    return i


def _skip_braced_expr(src: str, i: int) -> int:
    """テンプレートの `${` の直後から、対応する `}` の次の位置を返す。"""
    depth = 1
    prev: str | None = None
    while i < len(src):
        text, i = _next_token(src, i, prev)
        if text == "{":
            depth += 1
        elif text == "}":
            depth -= 1
            if depth == 0:
                return i
        prev = text or prev
    return i


def _skip_regex(src: str, i: int) -> int:
    """`i` は開き `/` の位置。文字クラス `[...]` の中の `/` は閉じに数えない。"""
    i += 1
    in_class = False
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n":
            return i
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "/":
            i += 1
            while i < len(src) and (src[i].isalnum() or src[i] == "_"):
                i += 1
            return i
        i += 1
    return i


def _regex_allowed(prev: str | None) -> bool:
    """直前の字句が `prev` のとき、続く `/` は正規表現の始まりか (そうでなければ割り算)。"""
    if prev is None or prev in _REGEX_AFTER_WORDS:
        return True
    return not (prev in (")", "]", "}") or prev[0].isalnum() or prev[0] in "_$")


def _next_token(src: str, i: int, prev: str | None) -> tuple[str | None, int]:
    """`i` から 1 つ読み、(字句, 次の位置) を返す。空白とコメントの字句は `None`。

    文字列・テンプレート・正規表現は中身を捨て、`"str"` という 1 字句にする(式の値として並びに
    残すため)。`prev` は直前の字句。
    """
    c = src[i]
    if c.isspace():
        return None, i + 1
    if src.startswith("//", i):
        end = src.find("\n", i)
        return None, len(src) if end == -1 else end
    if src.startswith("/*", i):
        end = src.find("*/", i + 2)
        return None, len(src) if end == -1 else end + 2
    if c in "'\"":
        return '"str"', _skip_string(src, i, c)
    if c == "`":
        return '"str"', _skip_template(src, i)
    if c == "/" and _regex_allowed(prev):
        return '"str"', _skip_regex(src, i)
    end = i + 1
    if c.isalnum() or c in "_$":
        while end < len(src) and (src[end].isalnum() or src[end] in "_$"):
            end += 1
    return src[i:end], end


def _tokenize(src: str) -> list[_Token]:
    """コメントと空白を除いた字句の列を、行番号つきで返す。"""
    tokens: list[_Token] = []
    i, line = 0, 1
    while i < len(src):
        prev = tokens[-1].text if tokens else None
        text, end = _next_token(src, i, prev)
        if text is not None:
            tokens.append(_Token(text, line))
        line += src.count("\n", i, end)
        i = end
    return tokens


# ── 判定 ──


def _matching_paren(tokens: list[_Token], i: int) -> int:
    """`tokens[i]` は `(`。対応する `)` の添字を返す。見つからなければ末尾。"""
    depth = 0
    for j in range(i, len(tokens)):
        if tokens[j].text == "(":
            depth += 1
        elif tokens[j].text == ")":
            depth -= 1
            if depth == 0:
                return j
    return len(tokens) - 1


def _is_statement_keyword(tokens: list[_Token], i: int) -> bool:
    """プロパティ名(`obj.if` / `{ if: 1 }`)としての出現を除く。"""
    prev = tokens[i - 1].text if i > 0 else ""
    nxt = tokens[i + 1].text if i + 1 < len(tokens) else ""
    return prev != "." and nxt != ":"


def find_violations(src: str) -> list[_Violation]:
    tokens = _tokenize(src)
    found: list[_Violation] = []

    # `do` の本体の終わり(`}` か `;`)の直後に来る `while` は do-while の尾なので本体を持たない。
    do_tails: set[int] = set()

    for i, tok in enumerate(tokens):
        kw = tok.text
        if kw not in _PAREN_KEYWORDS and kw not in ("else", "do"):
            continue
        if not _is_statement_keyword(tokens, i):
            continue
        if kw == "while" and i in do_tails:
            continue

        body = i + 1
        if kw in _PAREN_KEYWORDS:
            if body < len(tokens) and tokens[body].text == "await":
                body += 1
            if body >= len(tokens) or tokens[body].text != "(":
                continue
            body = _matching_paren(tokens, body) + 1

        if body >= len(tokens):
            continue
        head = tokens[body].text
        if kw == "else" and head == "if":
            continue
        if kw == "do":
            do_tails.add(_do_tail_index(tokens, body))
        if head != "{":
            found.append(_Violation(tok.line, kw))
    return found


def _do_tail_index(tokens: list[_Token], body: int) -> int:
    """`do` の本体の始まり `body` から、後ろに続く `while` の添字を返す。"""
    if tokens[body].text == "{":
        depth = 0
        for j in range(body, len(tokens)):
            if tokens[j].text == "{":
                depth += 1
            elif tokens[j].text == "}":
                depth -= 1
                if depth == 0:
                    return j + 1
        return len(tokens)
    for j in range(body, len(tokens)):
        if tokens[j].text == ";":
            return j + 1
    return len(tokens)


# ── 入口 ──


def _target_files(root: Path) -> list[Path]:
    """git 管理下の対象ファイル。git が使えない(テストの一時ディレクトリなど)ときは走査する。"""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", *_TARGET_DIRS],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
        paths = [root / p for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        paths = [
            p
            for d in _TARGET_DIRS
            if (root / d).is_dir()
            for p in (root / d).rglob("*")
        ]
    return sorted(
        p
        for p in paths
        if p.is_file()
        and p.suffix in _TARGET_SUFFIXES
        and not p.name.endswith(".min.js")
    )


def main(argv: list[str] | None = None, *, root: Path = _ROOT) -> int:
    del argv
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    files = _target_files(root)
    if not files:
        print(f"[check_blocks] 対象が 0 件です。場所を確かめてください: {_TARGET_DIRS}")
        return 1
    total = 0
    for path in files:
        rel = path.relative_to(root).as_posix()
        for v in find_violations(path.read_text(encoding="utf-8-sig")):
            print(f"{rel}:{v.line}: `{v.keyword}` の本体を波括弧で囲んでいない")
            total += 1
    if total:
        print(
            f"[check_blocks] 違反 {total} 件。制御構文の本体は 1 行でも {{}} で囲んでください。"
        )
        return 1
    print(f"[check_blocks] OK ({len(files)} 件)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
