# -*- coding: utf-8 -*-
"""公開名 (`_` で始まらないモジュール直下の名前) が使われていることの検査。

実行: `.venv/Scripts/python.exe -m pytest scripts -q`。

`git ls-files` の `.py` (`local-only/` と、python-tools の外のフォルダを除く) のうち本番モジュールで定義した公開名が、
ほかの本番モジュール・テスト・`.spec`・`pyproject.toml` の `[project.scripts]` の
どこからも参照されていなければ失敗する。外から使わない名前は `_` を付けて非公開にする。

参照として数える形:

  - 静的 import (`import a.b` / `from a import b` / 相対 import) と、その先の属性参照
  - `importlib` の 2 形 (`spec_from_file_location` で読む補助関数、`import_module` に
    dotted 名を渡す補助関数) で束縛した名前の属性参照
  - `getattr(M, "x")` / `monkeypatch.setattr(M, "x", v)` のように第 2 引数が文字列の呼び出し
  - `"pkg.mod.x"` の dotted 文字列

`.py` 以外のファイル (HTML・Markdown など) に同じ単語があっても参照に数えない。
"""

import ast
import pathlib
import re
import subprocess
import sys
import tomllib

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

sys.path.insert(0, str(_REPO_ROOT / "scripts" / "lib"))
import dev_projects  # noqa: E402

_DOTTED_RE = re.compile(r"[A-Za-z_][\w.]*\.[A-Za-z_]\w*")

# エントリポイントとして外から呼ばれる名前。
_ALLOWED_NAMES = frozenset({"main"})

# 個別に公開のまま残す (path, name)。
# `render_markdown` は workspace 側の写しのテスト (`docs/_build/test_md2html.py`) が呼ぶ。
# `REPO_CONFIGS` は monorepo の `scripts/check-comments.py` と共通の設定表の名前。
# 対で保守するファイルは名前を両側でそろえるので、このリポジトリの中で参照が無くても公開に残す。
_ALLOWED_PAIRS = frozenset(
    {
        ("docs/_build/md2html.py", "render_markdown"),
        ("scripts/check_comments.py", "REPO_CONFIGS"),
    }
)


# ── ファイルの分類 ──
def _is_test(p):
    return "test" in p.parts or p.name.startswith("test_") or p.name == "conftest.py"


def _dotted_candidates(p):
    """`a/b/c.py` を指しうる dotted 名 (`a.b.c` / `b.c` / `c`)。"""
    parts = list(p.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return {".".join(parts[i:]) for i in range(len(parts))}


def _common_prefix(p, q):
    n = 0
    for a, b in zip(p.parts, q.parts):
        if a != b:
            break
        n += 1
    return n


def _defined_names(tree):
    """モジュール直下の def / class / 代入で定義した名前。"""
    names = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(n.name)
        elif isinstance(n, ast.Assign):
            names += [tg.id for tg in n.targets if isinstance(tg, ast.Name)]
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            names.append(n.target.id)
    return list(dict.fromkeys(names))


# ── AST の小道具 ──
def _resolve_from(node, q):
    """`from M import ...` の `M` を、相対 import ならファイルの位置から dotted 名にする。"""
    if node.level:
        base = list(q.parent.parts)
        for _ in range(node.level - 1):
            base = base[:-1]
        return ".".join(base + ([node.module] if node.module else []))
    return node.module or ""


def _strconsts(node):
    return [
        n.value
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def _call_name(c):
    f = c.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return ""


def _is_func(n):
    return isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))


# ── リポジトリ全体の参照解決 ──
class _Repo:
    def __init__(self, root):
        self.root = root
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
        ).stdout
        # 会社の複製に同居する別のツールのフォルダは検査しない (`dev_projects.OWN_DIRS`)。
        tracked = [
            f
            for f in out.decode("utf-8").split("\0")
            if f and dev_projects.is_own_path(f)
        ]
        self.files = [
            pathlib.Path(f)
            for f in tracked
            if f.endswith(".py") and not f.startswith("local-only")
        ]
        self.specs = [pathlib.Path(f) for f in tracked if f.endswith(".spec")]
        self.tomls = [pathlib.Path(f) for f in tracked if f.endswith("pyproject.toml")]
        self.src = [p for p in self.files if not _is_test(p)]
        self.cand = {p: _dotted_candidates(p) for p in self.files}
        self._trees = {}

    def tree(self, p):
        if p not in self._trees:
            text = (self.root / p).read_text(encoding="utf-8-sig", errors="replace")
            self._trees[p] = ast.parse(text)
        return self._trees[p]

    def resolve(self, modname, q, prefer_other=False):
        """dotted 名 `modname` を `q` から見たファイルに解決する。

        同名の候補が複数あれば、`q` と同じトップディレクトリのもの、その中でパスの共通部分が
        長いものを選ぶ。`prefer_other` は別トップディレクトリのものを先に選ぶ
        (`import_module` で隣のプロジェクトを読む補助関数のため)。
        """
        hits = [p for p in self.files if modname in self.cand[p]]
        if not hits:
            return None
        if prefer_other:
            oth = [p for p in hits if p.parts[0] != q.parts[0]]
            if oth:
                hits = oth
        same = [p for p in hits if p.parts[0] == q.parts[0]]
        pool = same or hits
        return max(pool, key=lambda p: _common_prefix(p, q))

    def guess_file(self, consts, q):
        """文字列定数から `spec_from_file_location` の読み込み先を推定する。"""
        pys = {pathlib.PurePath(c).name for c in consts if c.endswith(".py")}
        words = set()
        for c in consts:
            words |= set(re.split(r"[\\/]", c))
        cands = [p for p in self.files if p.name in pys and p != q]
        if not cands:
            return None

        def score(p):
            return (
                sum(1 for part in p.parts[:-1] if part in words),
                p.parts[0] == q.parts[0],
            )

        return max(cands, key=score)

    def _static_imports(self, tree, q, out, bound):
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                mod = _resolve_from(n, q)
                target = self.resolve(mod, q) if mod else None
                for al in n.names:
                    sub = self.resolve(f"{mod}.{al.name}", q) if mod else None
                    if sub is not None and sub != target:
                        bound[al.asname or al.name] = sub
                    elif target is not None:
                        out.add((target, al.name))
            elif isinstance(n, ast.Import):
                for al in n.names:
                    f = self.resolve(al.name, q)
                    if f is not None:
                        bound[al.asname or al.name] = f

    def _importlib_bindings(self, tree, q, bound):
        """`importlib` で読んだモジュールを束縛した名前を `bound` に足す。"""
        toplevel_consts = {}
        for n in tree.body:
            if isinstance(n, ast.Assign):
                for tg in n.targets:
                    if isinstance(tg, ast.Name):
                        toplevel_consts[tg.id] = _strconsts(n.value)
        scopes = [tree] + [n for n in ast.walk(tree) if _is_func(n)]
        func_target = {}
        func_dotted = set()
        for sc in scopes:
            if sc is tree:
                body_nodes = [
                    m
                    for s in tree.body
                    if not isinstance(
                        s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    )
                    for m in ast.walk(s)
                ]
            else:
                body_nodes = list(ast.walk(sc))
            calls = {_call_name(m) for m in body_nodes if isinstance(m, ast.Call)}
            has_spec = "spec_from_file_location" in calls
            has_imp = "import_module" in calls
            if not has_spec and not has_imp:
                continue
            consts = []
            for m in body_nodes:
                if isinstance(m, ast.Constant) and isinstance(m.value, str):
                    consts.append(m.value)
                if isinstance(m, ast.Name) and m.id in toplevel_consts:
                    consts += toplevel_consts[m.id]
            tgt = self.guess_file(consts, q) if has_spec else None
            for m in body_nodes:
                if not (isinstance(m, ast.Assign) and isinstance(m.value, ast.Call)):
                    continue
                if _call_name(m.value) != "module_from_spec" or tgt is None:
                    continue
                for tg in m.targets:
                    if isinstance(tg, ast.Name):
                        bound[tg.id] = tgt
            if sc is not tree:
                if has_imp:
                    func_dotted.add(sc.name)
                if tgt is not None:
                    func_target[sc.name] = tgt
        # 補助関数の戻り値を代入した名前 (`m = _load("a.b")` / `m = _load_x()`)
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)):
                continue
            if not isinstance(n.value.func, ast.Name):
                continue
            fn = n.value.func.id
            args = n.value.args
            tgt = None
            if (
                fn in func_dotted
                and args
                and isinstance(args[0], ast.Constant)
                and isinstance(args[0].value, str)
            ):
                tgt = self.resolve(args[0].value, q, prefer_other=True)
            elif fn in func_target:
                tgt = func_target[fn]
            if tgt is None:
                continue
            for tg in n.targets:
                if isinstance(tg, ast.Name):
                    bound[tg.id] = tgt

    def _uses(self, tree, q, out, bound):
        for n in ast.walk(tree):
            # 属性参照 `M.x` / `pkg.M.x`
            if isinstance(n, ast.Attribute):
                chain = []
                cur = n
                while isinstance(cur, ast.Attribute):
                    chain.append(cur.attr)
                    cur = cur.value
                if isinstance(cur, ast.Name):
                    chain.append(cur.id)
                    chain.reverse()
                    for i in range(1, len(chain)):
                        pre = ".".join(chain[:i])
                        if pre in bound:
                            out.add((bound[pre], chain[i]))
            # getattr(M, "x") / monkeypatch.setattr(M, "x", v) / patch.object(M, "x")
            if (
                isinstance(n, ast.Call)
                and len(n.args) >= 2
                and isinstance(n.args[0], ast.Name)
                and n.args[0].id in bound
                and isinstance(n.args[1], ast.Constant)
                and isinstance(n.args[1].value, str)
            ):
                out.add((bound[n.args[0].id], n.args[1].value))
            # "pkg.mod.x" の文字列形
            if (
                isinstance(n, ast.Constant)
                and isinstance(n.value, str)
                and _DOTTED_RE.fullmatch(n.value)
            ):
                mod, _, name = n.value.rpartition(".")
                f = self.resolve(mod, q)
                if f is not None:
                    out.add((f, name))

    def refs_from(self, q):
        """`q` から参照される (モジュールのファイル, 名前) の集合。"""
        out = set()
        bound = {}
        tree = self.tree(q)
        self._static_imports(tree, q, out, bound)
        self._importlib_bindings(tree, q, bound)
        self._uses(tree, q, out, bound)
        return out

    def entry_point_refs(self):
        refs = set()
        for t in self.tomls:
            data = tomllib.loads((self.root / t).read_text(encoding="utf-8"))
            for v in data.get("project", {}).get("scripts", {}).values():
                mod, _, fn = v.partition(":")
                f = self.resolve(mod, t)
                if f is not None:
                    refs.add((f, fn))
        return refs

    def unreferenced(self):
        refs = self.entry_point_refs()
        for q in self.files + self.specs:
            refs |= self.refs_from(q)
        found = []
        for p in self.src:
            for nm in _defined_names(self.tree(p)):
                if nm.startswith("_") or nm in _ALLOWED_NAMES:
                    continue
                key = (p.as_posix(), nm)
                if key in _ALLOWED_PAIRS or (p, nm) in refs:
                    continue
                found.append(f"{key[0]}:{nm}")
        return found


def test_no_unreferenced_public_names():
    assert _Repo(_REPO_ROOT).unreferenced() == []


def test_tree_parses_file_with_bom(tmp_path):
    """BOM 付きの `.py` も読める。Python 自身は BOM 付きのソースを実行できるので、ここで落ちると
    リポジトリに BOM 付きの `.py` が 1 つあるだけで検査全体が止まる (Windows のエディタは BOM を付けがち)。
    """
    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbfdef f():\n    pass\n")
    repo = _Repo.__new__(_Repo)
    repo.root = tmp_path
    repo._trees = {}
    assert _defined_names(repo.tree(pathlib.Path("bom.py"))) == ["f"]


def test_repo_reads_only_folders_this_repo_owns(tmp_path):
    """会社の複製に同居する python-tools の外のフォルダ (Jinja2/ など) は検査しない。"""
    for rel in ("a.py", "scripts/b.py", "Jinja2/c.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("def f():\n    pass\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    assert sorted(p.as_posix() for p in _Repo(tmp_path).files) == [
        "a.py",
        "scripts/b.py",
    ]
