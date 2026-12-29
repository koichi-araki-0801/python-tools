"""図形の座標を書き換える純粋関数。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Tuple

from .elements import Rect

Point = Tuple[float, float]
Step = List[Point]

_CMD_RE = re.compile(r"([A-Za-z])([^A-Za-z]*)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_XY_CMDS = "MLC"
_UNMOVABLE = "移動できない図形が含まれています"


def fmt_num(v: float) -> str:
    """SVG に書く数値。小数点以下 3 桁までで、末尾の 0 は付けない。"""
    return f"{v:.3f}".rstrip("0").rstrip(".")


def rect_d(x0: float, y0: float, x1: float, y1: float) -> str:
    """軸に揃った矩形の SVG path `d` (左上から右回りに閉じる)。抽出 (`pdf_engine.py`) と
    書き出し (`svg_exporter.py`) が同じ形で書くために、ここに 1 つだけ置く。"""
    return f"M{fmt_num(x0)},{fmt_num(y0)}H{fmt_num(x1)}V{fmt_num(y1)}H{fmt_num(x0)}Z"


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


@dataclass(frozen=True)
class QuarterTurn:
    """時計回りの 90 度回転: (x, y) -> (tx - y, ty + x)。

    ページを回すなら (tx, ty) = (元の高さ, 0)、点 (cx, cy) を中心に回すなら (cx + cy, cy - cx)。
    """

    tx: float
    ty: float

    def point(self, x: float, y: float) -> Point:
        return self.tx - y, self.ty + x

    def rect(self, r: Rect) -> Rect:
        return Rect(self.tx - r.y1, self.ty + r.x, r.h, r.w)

    def path_d(self, d: str) -> str:
        """path の `d` を回す。横線の H と縦線の V は入れ替わる。例: "H10" -> "V10" (ty=0)"""
        if _CMD_RE.sub("", d).strip():
            raise ValueError(_UNMOVABLE)
        return _CMD_RE.sub(self._command, d)

    def _command(self, found: re.Match) -> str:
        cmd, args = found.group(1), found.group(2)
        v = [float(n) for n in _NUM_RE.findall(args)]
        if cmd == "Z":
            return found.group(0)
        if cmd == "H":
            new, out = "V", [fmt_num(self.ty + n) for n in v]
        elif cmd == "V":
            new, out = "H", [fmt_num(self.tx - n) for n in v]
        elif cmd in _XY_CMDS:
            points = (self.point(x, y) for x, y in zip(v[::2], v[1::2]))
            new, out = cmd, [f"{fmt_num(x)},{fmt_num(y)}" for x, y in points]
        else:
            raise ValueError(_UNMOVABLE)
        return new + " ".join(out) + (" " if args.endswith(" ") else "")


def path_outlines(d: str) -> List[List[Step]]:
    """path の `d` を、ひと続きの線ごとの「歩み」の並びに分ける。

    歩みは、前の点から進むときに通る点の並びで、最後が着いた点。直線は 1 点、曲線は制御点 2 つと
    着いた点の 3 点になる。`map_path_d` と同じく絶対座標の M/L/C/H/V/Z だけを扱い、ほかがあれば
    空を返す。
    例: "M0,0 H10 C10,3 8,5 5,5" -> [[[(0,0)], [(10,0)], [(10,3), (8,5), (5,5)]]]
    """
    outlines: List[List[Step]] = [[[(0.0, 0.0)]]]
    for cmd, args in _CMD_RE.findall(d):
        v = [float(n) for n in _NUM_RE.findall(args)]
        line = outlines[-1]
        if cmd == "Z":
            line.append(line[0])
            outlines.append([line[0]])  # M を挟まずに続くときは、始点から描き始める
        elif cmd == "H":
            line.extend([(n, line[-1][-1][1])] for n in v)
        elif cmd == "V":
            line.extend([(line[-1][-1][0], n)] for n in v)
        elif cmd == "C":
            points = list(zip(v[::2], v[1::2]))
            line.extend(points[i : i + 3] for i in range(0, len(points), 3))
        elif cmd in "ML":
            steps = [[p] for p in zip(v[::2], v[1::2])]
            if cmd == "M":
                outlines.append(steps)
            else:
                line.extend(steps)
        else:
            return []
    return [line for line in outlines if len(line) > 1]


def outlines_d(outlines: List[List[Step]]) -> str:
    """`path_outlines` の逆。始点に戻る線は `Z` で閉じる (元の `d` に `Z` があったかは区別しない)。"""
    out = []
    for line in outlines:
        closed = len(line) > 2 and line[0][-1] == line[-1][-1]
        out.append("M" + _points(line[0]))
        steps = line[1:-1] if closed and len(line[-1]) == 1 else line[1:]
        out += [("L" if len(step) == 1 else "C") + _points(step) for step in steps]
        if closed:
            out.append("Z")
    return "".join(out)


def _points(step: Step) -> str:
    return " ".join(f"{fmt_num(x)},{fmt_num(y)}" for x, y in step)


def path_contains(d: str, x: float, y: float, *, even_odd: bool = False) -> bool:
    """点 (x, y) が path の塗りの中にあるか。曲線は端点を結ぶ直線で近似する。

    既定は nonzero。`even_odd` なら、内側の輪郭の中を穴とみなす。
    """

    def edge(a: Point, b: Point) -> int:
        if (a[1] <= y) == (b[1] <= y):
            return 0
        cross = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
        if cross <= x:
            return 0
        return 1 if b[1] > a[1] else -1

    crossings: List[int] = []
    for line in path_outlines(d):
        # 開いた図形も、塗りでは閉じたものとして扱う (終点から始点へ戻る)
        ends = [step[-1] for step in line]
        crossings += [edge(a, b) for a, b in zip(ends, [*ends[1:], ends[0]])]
    if even_odd:
        return sum(map(abs, crossings)) % 2 == 1
    return sum(crossings) != 0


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
