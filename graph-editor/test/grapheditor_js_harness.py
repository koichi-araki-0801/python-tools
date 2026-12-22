# =============================================================================
# grapheditor_js_harness.py — JS の単体テストの共通ヘルパ
# =============================================================================


def js(page, expr, *args):
    """`page.evaluate` の薄いラッパ。式 1 個 = 断言 1 個の形で使う。"""
    return page.evaluate(expr, *args)


def load_classic(page, url):
    """classic `<script src>` を挿入する（UMD が global を生やす読込経路。ui.html と同じ）。"""
    page.add_script_tag(url=url)
