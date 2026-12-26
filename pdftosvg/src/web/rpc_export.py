"""手順 4「書き出し」の RPC: SVG・ZIP・PDF と、保存するファイル名。"""

from __future__ import annotations

import base64
import io
import re
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Callable, Dict, Optional

import config
from engine import pdf_engine
from engine.pdf_engine import PdfWriter
from export import pdf_fonts
from export.pdf_layout import page_to_pdf_spec
from export.svg_exporter import ExportReport, page_to_svg

from web.rpc_common import PdfJob, WebSession, int_arg, page_arg, parse_clip

# ---- 書き出しファイル名 (利用者の名前を整えるのはサーバだけ。画面に同じ規則を持たない) ----
_FILE_NAME_MAX = 116  # 利用者の名前の上限 (".pdf" を足して 120 文字)
_FILE_NAME_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
# Windows がファイル名に使わせない装置名 (大文字小文字を問わない)。
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)


def _trim_name(s: str) -> str:
    """前後の空白と末尾のピリオドを落とす (Windows は末尾のピリオドと空白を黙って消す)。"""
    s = s.strip()
    while s.endswith("."):
        s = s[:-1].rstrip()
    return s


def _clean_name(user: object, ext: str) -> str:
    """利用者の名前から拡張子 ``ext`` と使えない文字を除く。文字列でなければ空にする。"""
    if not isinstance(user, str):
        return ""
    s = _trim_name(user)  # 前後の空白で拡張子の判定を外さないよう、先に落とす
    if s.lower().endswith(ext):
        s = s[: -len(ext)]
    s = _trim_name(_FILE_NAME_BAD.sub("_", s))
    return _trim_name(s[:_FILE_NAME_MAX])


def _avoid_reserved(name: str) -> str:
    return "_" + name if name.upper() in _RESERVED_NAMES else name


# ---- 書き出し (SVG 文字列を返す。ファイルの保存はブラウザが行う) ----
def _rpc_exportSvg(s: WebSession, args: dict) -> dict:
    """指定ページの SVG 文字列と推奨ファイル名を返す (annotate なし=書き出し用。``page_to_svg`` の docstring 参照)。

    ``clip`` があれば ``_fig<k>``、``grayscale`` なら ``_gray`` をファイル名に足す。
    Downloads でカラー版の ``_p<N>.svg`` と衝突させないため。利用者の名前 ``name`` は、
    ``nameAs`` が ``"file"`` ならそのままファイル名に、``"prefix"`` (既定) なら元ファイル名の
    代わりに使う。整えて空になる名前は無いものとして扱う。
    """
    pg = page_arg(s, args)
    d = s.doc(int(args["fileIndex"]))
    pi = int(args["pageInFile"])
    grayscale = bool(args.get("grayscale"))
    clip = parse_clip(args, pg)
    name_as = args.get("nameAs", "prefix")
    if name_as not in ("file", "prefix"):
        raise ValueError(f"nameAs の指定が正しくありません: {name_as}")
    user = _clean_name(args.get("name"), ".svg")
    name = f"{user or Path(d.source_path).stem}_p{pi + 1}"
    if clip is not None:
        name += f"_fig{int_arg(args.get('figIndex', 1))}"
    if grayscale:
        name += "_gray"
    if user and name_as == "file":
        name = _avoid_reserved(user)
    report = ExportReport()
    svg = page_to_svg(pg, grayscale=grayscale, clip=clip, report=report)
    return {"svg": svg, "name": name + ".svg", "coverFallback": report.cover_fallback}


# ---- ZIP 集約 (複数 SVG の一括保存) ----
def _unique_entry_name(name: str, used: set[str]) -> str:
    """ZIP 内で一意なエントリ名を返し、``used`` へ登録する。

    推奨ファイル名は ``<元ファイル名>_pN.svg`` なので、**同名の PDF を複数選ぶと名前が
    丸ごと重なる**。``zipfile`` は同名エントリを警告だけで受け入れてしまい、展開時に
    片方が失われるため、拡張子の手前へ ``_2`` から始まる連番を足して避ける。Windows は大文字と
    小文字を区別しないので、小文字にそろえて比べる。
    """
    if name.lower() not in used:
        used.add(name.lower())
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:  # 拡張子が無い名前は末尾へ足す
        stem, ext = name, ""
    suffix = "." + ext if dot else ""
    n = 2
    while f"{stem}_{n}{suffix}".lower() in used:
        n += 1
    unique = f"{stem}_{n}{suffix}"
    used.add(unique.lower())
    return unique


def _rpc_zipEntries(_s: WebSession, args: dict) -> dict:
    """``{name, text}`` のリストを ZIP 1 本へ固め base64 で返す。

    複数 SVG を個別ダウンロードすると N 回の保存が走り、Edge の連続ダウンロード確認にも
    阻まれるため、標準ライブラリ ``zipfile`` でサーバ側集約する (追加依存なし)。進捗表示の
    ため SVG 変換自体はクライアントが ``exportSvg`` をページごとに呼び、集めた結果だけを
    ここへ渡す (ローカル HTTP なので往復コストは無視できる)。

    利用者の名前 ``name`` があれば、整えた ZIP のファイル名を ``name`` で返す
    (``grayscale`` なら ``_gray`` を挟む)。無ければ返さず、画面が既定の名前を付ける。
    """
    entries = args.get("entries") or []
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for e in entries:
            zf.writestr(_unique_entry_name(str(e["name"]), used), str(e["text"]))
    res = {
        "zipBase64": base64.b64encode(buf.getvalue()).decode("ascii"),
        "count": len(entries),
    }
    user = _clean_name(args.get("name"), ".svg")
    if user:
        res["name"] = user + ("_gray_svg.zip" if args.get("grayscale") else "_svg.zip")
    return res


# ---- PDF 書き出し (開始 -> ページ追加 -> 完了。PDF はサーバの一時フォルダに置く) ----
#
# PDF はブラウザから送り返させない (RPC の本文上限 `server.MAX_RPC_BYTES` を超えるため)。
# 1 回の `exportPdfAdd` は `server.lock` を握ったまま書くので、件数を絞って他の RPC を
# 長く待たせない。
_PDF_ITEMS_MAX = 200  # 1 回の exportPdfAdd で受け付けるページの数


def _pdf_file_name(user: Optional[str], stem: str, grayscale: bool) -> str:
    """書き出す PDF のファイル名。利用者の名前を整え、空なら ``<stem>_抽出`` にする。"""
    name = _clean_name(user, ".pdf")
    if not name:
        name = _clean_name(f"{stem}_抽出_gray" if grayscale else f"{stem}_抽出", ".pdf")
    return _avoid_reserved(name) + ".pdf"


def _pdf_job_arg(s: WebSession, args: dict) -> PdfJob:
    """``args["jobId"]`` が今の仕事を指すことを確かめて返す。"""
    job = s.pdf_job
    if job is None or args.get("jobId") != job.job_id:
        raise ValueError("PDF の書き出しが見つかりません。もう一度書き出してください。")
    return job


def _rpc_exportPdfBegin(s: WebSession, args: dict) -> dict:
    """PDF 書き出しの仕事を始める。前の仕事は捨てる。"""
    s.drop_pdf_job()
    folder = Path(tempfile.mkdtemp(prefix="pdf-export-", dir=config.run_tmp_dir()))
    s.pdf_job = PdfJob(uuid.uuid4().hex, bool(args.get("grayscale")), folder)
    return {"jobId": s.pdf_job.job_id}


def _pdf_items_arg(args: dict) -> list:
    items = args.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _PDF_ITEMS_MAX:
        raise ValueError(
            f"書き出すページの指定が正しくありません（1〜{_PDF_ITEMS_MAX} 件）。"
        )
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("書き出すページの指定が正しくありません。")
    return items


def _pdf_file_arg(s: WebSession, job: PdfJob, args: dict) -> int:
    """``fileIndex`` を確かめる。書きかけの別ファイルや、書き終えたファイルへの追加は誤り。"""
    fi = int_arg(args.get("fileIndex"))
    if not 0 <= fi < len(s.docs):
        raise ValueError(f"ファイルの指定が正しくありません: {fi}")
    if job.file_index is not None and fi != job.file_index:
        raise ValueError("前のファイルを書き終える前に、別のファイルが指定されました。")
    if job.file_index is None and fi in job.used_files:
        raise ValueError("書き終えたファイルが、もう一度指定されました。")
    return fi


def _rpc_exportPdfAdd(s: WebSession, args: dict) -> dict:
    """1 つの元ファイルのページを PDF へ足す。``last`` でそのファイルの PDF を書き終える。

    同じファイルの続きは同じ書き手へ足す。ページの指定は全件を描画命令にしてから足すので、
    途中の指定が誤っていれば 1 ページも足さない。``pages`` と ``coverFallback`` はこの回の分。
    ``name`` は ``last`` の回だけ読み、名前を決めるのは元ファイルの本数が分かる
    ``exportPdfEnd`` (2 本以上なら既定の名前)。
    """
    job = _pdf_job_arg(s, args)
    fi = _pdf_file_arg(s, job, args)
    items = _pdf_items_arg(args)
    if job.pages + len(items) > pdf_engine.MAX_PAGES:
        raise ValueError(
            f"1 つの PDF に書き出せるのは {pdf_engine.MAX_PAGES} ページまでです。"
        )
    report = ExportReport()
    specs = []
    for it in items:
        pi = int_arg(it.get("pageInFile"))
        if not 0 <= pi < len(s.doc(fi).pages):
            raise ValueError(f"ページの指定が正しくありません: {pi + 1}")
        pg = s.page(fi, pi)
        clip = parse_clip(it, pg)
        specs.append(
            page_to_pdf_spec(pg, grayscale=job.grayscale, clip=clip, report=report)
        )
    if job.writer is None:
        job.writer = PdfWriter(
            pdf_fonts.font_bytes, ink="k" if job.grayscale else "rgb"
        )
        job.file_index = fi
        job.used_files.add(fi)
    path = job.folder / f"{len(job.done)}.pdf"
    try:
        job.writer.add_pages(specs)
        if args.get("last"):
            job.writer.finish(path)
    except Exception:
        # 書きかけの書き手は中身が半端なので、仕事ごと捨てる (残すと続きを足せてしまう)。
        s.drop_pdf_job()
        raise
    job.pages += len(specs)
    if args.get("last"):
        job.writer.close()
        job.writer = None
        job.file_index = None
        job.pages = 0
        name = args.get("name")
        stem = Path(s.doc(fi).source_path).stem
        job.done.append((path, stem, name if isinstance(name, str) else None))
    return {"pages": len(specs), "coverFallback": report.cover_fallback}


def _rpc_exportPdfEnd(s: WebSession, args: dict) -> dict:
    """書き終えた PDF を返して仕事を終える。1 本ならその PDF、複数なら ZIP。"""
    job = _pdf_job_arg(s, args)
    if job.writer is not None or not job.done:
        raise ValueError("PDF の書き出しが終わっていません。")
    try:
        if len(job.done) == 1:
            path, stem, user = job.done[0]
            data = path.read_bytes()
            name = _pdf_file_name(user, stem, job.grayscale)
        else:
            buf = io.BytesIO()
            used: set[str] = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for path, stem, _user in job.done:
                    entry = _pdf_file_name(None, stem, job.grayscale)
                    zf.write(path, _unique_entry_name(entry, used))
            data = buf.getvalue()
            name = "pdf_export_gray.zip" if job.grayscale else "pdf_export.zip"
        count = len(job.done)
    finally:
        s.drop_pdf_job()
    return {
        "base64": base64.b64encode(data).decode("ascii"),
        "name": name,
        "count": count,
    }


def _rpc_exportPdfAbort(s: WebSession, args: dict) -> dict:
    """途中の失敗・取り消しで仕事を捨てる。``jobId`` が今の仕事でなければ何もしない。"""
    if s.pdf_job is not None and args.get("jobId") == s.pdf_job.job_id:
        s.drop_pdf_job()
    return {}


# 画面から呼ぶ名前 -> 関数 (`rpc_methods.py` が 1 つの表に合わせる)
HANDLERS: Dict[str, Callable[[WebSession, dict], dict]] = {
    "exportSvg": _rpc_exportSvg,
    "zipEntries": _rpc_zipEntries,
    "exportPdfBegin": _rpc_exportPdfBegin,
    "exportPdfAdd": _rpc_exportPdfAdd,
    "exportPdfEnd": _rpc_exportPdfEnd,
    "exportPdfAbort": _rpc_exportPdfAbort,
}
