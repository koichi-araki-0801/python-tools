"""`engine.classify` のスキャン判定 (純粋関数) の境界。

`classify` は PyMuPDF を import しない。ページから文字数・面積を取り出すのは
`engine/pdf_engine.py` の役目で、ここでは数値だけを渡して判定の境界を固定する。
"""

from types import ModuleType

import pytest
from engine import classify


@pytest.mark.parametrize(
    "chars,page,image,expected",
    [
        (
            9,
            100.0,
            50.0,
            True,
        ),  # 文字数 9 は「ほぼ無い」、被覆率ちょうど 0.5 はスキャン
        (10, 100.0, 100.0, False),  # 文字数 10 はベクター
        (0, 100.0, 49.9, False),  # 被覆率 0.5 未満
        (0, 0.0, 10.0, False),  # 面積 0
        (
            0,
            -1.0,
            10.0,
            False,
        ),  # 面積が負 (呼び出し側は abs を取るが、関数としても守る)
    ],
)
def test_is_scanned_boundaries(chars, page, image, expected):
    assert classify.is_scanned(chars, page, image) is expected


def test_classify_does_not_import_pymupdf():
    # 純粋関数だけのモジュールなので、モジュールを 1 つも束縛していない
    # (PyMuPDF・互換名のどちらの import も無い) ことを確かめる。
    assert [n for n, v in vars(classify).items() if isinstance(v, ModuleType)] == []
