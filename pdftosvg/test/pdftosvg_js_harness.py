# =============================================================================
# pdftosvg_js_harness.py — JS の単体テストの共通ヘルパ
# =============================================================================
# conftest.py に置かないのは、テストコードから `from test.conftest import ...` する形が
# stdlib `test` パッケージの shadow と pytest の import mode に依存する壊れやすい経路のため。


def js(page, expr, *args):
    """`page.evaluate` の薄いラッパ。式 1 個 = 断言 1 個の形で使う。"""
    return page.evaluate(expr, *args)
