"""格式化与报告工具。

数字转字符串（None/NaN 统一给「—」）、HTML 表格与转义、Figure 转 PNG、
列聚合、字节数换算。被各界面页和报告导出共用。
"""

import base64

import numpy as np


def _esc(s):
    """HTML 转义（文件名、通道名里可能有 & < >）。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _fmt(v, nd=1):
    """数字转字符串；None / NaN / 非数字统一给「—」。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(v):
        return "—"
    return f"{v:.{nd}f}"


def _fmt_sig(v, nd=4):
    """按有效数字转字符串，1e-3 ~ 1e4 之间不用科学计数法。

    标题 / KPI 里写「2300 / 14.2」比「2.3e+03 / 14.2」好读；超出这个区间
    才退回科学计数法（.3g），免得出现一长串 0。None / NaN 统一给「—」。
    """
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(v):
        return "—"
    if v == 0 or 1e-3 <= abs(v) < 1e4:
        return f"{v:.{nd}g}"
    return f"{v:.{max(1, nd - 1)}g}"


def _fig_png(fig, dpi=110):
    """Figure → base64 PNG（不落临时文件，报告单文件自包含）。"""
    from io import BytesIO
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="#ffffff",
                bbox_inches="tight", pad_inches=0.12)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _html_table(heads, rows, left_cols=0):
    """生成 HTML 表格；前 left_cols 列左对齐，其余居中。"""
    def cell(tag, i, v):
        cls = ' class="l"' if i < left_cols else ""
        return f"<{tag}{cls}>{_esc(v)}</{tag}>"
    th = "".join(cell("th", i, h) for i, h in enumerate(heads))
    body = "".join("<tr>" + "".join(cell("td", i, v)
                                    for i, v in enumerate(r)) + "</tr>"
                   for r in rows)
    return (f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>")


REPORT_CSS = """
*{box-sizing:border-box}
body{margin:0;padding:34px 20px 70px;background:#fff;color:#1f2933;
     font:14px/1.75 -apple-system,"Segoe UI","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
.wrap{max-width:1060px;margin:0 auto}
h1{font-size:25px;margin:0 0 4px;letter-spacing:.3px}
h2{font-size:18px;margin:40px 0 12px;padding-bottom:8px;
   border-bottom:2px solid #d7dce3}
h3{font-size:15px;margin:24px 0 8px;color:#1565c0}
p{margin:8px 0}
.meta{color:#5f6b7a;font-size:13px}
.kpi{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0}
.kpi div{flex:1 1 148px;background:#f5f7fa;border-radius:8px;padding:10px 14px}
.kpi b{display:block;font-size:20px;margin-top:2px;font-weight:600}
.kpi span{font-size:12px;color:#5f6b7a}
table{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}
th,td{border:1px solid #d7dce3;padding:5px 8px;text-align:center}
th{background:#f5f7fa;font-weight:600;white-space:nowrap}
td.l,th.l{text-align:left}
tbody tr:nth-child(even) td{background:#fafbfc}
img{max-width:100%;border:1px solid #d7dce3;border-radius:6px;margin:10px 0;
    display:block}
code{background:#f5f7fa;padding:1px 5px;border-radius:4px;
     font-family:Consolas,monospace;font-size:13px}
.note{background:#f0f6ff;border-left:3px solid #1565c0;padding:9px 13px;
      margin:12px 0;font-size:13px}
.formula{background:#f5f7fa;border:1px solid #d7dce3;border-radius:6px;
         padding:9px 13px;font-family:Consolas,monospace;font-size:13px;
         margin:8px 0;word-break:break-all}
.ok{color:#1b5e20}.bad{color:#b71c1c}.warn{color:#e65100}
footer{margin-top:50px;padding-top:14px;border-top:1px solid #d7dce3;
       color:#8a95a3;font-size:12px}
@media print{body{padding:0}h2{page-break-after:avoid}
             img,table{page-break-inside:avoid}}
"""


def _agg(vals, mode="中位"):
    """一列数的聚合：中位 / 均值 / 最小 / 最大（NaN 自动剔除）。"""
    v = np.asarray([x for x in vals if np.isfinite(x)], dtype=float)
    if v.size == 0:
        return float("nan")
    if mode == "均值":
        return float(v.mean())
    if mode == "最小":
        return float(v.min())
    if mode == "最大":
        return float(v.max())
    return float(np.median(v))


def _fnum(v, nd=0):
    """数值转字符串；None / NaN / 非数字统一给「—」，表格里不留空白。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(v):
        return "—"
    return f"{v:.{nd}f}"


def _human_size(n):
    """字节数 → 人类可读（B / KB / MB / GB）。"""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(n):
        return "—"
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"
