# -*- coding: utf-8 -*-
"""网床拟合：bed_mesh 25 点解析与二阶曲面拟合。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import re
import numpy as np


__all__ = ["_MESH_MARK", "_MESH_BLOCK_MAX", "_MESH_PT_RE", "_parse_mesh_block", "mesh_terms", "_mono", "mesh_formula_text", "mesh_fit"]


_MESH_MARK = b"mesh_fit_points="


_MESH_BLOCK_MAX = 32768        # 一段网床文本不会超过这么大，找不到段尾就按此截


_MESH_PT_RE = re.compile(r"\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)")




def _parse_mesh_block(text):
    """解析一段网床文本（从 mesh_fit_points= 那行开始）。

    返回 {"time", "z_offset", "fit_points", "rows"}；
    rows 每行 {"x","y","src","mesh","fit","err"}，err 可能为 None。
    """
    out = {"time": "", "z_offset": 0.0, "fit_points": [], "rows": []}
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("mesh_fit_points="):
            out["fit_points"] = [
                (float(m.group(1)), float(m.group(2)))
                for m in _MESH_PT_RE.finditer(s)]
        elif s.startswith("X,Y,"):
            for row in lines[i + 1:]:
                row = row.strip()
                if not row:
                    break
                parts = [t.strip() for t in row.split(",")]
                if len(parts) < 5:
                    break
                try:
                    x, y = float(parts[0]), float(parts[1])
                    mz, fz = float(parts[3]), float(parts[4])
                except ValueError:
                    break
                err = None
                if len(parts) > 5 and parts[5]:
                    try:
                        err = float(parts[5])
                    except ValueError:
                        err = None
                out["rows"].append({"x": x, "y": y, "src": parts[2].lower(),
                                    "mesh": mz, "fit": fz, "err": err})
            break
    # time / z_offset 在 mesh_fit_points 之前，补扫一遍块头那几行
    for ln in lines[:12]:
        s = ln.strip()
        if s.startswith("time=") and not out["time"]:
            out["time"] = s[5:].strip()
        elif s.startswith("z_offset="):
            try:
                out["z_offset"] = float(s[9:].strip())
            except ValueError:
                pass
        elif s.startswith("X,Y,"):
            break
    return out




def mesh_terms(order=2, cross=True):
    """多项式阶数 → 单项式 [(i, j), ...]（u^i · v^j，i+j ≤ order）。

    顺序与固件 `fit_quadratic_surface` 的设计矩阵一致：
        1, u, v, u², uv, v²     ← 2 阶 6 项
    `cross=False` 去掉 u·v / u²·v 这类交叉项（2 阶只剩 5 项）。
    """
    order = max(1, min(4, int(order)))
    out = []
    for s in range(order + 1):
        for i in range(s, -1, -1):
            j = s - i
            if not cross and i > 0 and j > 0:
                continue
            out.append((i, j))
    return out




def _mono(i, j):
    """(i, j) → 可读单项式，如 (1,1) → u·v、(2,0) → u²。"""
    sup = {2: "²", 3: "³", 4: "⁴"}
    a = "" if i == 0 else "u" + (sup.get(i, "^%d" % i) if i > 1 else "")
    b = "" if j == 0 else "v" + (sup.get(j, "^%d" % j) if j > 1 else "")
    return "·".join(t for t in (a, b) if t)




def mesh_formula_text(terms):
    """项列表 → 公式串，例如 z = a + b·u + c·v + d·u² + e·u·v + f·v²。"""
    names = "abcdefghijklmnopqrst"
    parts = []
    for k, (i, j) in enumerate(terms):
        nm = names[k] if k < len(names) else "c%d" % k
        m = _mono(i, j)
        parts.append(nm + ("·" + m if m else ""))
    return "z = " + " + ".join(parts)




def mesh_fit(rows, order=2, cross=True, measured_only=True):
    """用多项式曲面拟合网床点，返回每点拟合值与误差统计。

    和固件一样在**归一化坐标**下拟合：u=(x-cx)/sx、v=(y-cy)/sy，
    cx/cy 取参与拟合点的均值，sx/sy 取最大绝对偏差。不归一化的话
    x、y 都在 150 附近，1 / x / x² 三列量级差 4 个数量级，lstsq 会病态。

    measured_only=True 只用 SOURCE=probe 的点拟合（固件就是这么补点的）；
    剩下的点由拟合面预测，这才是「补点」场景的真实还原。
    """
    pts = [r for r in rows if np.isfinite(r.get("mesh", np.nan))]
    if len(pts) < 3:
        raise ValueError("网床点太少（只有 %d 个），没法拟合" % len(pts))
    xs = np.array([r["x"] for r in pts], float)
    ys = np.array([r["y"] for r in pts], float)
    zs = np.array([r["mesh"] for r in pts], float)

    use = [r for r in pts if r["src"] == "probe"] if measured_only else pts
    terms = mesh_terms(order, cross)
    fallback = False
    if len(use) < len(terms):
        if measured_only and len(pts) >= len(terms):
            use = pts                      # 实测点不够 → 退回全部点
            fallback = True
        else:
            raise ValueError("参与拟合的点只有 %d 个，少于 %d 项，请把阶数调低"
                             % (len(use), len(terms)))

    cx, cy = float(xs.mean()), float(ys.mean())
    sx = float(np.max(np.abs(xs - cx))) or 1.0
    sy = float(np.max(np.abs(ys - cy))) or 1.0

    def design(px, py):
        u = (np.atleast_1d(np.asarray(px, float)) - cx) / sx
        v = (np.atleast_1d(np.asarray(py, float)) - cy) / sy
        return np.column_stack([(u ** i) * (v ** j) for i, j in terms])

    ux = np.array([r["x"] for r in use], float)
    uy = np.array([r["y"] for r in use], float)
    uz = np.array([r["mesh"] for r in use], float)
    coef, _res, rank, _sv = np.linalg.lstsq(design(ux, uy), uz, rcond=None)
    if rank < len(terms):
        raise ValueError("拟合矩阵秩亏（rank %d / %d 项），点可能在一条线上"
                         % (rank, len(terms)))

    allx = np.array([r["x"] for r in rows], float)
    ally = np.array([r["y"] for r in rows], float)
    pred = [float(v) for v in (design(allx, ally) @ coef)]
    res = uz - (design(ux, uy) @ coef)
    return {
        "pred": pred,                       # 与 rows 同序
        "coef": coef, "terms": terms,
        "rms": float(np.sqrt(np.mean(res ** 2))),
        "max_err": float(np.max(np.abs(res))),
        "used": len(use), "fallback": fallback,
        "cx": cx, "cy": cy, "sx": sx, "sy": sy,
    }
