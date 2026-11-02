"""ページが「ベクター」か「スキャン(画像主体)」かを判定する。

判定根拠:
- 抽出できるテキスト量がごく僅か、かつ
- ページ面積の大半を画像が覆っている
場合にスキャンとみなす。どちらか弱い場合はベクター扱い (テキスト編集を優先)。

このモジュールは PyMuPDF に触れない純粋関数だけを持つ。ページから文字数・面積を
取り出すのは `engine/pdf_engine.py` (`_scan_inputs`) で、PyMuPDF への依存はそこに閉じる。
"""
from __future__ import annotations

# ── しきい値 ──
_MIN_TEXT_CHARS = 10          # これ未満の文字数ならテキストはほぼ無いとみなす
_IMAGE_COVERAGE_RATIO = 0.5   # 画像がページ面積のこれ以上を覆えば画像主体


# ── 判定本体 ──
def is_scanned(text_chars: int, page_area: float, image_area: float) -> bool:
    """スキャン (画像主体) なら True。テキスト量と画像被覆率の両方で判定する。"""
    if text_chars >= _MIN_TEXT_CHARS:
        return False
    if page_area <= 0:
        return False
    return image_area / page_area >= _IMAGE_COVERAGE_RATIO
