"""図形の座標を書き換える純粋関数。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .elements import Rect

_CMD_RE = re.compile(r"([A-Za-z])([^A-Za-z]*)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_XY_CMDS = "MLC"
_UNMOVABLE = "移動できない図形が含まれています"


def fmt_num(v: float) -> str:
    """SVG に書く数値。小数点以下 3 桁までで、末尾の 0 は付けない。"""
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


def path_contains(d: str, x: float, y: float) -> bool:
    """点 (x, y) が path の塗りの中にあるか (nonzero)。曲線は端点を結ぶ直線で近似する。

    `map_path_d` と同じく絶対座標の M/L/C/H/V/Z だけを扱い、ほかがあれば偽を返す。
    """
    winding = 0
    start = cur = (0.0, 0.0)

    def edge(a, b) -> int:
        if (a[1] <= y) == (b[1] <= y):
            return 0
        cross = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
        return 0 if cross <= x else (1 if b[1] > a[1] else -1)

    for cmd, args in _CMD_RE.findall(d):
        v = [float(n) for n in _NUM_RE.findall(args)]
        if cmd == "Z":
            points = [start]
        elif cmd == "H":
            points = [(n, cur[1]) for n in v]
        elif cmd == "V":
            points = [(cur[0], n) for n in v]
        elif cmd in _XY_CMDS:
            points = list(zip(v[::2], v[1::2]))
            points = points[2::3] if cmd == "C" else points
        else:
            return False
        for i, p in enumerate(points):
            if cmd == "M" and i == 0:
                winding += edge(
                    cur, start
                )  # 開いた図形も、塗りでは閉じたものとして扱う
                start = p
            else:
                winding += edge(cur, p)
            cur = p
    return winding + edge(cur, start) != 0


def map_path_d(d: str, m: AxisMap) -> str:
    """path の `d` の座標を `m` で写す。

    対象は絶対座標の M/L/C/H/V/Z だけ (`pdf_engine._items_to_path_d` の出力)。
    区切り文字はそのまま残し、数値だけ書き換える。
    例: "M0,0 L10,0 Z" -> "M1,2 L11,2 Z" (tx=1, ty=2 の平行移動)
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
            return fmt_num(m.x(v) if is_x else m.y(v))

        return cmd + _NUM_RE.sub(_num, args)

    return _CMD_RE.sub(_cmd, d)
