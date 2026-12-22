# -*- coding: utf-8 -*-
"""画面写真を撮るための Edge の起動と、撮影の設定。

`docs/pdftosvg/_build/capture_screens.py` が使う。ブラウザは OS の Microsoft Edge
（`channel="msedge"`）を使うので、Playwright のブラウザを別に入れる必要は無い。

使い方（`docs/_build` 以外から）: `sys.path.insert(0, str(<repo>/docs/_build))` の後に
`import shot`。
"""

from __future__ import annotations

import contextlib
from urllib.parse import urlsplit

# 印刷時ににじまない解像度の規約値。全図版・撮影で共通（変更はここだけ）。
_DEVICE_SCALE_FACTOR = 2


def _is_scheme_allowed(url: str, allowed: frozenset[str]) -> bool:
    """`url` のスキームが許可集合に**完全一致**で含まれるか。危険スキームの数え上げ
    （denylist）ではなく「通すものだけ通す」allowlist。判定は純関数にしてテスト可能にする。"""
    return urlsplit(url).scheme.lower() in allowed


@contextlib.contextmanager
def edge():
    """OS の Edge を起動し、browser を yield する。"""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        try:
            yield browser
        finally:
            browser.close()


@contextlib.contextmanager
def page_context(browser, width: int, height: int, *, allowed_schemes):
    """規約解像度の new_context 済み page を yield する（goto は呼び出し側。
    `add_init_script` などナビゲーション前の仕込みを挟めるようにするため）。

    `allowed_schemes` は**必須引数**（既定値を持たない）。渡し忘れと「意図的な素通し」を
    字面で区別するため、素通しを選ぶ側は明示的に `None` を渡す。スキーム集合を渡すと、
    そのスキーム集合に**含まれない全リクエストを abort** する（通すものだけ通す
    allowlist）。外部を参照しうるファイルを `file:` で開くとき `("file", "data")` を渡せば、
    中の `http(s)` の参照を取りに行くのを止められる。`None` を渡すと素通し（ローカルサーバのスクショ
    撮影など、意図した取得がある経路向け）。"""
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=_DEVICE_SCALE_FACTOR,
    )
    if allowed_schemes is not None:
        allowed = frozenset(allowed_schemes)
        ctx.route(
            "**/*",
            lambda route: (
                route.continue_()
                if _is_scheme_allowed(route.request.url, allowed)
                else route.abort()
            ),
        )
    try:
        yield ctx.new_page()
    finally:
        ctx.close()
