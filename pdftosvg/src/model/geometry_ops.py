"""図形の座標を書き換える純粋関数。"""

from __future__ import annotations

import re

_CMD_RE = re.compile(r"([A-Za-z])([^A-Za-z]*)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_XY_CMDS = "MLC"
_UNMOVABLE = "移動できない図形が含まれています"


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def translate_path_d(d: str, dx: float, dy: float) -> str:
    """path の `d` を (dx, dy) だけ平行移動する。

    対象は絶対座標の M/L/C/H/V/Z だけ (`pdf_engine._items_to_path_d` の出力)。
    区切り文字はそのまま残し、数値だけ書き換える。
    例: "M0,0 L10,0 Z" -> "M1,2 L11,2 Z" (dx=1, dy=2)
    """
    if _CMD_RE.sub("", d).strip():
        raise ValueError(_UNMOVABLE)

    def _cmd(m: re.Match) -> str:
        cmd, args = m.group(1), m.group(2)
        if cmd == "Z":
            return m.group(0)
        if cmd not in _XY_CMDS + "HV":
            raise ValueError(_UNMOVABLE)
        idx = 0

        def _num(n: re.Match) -> str:
            nonlocal idx
            is_x = cmd == "H" or (cmd != "V" and idx % 2 == 0)
            idx += 1
            return _fmt(float(n.group(0)) + (dx if is_x else dy))

        return cmd + _NUM_RE.sub(_num, args)

    return _CMD_RE.sub(_cmd, d)
