"""図形の座標を書き換える純粋関数。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .elements import Rect

_CMD_RE = re.compile(r"([A-Za-z])([^A-Za-z]*)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_XY_CMDS = "MLC"
_UNMOVABLE = "移動できない図形が含まれています"


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


@dataclass(frozen=True)
class AxisMap:
    """軸ごとの拡大縮小と平行移動 (x -> x * sx + tx, y -> y * sy + ty)。回転と反転は扱わない。"""

    sx: float = 1.0
    sy: float = 1.0
    tx: float = 0.0
    ty: float = 0.0

    @classmethod
    def scale_about(cls, ox: float, oy: float, sx: float, sy: float) -> "AxisMap":
        """点 (ox, oy) を動かさずに拡大縮小する。"""
        return cls(sx, sy, ox * (1 - sx), oy * (1 - sy))

    def x(self, v: float) -> float:
        return v * self.sx + self.tx

    def y(self, v: float) -> float:
        return v * self.sy + self.ty

    def rect(self, r: Rect) -> Rect:
        return Rect(self.x(r.x), self.y(r.y), r.w * self.sx, r.h * self.sy)


def translate_path_d(d: str, dx: float, dy: float) -> str:
    """path の `d` を (dx, dy) だけ平行移動する。

    例: "M0,0 L10,0 Z" -> "M1,2 L11,2 Z" (dx=1, dy=2)
    """
    return map_path_d(d, AxisMap(tx=dx, ty=dy))


def scale_path_d(d: str, ox: float, oy: float, sx: float, sy: float) -> str:
    """path の `d` を、点 (ox, oy) を動かさずに拡大縮小する。"""
    return map_path_d(d, AxisMap.scale_about(ox, oy, sx, sy))


def map_path_d(d: str, m: AxisMap) -> str:
    """path の `d` の座標を `m` で写す。

    対象は絶対座標の M/L/C/H/V/Z だけ (`pdf_engine._items_to_path_d` の出力)。
    区切り文字はそのまま残し、数値だけ書き換える。
    """
    if _CMD_RE.sub("", d).strip():
        raise ValueError(_UNMOVABLE)

    def _cmd(found: re.Match) -> str:
        cmd, args = found.group(1), found.group(2)
        if cmd == "Z":
            return found.group(0)
        if cmd not in _XY_CMDS + "HV":
            raise ValueError(_UNMOVABLE)
        idx = 0

        def _num(n: re.Match) -> str:
            nonlocal idx
            is_x = cmd == "H" or (cmd != "V" and idx % 2 == 0)
            idx += 1
            v = float(n.group(0))
            return _fmt(m.x(v) if is_x else m.y(v))

        return cmd + _NUM_RE.sub(_num, args)

    return _CMD_RE.sub(_cmd, d)
