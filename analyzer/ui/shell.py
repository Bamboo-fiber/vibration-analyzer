# -*- coding: utf-8 -*-
"""窗口框架：构造函数、工具栏、目录树、坐标范围、切页与文件打开。

由主窗口 AnalyzerWindow 按页拆出的 Mixin，
方法体未改动；主窗口多继承这几个 Mixin 拼回原来的类。
"""

import csv
import os
import queue
import subprocess
import threading
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import (
    APP_TITLE, BAR_BG, IMU_CHANNELS, IMU_COL0, IMU_TITLES, UI_FONT)
from analyzer.data.loader import FolderLog, load_log, scan_log_folder
from analyzer.extras.bst import BstPanel
from analyzer.extras.calc import CalcPanel
from analyzer.extras.device import ImuDevicePanel
from analyzer.extras.filter import FilterPanel
from analyzer.extras.knee import KneePanel
from analyzer.extras.live import ImuLivePanel
from analyzer.extras.mesh import MeshPanel
from analyzer.extras.spectrum import SpectrumPanel
from analyzer.ui.kit import ToolTip, fit_geometry, flowify, setup_ttk_style
from analyzer.ui.labels import VIEW_ITEMS, VIEW_LABEL
from analyzer.ui.pointdrop import PointDrop


class ShellMixin:
    """窗口框架"""


    def __init__(self, master, path=None):
        # 真正要画图了才导入 matplotlib（启动时只弹对话框，不等它）
        _mpl.ensure_mpl()
        super().__init__(master)
        self.title(f"{APP_TITLE}")

        self.log = None
        self.cur_idx = 0
        self.cur_point = 1
        self.cur_sample = 1
        self.calc_panel = None
        self.spec_panel = None
        self._folder_busy = False       # 正在读文件夹（索引还没建完）
        self._folder_alive = True       # False = 用户按 Esc 取消
        self._folder_q = None
        self._folder_total = 1
        self._folder_prev_label = "未打开文件"
        self._suppress = False
        self.view_mode = "all"                  # 'all' / 'strain' / 'ax'..'gz'
        self._view_items = list(VIEW_ITEMS)     # 当前格式可用的查看项（随格式变化）
        self._avail_imu = list(IMU_CHANNELS)    # 本文件实际有数据的 IMU 通道
        self._has_strain = True                 # 本文件是否有单通道（应变片/az）数据
        self._calc_excluded = set()             # 不参与统计计算的测点号
        self.reverse_var = tk.BooleanVar(value=False)   # 倒序显示
        # V34：原来的「纵轴固定 / 横轴固定」勾选框和整批扫描（_ylim_*）已删——
        # 有了手填坐标范围（V32）之后它们是多余的：想定轴就填上下限，
        # 不填就每块自动缩放（轴贴合本块，波形最饱满）。

        # 手动坐标范围（V32）：直接填上下限，填了就按填的画；留空 = 自动。
        # 四个输入框里的文字是唯一真源，不额外存一份数值（改了立刻生效）。
        self.xlim_lo_var = tk.StringVar(value="")
        self.xlim_hi_var = tk.StringVar(value="")
        self.ylim_lo_var = tk.StringVar(value="")
        self.ylim_hi_var = tk.StringVar(value="")
        # Y 范围按通道分开存：{"全部": (lo, hi), "az": (lo, hi), …, "strain": …}。
        # 输入框里显示的是「当前下拉选中的那一格」，切目标时先存再读。
        self._ylim_map = {}
        self.lim_ch_var = tk.StringVar(value="全部通道")
        self._lim_last_key = "全部"     # 上一格是谁：切下拉时要把值存回去
        self._lim_job = None           # 打字防抖
        self._lim_hint = None          # 行尾那句提示（填错时改成红字说明）
        self.sel_time = None           # 选中时段 (t_lo, t_hi)，频谱页据此标出该段频段
        self.sel_idx = None            # 同一时段的点号区间 (i0, i1)（1 起，正序）
        self._sel_src_n = 0            # 做选择时那条序列有多少点（兜底比对用）
        self._sel_state = None         # 拖动中：(时间列, 点数, 起点时刻, 起点 idx)
        self._sel_last = None         # 拖动中最后落到第几个点（画布外松手兜底用）
        self._sel_ax = None            # 拖动开始时的坐标轴（各轴点数不同，别跨轴）
        self._cur_imu_t = None         # 当前块 IMU 时间列（框选换算用）
        self._cur_strain_t = None      # 当前块单通道时间列
        self._short_fig = False     # 图很矮（小窗口）时用更紧的排版
        self._tick_fs = 8           # 子图刻度字号

        self._setup_style()
        self._build_toolbar()
        self._build_body()

        # 按屏幕自适应尺寸并居中
        fit_geometry(self, 1420, 960, min_w=960, min_h=620)

        self._bind_keys()

        if path:
            self.after(50, lambda: self.open_path(path))


    # ---------------- 样式 ----------------

    def _setup_style(self):
        setup_ttk_style()


    # ---------------- 工具栏 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ================= 第 1 行：文件 / 导出 =================
        self._row1 = row1 = tk.Frame(bar, background=BAR_BG)
        row1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        b_dir = ttk.Button(row1, text="打开目录", command=self._pick_dir_list,
                           width=13, style="GV.TButton")
        b_dir.pack(side=tk.LEFT)
        ToolTip(b_dir,
                "选一个大文件夹，左侧按子文件夹分级列出里面的日志。\n"
                "点中哪个文件就直接算哪个文件（波形 / 频谱 / 计算页\n"
                "跟着刷新，不用再点「计算此文件」）。\n"
                "点文件夹节点再按「计算此文件夹」= 整批一起算，\n"
                "不合并文件，相同坐标归到同一个测点。")

        self._sep(row1)
        b_exp = ttk.Button(row1, text="导出 CSV", command=self.export_current,
                           width=13, style="GV.TButton")
        b_exp.pack(side=tk.LEFT)
        ToolTip(b_exp,
                "导出某一个坐标点的全部时域数据。\n"
                "先选通道，再选测点，每次采集按时间接在一起。")

        b_rep = ttk.Button(row1, text="导出报告", command=self._export_report,
                           width=13, style="GV.TButton")
        b_rep.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(b_rep,
                "只导出「当前所在页签」的数据，生成一份 HTML 报告：\n"
                "  · 停在统计页 → 热点图 + 汇总表 + 逐次明细\n"
                "  · 停在计算页 → 表达式曲线 + 数值摘要\n"
                "  · 停在频谱页 → 幅值谱 / 主峰表\n"
                "  · 停在偏移页 → 明细 + 偏差 + 各点达标判定 + 探点热点图\n"
                "  · 停在波形 / 数据表 / 拐点 / 网床 / 筛选页\n"
                "    → 该页当前的图 + 表格\n"
                "\n"
                "图片以 base64 内嵌，导出来是单个 .html，可以直接发人。")

        # 文件信息紧跟按钮后面，不再占满整行（避免中间留一大段空白）
        self.file_var = tk.StringVar(value="未打开文件")
        self.file_label = tk.Label(
            row1, textvariable=self.file_var, background=BAR_BG,
            foreground="#666666", font=(UI_FONT, 9), anchor="w")
        self.file_label.pack(side=tk.LEFT, padx=(12, 0))

        # ================= 第 2 行：测点 / 采样 / 调平 / 翻页 =================
        self._row2 = row2 = tk.Frame(bar, background=BAR_BG)
        row2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))

        ttk.Label(row2, text="测点：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.point_menu = PointDrop(row2, on_pick=self._on_point_selected,
                                    on_exclude=self._on_point_exclude)
        self.point_menu.pack(side=tk.LEFT, padx=(0, 4))

        self._sep(row2)
        ttk.Label(row2, text="采样：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        ttk.Button(row2, text="◀", command=self.prev_block,
                   width=3, style="GV.TButton").pack(side=tk.LEFT, padx=2)
        self.sample_var = tk.StringVar(value="1")
        self.sample_spin = ttk.Spinbox(row2, from_=1, to=1, width=7,
                                       textvariable=self.sample_var,
                                       command=self._on_sample_spin)
        self.sample_spin.pack(side=tk.LEFT, padx=2)
        self.sample_spin.bind("<Return>", lambda e: self._on_sample_spin())
        ttk.Button(row2, text="▶", command=self.next_block,
                   width=3, style="GV.TButton").pack(side=tk.LEFT, padx=2)

        # 调平次数：只有带 run 参数的 probe 文件才有（网格/采集记录是单点重复测试）
        self._sep(row2)
        ttk.Label(row2, text="调平：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.run_var = tk.StringVar(value="第 1 次")
        self.run_combo = ttk.Combobox(row2, textvariable=self.run_var,
                                      width=12, state="disabled")
        self.run_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.run_combo.bind("<<ComboboxSelected>>", self._on_run_selected)

        self._sep(row2)
        ttk.Button(row2, text="◀◀ 上一测点", command=self.prev_point,
                   width=12, style="GV.TButton").pack(side=tk.LEFT, padx=2)
        ttk.Button(row2, text="下一测点 ▶▶", command=self.next_point,
                   width=12, style="GV.TButton").pack(side=tk.LEFT, padx=2)

        # 全局位置：第几条 / 共几条。滚轮、方向键、◀▶ 翻的就是这个序号，
        # 它会跨测点一直数下去，不受「采样」范围限制。
        self.pos_var = tk.StringVar(value="")
        self.pos_label = tk.Label(row2, textvariable=self.pos_var,
                                  background=BAR_BG, foreground="#888888",
                                  font=(UI_FONT, 9))
        self.pos_label.pack(side=tk.RIGHT, padx=(8, 4))
        ToolTip(self.pos_label,
                "当前是全部数据里的第几条（跨测点连续编号），\n"
                "后面跟着「测点 N 第几次/共几次」。\n"
                "块是按测点分组的：同一个点的各次采集连在一起，\n"
                "滚轮上下滚 / ←→ / ◀▶ 依次看完这个点的每一次，\n"
                "翻到最后一条才进下一个测点。\n"
                "按住 Ctrl 再滚轮，一次跳 10 条。")
        # 窄窗口工具栏自动换行，按钮不会被挤掉
        flowify(row1)
        flowify(row2)


    @staticmethod
    def _sep(parent):
        """工具栏分组之间的竖线。"""
        return ttk.Separator(parent, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)


    # ---------------- 主体（标签页：波形 / 数据表 / 统计 / 计算 / 频谱） ----------------

    def _build_body(self):
        wrap = tk.Frame(self)
        wrap.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._build_dirbar(wrap)
        nb = ttk.Notebook(wrap)
        nb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.nb = nb

        # ---- 波形 ----
        self.page_wave = tk.Frame(nb, bg="#ffffff")
        nb.add(self.page_wave, text="  波形  ")
        self._build_view_bar(self.page_wave)
        self._wave_chart = tk.Frame(self.page_wave, bg="#ffffff")
        self._wave_chart.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._make_chart(self._wave_chart)
        self.imu_live = None        # 实时采集面板（第一次点「实时采集」才建）

        # ---- 数据表 ----
        self.page_table = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_table, text="  数据表  ")
        self._make_tables(self.page_table)

        # ---- 统计 ----
        self.page_stat = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_stat, text="  统计  ")
        self._make_stats(self.page_stat)

        # ---- 计算（第一次切到这个标签才建，省启动时间） ----
        self.page_calc = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_calc, text="  计算  ")
        self.calc_panel = None

        # ---- 拐点（应变片：去基线 → 平方 → T/H/L → 归一化 → 旋转 → 取谷） ----
        self.page_knee = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_knee, text="  拐点  ")
        self.knee_panel = None

        # ---- 频谱（同样惰性创建） ----
        self.page_spec = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_spec, text="  频谱  ")
        self.spec_panel = None

        # ---- 网床（每次调平结束的 25 点结果：实测面 + 拟合面，惰性创建） ----
        self.page_mesh = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_mesh, text="  网床  ")
        self.mesh_panel = None

        # ---- 筛选（按 az 末段上升斜率剔掉撞得不干脆的块，惰性创建） ----
        self.page_filter = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_filter, text="  筛选  ")
        self.filter_panel = None


        # ---- 偏移（块头 bst_zoft 等数值：逐点看中位数 / 极差，惰性创建） ----
        self.page_bst = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_bst, text="  偏移  ")
        self.bst_panel = None

        # ---- 设备配置（读写工程 sdkconfig + WSL 构建烧写，惰性创建） ----
        self.page_dev = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_dev, text="  设备配置  ")
        self.imu_dev = None

        nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)


    def _build_dirbar(self, parent):
        """左侧：按子文件夹分级列出日志，再选择算一个文件或某一级。"""
        side = tk.Frame(parent, width=280, bg="#f3f3f3")
        side.pack(side=tk.LEFT, fill=tk.Y)
        side.pack_propagate(False)
        self._dir_folder = ""
        self._dir_nodes = {}
        self._dir_job = None            # 选中文件的防抖句柄

        head = tk.Frame(side, bg="#f3f3f3")
        head.pack(fill=tk.X, padx=8, pady=(8, 4))
        self.dir_var = tk.StringVar(value="未选择目录")
        tk.Label(head, textvariable=self.dir_var, bg="#f3f3f3", fg="#555555",
                 font=(UI_FONT, 8), anchor="w", justify="left",
                 wraplength=205).pack(side=tk.LEFT, fill=tk.X, expand=True)
        # 目录里的文件可能被删掉 / 新增，Tk 列表不会自己同步：给个刷新键
        b_ref = ttk.Button(head, text="刷新", width=5, style="GV.TButton",
                           command=self._refresh_dir_list)
        b_ref.pack(side=tk.RIGHT, padx=(4, 0))
        ToolTip(b_ref,
                "重新扫描当前目录（含子目录）。\n"
                "文件被删掉 / 新增后点这里，左侧列表马上同步；\n"
                "也可以把焦点放到列表上按 F5。")

        foot = tk.Frame(side, bg="#f3f3f3")
        foot.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        b_sel = ttk.Button(foot, text="计算选中的文件",
                           command=self._calc_dir_file, style="GV.TButton")
        b_sel.pack(fill=tk.X)
        ToolTip(b_sel,
                "算左边选中的文件。\n"
                "按住 Ctrl（或 Shift）可以一次选多个文件，\n"
                "选中后会自动按「一批」算：\n"
                "坐标相同的块归成同一个测点的不同次采集，\n"
                "统计页一次就出这几份日志合起来的结论。")
        b_dir = ttk.Button(foot, text="计算此文件夹",
                           command=self._calc_dir_folder, style="GV.TButton")
        b_dir.pack(fill=tk.X, pady=(4, 0))

        box = tk.Frame(side, bg="#f3f3f3")
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=(0, 4))
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        style = ttk.Style()
        style.configure("Dir.Treeview", font=(UI_FONT, 9),
                        rowheight=22)
        self.dir_tree = ttk.Treeview(box, show="tree",
                                     selectmode="extended",   # 支持 Ctrl 多选
                                     style="Dir.Treeview")
        self.dir_tree.column("#0", width=420, minwidth=160, stretch=True)
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.dir_tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal",
                            command=self.dir_tree.xview)
        self.dir_tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.dir_tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.dir_tree.bind("<Double-1>", self._on_dir_tree_open)
        self.dir_tree.bind("<F5>", lambda e: self._refresh_dir_list())
        # 选中即算：点中哪个文件就直接解析、出波形 / 频谱 / 计算曲线，
        # 不用再点「计算此文件」，也不用再点计算页的「绘图」
        self.dir_tree.bind("<<TreeviewSelect>>", self._on_dir_tree_select)
        # 右键菜单：在资源管理器里打开文件所在目录（并选中该文件）/ 打开文件夹
        self.dir_tree.bind("<Button-3>", self._on_dir_tree_menu)


    def _pick_dir_list(self):
        """只列出目录里的日志，不立刻开始算。"""
        init = self._dir_folder or None
        try:
            folder = filedialog.askdirectory(
                title="选择日志目录", parent=self,
                initialdir=init, mustexist=True)
        except tk.TclError:
            folder = filedialog.askdirectory(title="选择日志目录", parent=self)
        if not folder:
            return
        self._dir_folder = folder
        self._refresh_dir_list()

    def _refresh_dir_list(self, keep_paths=None):
        """重新扫描当前目录并刷新左侧列表（文件被删 / 新增后同步）。

        返回 True 表示扫描成功。原来的选中项按路径保留（还在的继续选中），
        已经被删掉的节点自然消失。
        """
        folder = self._dir_folder
        if not folder:
            messagebox.showinfo("提示", "请先点「打开目录」选一个文件夹",
                                parent=self)
            return False
        try:
            items = scan_log_folder(folder)
        except OSError as e:
            messagebox.showerror("错误", f"扫描文件夹失败：\n{e}", parent=self)
            return False
        if keep_paths is None:
            keep_paths = []
            for iid in self.dir_tree.selection():
                node = self._dir_nodes.get(iid)
                if node and node.get("path"):
                    keep_paths.append(node["path"])
        self._fill_dir_tree(items, keep_paths=keep_paths)
        name = os.path.basename(os.path.abspath(folder)) or folder
        if items:
            self.dir_var.set(f"{name}　·　{len(items)} 个文件")
        else:
            self.dir_var.set(f"{name}　·　没有日志 / IMU CSV")
        return True

    def _fill_dir_tree(self, items, keep_paths=None):
        """按相对路径逐级建树。文件夹是父节点，日志是叶子。"""
        tree = self.dir_tree
        tree.delete(*tree.get_children())
        self._dir_nodes = {}
        folders = {}
        path_iids = {}

        def ensure_dir(rel):
            rel = rel.replace("\\", "/").strip("/")
            if not rel:
                return ""
            if rel in folders:
                return folders[rel]
            parent_rel, _, name = rel.rpartition("/")
            parent = ensure_dir(parent_rel)
            iid = "dir:" + rel
            tree.insert(parent, "end", iid=iid, text=name, open=False)
            folders[rel] = iid
            dpath = os.path.join(self._dir_folder,
                                 rel.replace("/", os.sep))
            self._dir_nodes[iid] = {"kind": "dir", "path": dpath}
            path_iids[dpath] = iid
            return iid

        for it in items:
            rel = it["rel"].replace("\\", "/")
            parent_rel, _, name = rel.rpartition("/")
            parent = ensure_dir(parent_rel)
            iid = "file:" + rel
            tree.insert(parent, "end", iid=iid, text=name)
            self._dir_nodes[iid] = {
                "kind": "file",
                "path": it["path"],
                "dir": os.path.dirname(it["path"]),
            }
            path_iids[it["path"]] = iid
        for child in tree.get_children(""):
            tree.item(child, open=True)

        # 刷新后尽量保持原来的选中项（文件还在才选）
        picks = []
        for p in keep_paths or ():
            iid = path_iids.get(p)
            if iid and tree.exists(iid):
                picks.append(iid)
        if picks:
            tree.selection_set(picks)


    def _dir_selected(self):
        sel = self.dir_tree.selection()
        if not sel:
            return None
        return self._dir_nodes.get(sel[0])


    def _dir_selected_files(self):
        """当前选中的所有**文件**节点（按树里的顺序）。

        Ctrl / Shift 多选时 `selection()` 里会有好几个 iid，文件夹节点忽略。
        """
        out = []
        for iid in self.dir_tree.selection():
            node = self._dir_nodes.get(iid)
            if node and node["kind"] == "file" and node.get("path"):
                out.append(node["path"])
        return out


    def _on_dir_tree_open(self, _event=None):
        node = self._dir_selected()
        if node and node["kind"] == "file":
            self.open_path(node["path"])


    @staticmethod
    def _reveal_in_explorer(path):
        """在系统文件管理器里显示 path：Windows 打开所在文件夹并选中它。"""
        path = os.path.abspath(path)
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(path)])
        except Exception:                       # noqa: BLE001
            try:
                os.startfile(path if os.path.isdir(path)
                             else os.path.dirname(path))
            except Exception:                   # noqa: BLE001
                pass


    @staticmethod
    def _open_in_explorer(path):
        """在系统文件管理器里打开文件夹 path。"""
        path = os.path.abspath(path)
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:                       # noqa: BLE001
            try:
                subprocess.Popen(["explorer", os.path.normpath(path)])
            except Exception:                   # noqa: BLE001
                pass


    def _on_dir_tree_menu(self, event):
        """左侧目录树右键菜单：打开所在路径 / 打开文件 / 复制路径。"""
        iid = self.dir_tree.identify_row(event.y)
        if not iid:
            return
        node = self._dir_nodes.get(iid)
        if not node or not node.get("path"):
            return
        path = node["path"]
        menu = tk.Menu(self, tearoff=0)
        if node.get("kind") == "file":
            menu.add_command(
                label="打开所在文件夹（选中该文件）",
                command=lambda p=path: self._reveal_in_explorer(p))
            d = node.get("dir") or os.path.dirname(path)
            menu.add_command(
                label="打开文件夹",
                command=lambda p=d: self._open_in_explorer(p))
            menu.add_separator()
            menu.add_command(
                label="打开文件",
                command=lambda p=path: self.open_path(p))
        else:
            menu.add_command(
                label="打开文件夹",
                command=lambda p=path: self._open_in_explorer(p))
        menu.add_separator()
        menu.add_command(
            label="复制路径",
            command=lambda p=path: self._copy_to_clipboard(p))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()


    def _copy_to_clipboard(self, text):
        try:
            self.clipboard_clear()
            self.clipboard_append(str(text))
            self.update_idletasks()
        except tk.TclError:
            pass


    def _on_dir_tree_select(self, _event=None):
        """左侧目录里选中哪个文件，就直接算哪个文件。

        加 150 ms 防抖：按住方向键连翻时只算最后停下的那一个，
        不会把一路上扫过的文件全解析一遍（大文件解析要几百毫秒）。
        Ctrl / Shift 多选了几个文件时，把它们当成**一批**一起算
        （同「打开文件夹」：按 (X, Y) 归并测点，统计页一次出整批结论），
        多选时防抖放长到 320 ms —— 一次 Ctrl 连点会连着触发好几次选中事件。
        """
        files = self._dir_selected_files()
        if not files:
            return
        if self._dir_job:
            try:
                self.after_cancel(self._dir_job)
            except tk.TclError:
                pass
        if len(files) == 1:
            self._dir_job = self.after(
                150, lambda p=files[0]: self._open_dir_file(p))
        else:
            self._dir_job = self.after(
                320, lambda ps=files: self._open_dir_files(ps))


    def _open_dir_file(self, path):
        """目录里选中文件后真正打开它；已经开着同一个文件就不重复解析。"""
        self._dir_job = None
        if getattr(self, "_folder_busy", False):
            return
        if not os.path.isfile(path):
            # 选中之后文件被外部删掉了：顺手刷新列表，别去解析一个不存在的文件
            self._refresh_dir_list(keep_paths=[path])
            messagebox.showinfo(
                "文件已不存在", f"这个文件已经被删掉或移走：\n{path}\n\n左侧列表已刷新。",
                parent=self)
            return
        cur = getattr(self.log, "path", None)
        try:
            if cur and os.path.abspath(cur) == os.path.abspath(path):
                return
        except (OSError, ValueError):
            pass
        self.open_path(path)


    def _open_dir_files(self, paths):
        """Ctrl 多选的几个文件：当成一批一起算。

        已经开着同一批（顺序无关）就不重复解析，免得来回点选中时反复读盘。
        """
        self._dir_job = None
        if getattr(self, "_folder_busy", False):
            return
        paths = [p for p in paths if p and os.path.isfile(p)]
        if not paths:
            return
        if len(paths) == 1:
            self._open_dir_file(paths[0])
            return
        cur = getattr(self.log, "paths", None)
        if cur:
            try:
                if (sorted(os.path.abspath(p) for p in cur)
                        == sorted(os.path.abspath(p) for p in paths)):
                    return
            except (OSError, ValueError):
                pass
        self.open_files_together(paths)


    def _calc_dir_file(self):
        if not self._dir_folder:
            messagebox.showinfo("提示", "请先打开目录", parent=self)
            return
        files = self._dir_selected_files()
        if not files:
            messagebox.showinfo("提示", "请先在左侧选一个文件", parent=self)
            return
        if len(files) > 1:
            self._open_dir_files(files)
            return
        self.open_path(files[0])


    def _calc_dir_folder(self):
        if not self._dir_folder:
            messagebox.showinfo("提示", "请先打开目录", parent=self)
            return
        node = self._dir_selected()
        if not node:
            folder = self._dir_folder
        elif node["kind"] == "dir":
            folder = node["path"]
        else:
            folder = node["dir"]
        self.open_folder_path(folder)


    def _build_view_bar(self, parent):
        """波形页顶部：查看模式。"""
        bar = tk.Frame(parent, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)
        self._view_bar = bar

        ttk.Label(bar, text="查看：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT,
                                                    padx=(8, 0), pady=4)
        self.view_var = tk.StringVar(value=VIEW_LABEL[self.view_mode])
        self.view_combo = ttk.Combobox(bar, textvariable=self.view_var,
                                       width=14, state="readonly",
                                       values=[v for _, v in VIEW_ITEMS])
        self.view_combo.pack(side=tk.LEFT, padx=4, pady=4)
        self.view_combo.bind("<<ComboboxSelected>>", self._on_view_change)

        # 倒序显示：手动把波形左右翻转（只影响显示，不改数据本身）
        self.rev_chk = ttk.Checkbutton(
            bar, text="倒序显示", variable=self.reverse_var,
            command=self._on_reverse_toggle)
        self.rev_chk.pack(side=tk.LEFT, padx=(16, 0))
        ToolTip(self.rev_chk,
                "把波形左右翻转显示（点序号仍从 1 递增）。\n"
                "只影响显示，不改变数据本身；\n"
                "正常情况不用勾，数据已经是时间正序。")

        # ---- 实时采集：不打开日志，直接接收设备推流画六轴 ----
        self._live_on = False
        self.btn_live = ttk.Button(bar, text="实时采集", width=10,
                                   style="GV.TButton", command=self._toggle_live)
        self.btn_live.pack(side=tk.LEFT, padx=(14, 0))
        ToolTip(self.btn_live,
                "不用打开日志文件，直接接收设备推流，在这一页实时画六轴波形。\n"
                "支持 Wi-Fi UDP / USB 串口 / 模拟数据三种来源；\n"
                "再点一次（或点页内的「退出实时」）回到文件回放。")

        # V34：「纵轴固定 / 横轴固定」勾选框已删。
        # 想定轴用下面的「坐标范围」行手填上下限，不填就是每块自动缩放。

        # ---- 框选时段（给频谱页截取分析范围用）----
        # 提示语和按钮都贴右：窗口窄（最小 960）时被挤掉的是那句提示，
        # 「清除截取」按钮不会被挤到看不见。
        self.sel_var = tk.StringVar(value="")
        b_clearsel = ttk.Button(bar, text="清除截取", width=9,
                                style="GV.TButton", command=self._sel_clear)
        b_clearsel.pack(side=tk.RIGHT, padx=(6, 8))
        ToolTip(b_clearsel,
                "取消框选的时段。\n"
                "框选方法：在下面任意一条波形上按住鼠标左键横向拖动，\n"
                "松开即选中这一段；只点一下（不拖）也能取消。\n"
                "选好后去「频谱」页，会用色带标出这一段的频段（频谱仍按整段算）。")
        self._sel_lbl = tk.Label(bar, textvariable=self.sel_var, background=BAR_BG,
                                 foreground="#8a5a00", anchor="e",
                                 font=(UI_FONT, 9))
        self._sel_lbl.pack(side=tk.RIGHT, padx=(16, 4))
        self._sel_update_label()

        self.view_hint = ttk.Label(bar, text="", style="GVInfo.TLabel",
                                   anchor="e")
        self.view_hint.pack(side=tk.RIGHT, padx=8)
        flowify(bar)

        self._build_lim_row(parent)


    # ---------------- 手动坐标范围（V32，V34 起 Y 可按通道分别填） ----------------

    LIM_ALL = "全部通道"


    def _build_lim_row(self, parent):
        """波形页第二行：先选「Y 作用于哪个通道」，再填 X / Y 的上下限。

        用户口径：「我直接填 xy 上下限就好了，不要你自适应了」，
        后来又说「坐标范围前面有个下拉框，可以固定某一个数据的上下界」——
        所以 Y 不再是六路共用一对数：下拉选哪个通道就填哪个通道的，
        每个通道各存一份，切来切去不互相覆盖。
        """
        row = tk.Frame(parent, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X)
        self._lim_row = row

        def lab(text, pad=(8, 0), fg=None):
            w = tk.Label(row, text=text, background=BAR_BG,
                         foreground=fg or "#333",
                         font=(UI_FONT, 9))
            w.pack(side=tk.LEFT, padx=pad)
            return w

        def ent(var, tip):
            e = ttk.Entry(row, textvariable=var, width=7,
                          font=("Consolas", 9))
            e.pack(side=tk.LEFT, padx=(2, 0))
            e.bind("<Return>", self._lim_apply_now)
            e.bind("<FocusOut>", self._lim_apply_now)
            e.bind("<KeyRelease>", self._lim_changed)
            ToolTip(e, tip)
            return e

        lab("坐标范围", pad=(8, 0))
        # Y 的作用目标：全部通道 / 某一轴 / 应变片
        self.lim_ch_combo = ttk.Combobox(
            row, textvariable=self.lim_ch_var, width=8, state="readonly",
            values=self._lim_targets())
        self.lim_ch_combo.pack(side=tk.LEFT, padx=(6, 0))
        self.lim_ch_combo.bind("<<ComboboxSelected>>", self._lim_on_target)
        ToolTip(self.lim_ch_combo,
                "Y 的上下限作用在哪个通道上。\n"
                "选「全部通道」= 六路 IMU + 应变片共用这一对（和以前一样）；\n"
                "选某一轴（AZ / AY …）= 只改那一路的纵轴，其余照样自动；\n"
                "每个通道各存一份，来回切换不会互相覆盖。\n"
                "X（点序号）与通道无关，一直是全局的。")
        lab("X", pad=(10, 0), fg="#1f5f8b")
        ent(self.xlim_lo_var, "横轴下限（点序号）。留空 = 自动。\n"
                              "上下限都填了才生效；填反了自动忽略。")
        lab("~", pad=(3, 0))
        ent(self.xlim_hi_var, "横轴上限（点序号）。留空 = 自动。")
        lab("Y", pad=(14, 0), fg="#8b1f1f")
        ent(self.ylim_lo_var, "纵轴下限（数值）。留空 = 自动。\n"
                              "只作用于左边下拉选中的那个通道。")
        lab("~", pad=(3, 0))
        ent(self.ylim_hi_var, "纵轴上限（数值）。留空 = 自动。")

        b = ttk.Button(row, text="清空", width=5, style="GV.TButton",
                       command=self._lim_clear)
        b.pack(side=tk.LEFT, padx=(10, 0))
        ToolTip(b, "所有通道的 X / Y 范围全部清空，回到自动缩放。")

        self._lim_hint = tk.Label(row, text="留空 = 自动", background=BAR_BG,
                                  foreground="#777777",
                                  font=(UI_FONT, 9))
        self._lim_hint.pack(side=tk.LEFT, padx=(10, 0))
        flowify(row)


    # ---- Y 范围的作用目标（下拉框） ----

    def _lim_targets(self):
        """下拉里的选项：全部通道 + 本文件实际有的通道。"""
        vals = [self.LIM_ALL]
        for ch in (getattr(self, "_avail_imu", None) or IMU_CHANNELS):
            vals.append(ch.upper())
        if getattr(self, "_has_strain", True):
            vals.append("应变片")
        return vals


    def _lim_target_key(self, label=None):
        """下拉文字 → 内部键（"全部" / "az" / … / "strain"）。"""
        s = str(label if label is not None else self.lim_ch_var.get()).strip()
        if not s or s == self.LIM_ALL:
            return "全部"
        if s == "应变片":
            return "strain"
        return s.lower()


    def _lim_refresh_targets(self):
        """换文件后通道变了：下拉选项跟着换，选中的那个不在了就回到「全部」。"""
        cb = getattr(self, "lim_ch_combo", None)
        if cb is None:
            return
        vals = self._lim_targets()
        try:
            cb.configure(values=vals)
            if str(self.lim_ch_var.get()) not in vals:
                self.lim_ch_var.set(self.LIM_ALL)
                self._lim_last_key = "全部"
                lo, hi = self._ylim_map.get("全部", (None, None))
                self.ylim_lo_var.set("" if lo is None else f"{lo:g}")
                self.ylim_hi_var.set("" if hi is None else f"{hi:g}")
        except (tk.TclError, AttributeError):
            pass


    def _lim_save(self, key):
        """把输入框里的两个数存进 key 那一格（填错 / 留空就删掉这格）。"""
        y0 = self._lim_val(self.ylim_lo_var)
        y1 = self._lim_val(self.ylim_hi_var)
        if y0 is not None and y1 is not None and y1 > y0:
            self._ylim_map[key] = (y0, y1)
        else:
            self._ylim_map.pop(key, None)


    def _lim_sync(self):
        """输入框里正在编辑的值先落盘到「上一次选中的那一格」。"""
        self._lim_save(getattr(self, "_lim_last_key", "全部"))


    def _lim_on_target(self, _event=None):
        """切换 Y 的作用目标：先把当前输入存好，再把这个通道的值读出来。"""
        self._lim_save(getattr(self, "_lim_last_key", "全部"))
        key = self._lim_target_key()
        self._lim_last_key = key
        lo, hi = self._ylim_map.get(key, (None, None))
        self.ylim_lo_var.set("" if lo is None else f"{lo:g}")
        self.ylim_hi_var.set("" if hi is None else f"{hi:g}")
        self._lim_update_hint()
        if self.log is not None:
            self.refresh(keep_sel=True)


    @staticmethod
    def _lim_val(var):
        """输入框里的一个数；空 / 非数字返回 None。"""
        try:
            s = str(var.get()).strip()
        except (AttributeError, tk.TclError):
            return None
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None


    def _manual_lims(self):
        """返回 (x, y)：x 是全局横轴，y 是**当前选中目标**的纵轴；没有就 None。"""
        self._lim_sync()
        x0 = self._lim_val(self.xlim_lo_var)
        x1 = self._lim_val(self.xlim_hi_var)
        x = (x0, x1) if (x0 is not None and x1 is not None and x1 > x0) else None
        return x, self._ylim_map.get(self._lim_target_key())


    def _manual_ylim(self, ch):
        """某个通道手填的纵轴范围：先找它自己那份，再退到「全部通道」。"""
        self._lim_sync()
        key = "strain" if ch == "strain" else ch
        y = self._ylim_map.get(key)
        if y:
            return y
        return self._ylim_map.get("全部")


    def _lim_changed(self, _event=None):
        """打字时防抖重画（别每敲一个字符就整图重绘）。"""
        if self._lim_job:
            try:
                self.after_cancel(self._lim_job)
            except tk.TclError:
                pass
        self._lim_job = self.after(450, self._lim_apply_now)


    def _lim_apply_now(self, _event=None):
        """回车 / 失焦 / 防抖到点：按当前输入重画。"""
        if self._lim_job:
            try:
                self.after_cancel(self._lim_job)
            except tk.TclError:
                pass
            self._lim_job = None
        self._lim_sync()
        self._lim_update_hint()
        if self.log is not None:
            self.refresh(keep_sel=True)


    def _lim_clear(self):
        for v in (self.xlim_lo_var, self.xlim_hi_var,
                  self.ylim_lo_var, self.ylim_hi_var):
            v.set("")
        self._ylim_map.clear()
        self._lim_apply_now()


    def _lim_update_hint(self):
        """行尾提示：填了就说按手填画、作用在哪个通道；填错了说清哪里不对。"""
        if self._lim_hint is None:
            return
        x, y = self._manual_lims()
        x0 = self._lim_val(self.xlim_lo_var)
        x1 = self._lim_val(self.xlim_hi_var)
        y0 = self._lim_val(self.ylim_lo_var)
        y1 = self._lim_val(self.ylim_hi_var)
        tgt = str(self.lim_ch_var.get()) or self.LIM_ALL
        msg, color = "留空 = 自动", "#777777"
        bad = []
        if x0 is not None and x1 is not None and x1 <= x0:
            bad.append("X 上限要大于下限")
        if y0 is not None and y1 is not None and y1 <= y0:
            bad.append("Y 上限要大于下限")
        if bad:
            msg, color = "；".join(bad), "#b00020"
        elif x and y:
            msg, color = f"X 手填 · Y 只作用于{tgt}", "#0a7a2f"
        elif x:
            msg, color = "X 按手填，Y 自动", "#0a7a2f"
        elif y:
            msg, color = f"{tgt} 的 Y 按手填，其余自动", "#0a7a2f"
        try:
            self._lim_hint.configure(text=msg, foreground=color)
        except tk.TclError:
            pass


    def _apply_manual(self, ax, x, y):
        """把手填的上下限盖到这张子图上（最后一步，压过自动缩放）。"""
        if y:
            ax.set_ylim(*y)
        if x:
            ax.set_xlim(*x)


    def _note_out_of_range(self, ax, lo, hi, y):
        """手填的 Y 把整条波形挡在框外时写一句提示，免得以为图坏了。"""
        if not y or not (np.isfinite(lo) and np.isfinite(hi)):
            return
        if hi < y[0] or lo > y[1]:
            ax.text(0.5, 0.5, f"波形在填的范围外（{lo:.0f} ~ {hi:.0f}）",
                    ha="center", va="center", transform=ax.transAxes,
                    fontsize=9, color="#999999")


    def _on_tab_changed(self, _event=None):
        try:
            cur = str(self.nb.select())
        except tk.TclError:
            return
        # 离开「设备配置」页就把串口还回去：那边只是在线改参数用，
        # 没必要一直占着 COM 口（实时采集、usbipd 都要用）。
        dev = getattr(self, "imu_dev", None)
        if dev is not None and cur != str(self.page_dev) and dev.link is not None:
            try:
                dev._disconnect()
            except Exception:              # noqa: BLE001
                pass
        if cur == str(self.page_calc):
            self._ensure_calc()
        elif cur == str(self.page_knee):
            existed = self.knee_panel is not None
            self._ensure_knee()
            # 拐点页吃的是「计算」页当前那条表达式，用户很可能刚在那边改过
            # 公式再切回来，所以每次切到这里都重算一次（首次创建时自己会算）
            if existed and self.knee_panel is not None:
                try:
                    self.knee_panel.plot()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_spec):
            self._ensure_spec()
        elif cur == str(self.page_mesh):
            self._ensure_mesh()
            if self.mesh_panel is not None:
                try:
                    self.mesh_panel.on_show()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_filter):
            self._ensure_filter()
            if self.filter_panel is not None:
                try:
                    self.filter_panel.on_show()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_bst):
            self._ensure_bst()
            if self.bst_panel is not None:
                try:
                    self.bst_panel.on_show()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_stat):
            self._stat_on_show()
        elif cur == str(self.page_dev):
            self._ensure_imu_dev()
        elif cur == str(self.page_wave):
            # 隐藏再显示后 matplotlib 画布可能变空白，重画一次
            try:
                self.canvas.draw_idle()
            except Exception:   # noqa: BLE001
                pass


    # ---------------- 实时采集 / 设备配置 ----------------

    def _ensure_imu_dev(self):
        """惰性创建「设备配置」页。"""
        if self.imu_dev is not None:
            # 已经建过：每次切回来重新读一遍 sdkconfig，避免界面显示的还是
            # 上次的快照（用户在 WSL 里改过文件、或另一处写入过配置）。
            self.imu_dev._load_config(silent=True)
            return self.imu_dev
        self.imu_dev = ImuDevicePanel(self.page_dev, self)
        self.imu_dev.pack(fill=tk.BOTH, expand=True)
        return self.imu_dev


    def _toggle_live(self):
        """波形页：文件回放 ⇄ 实时采集（六轴直接画在这一页）。"""
        if self._live_on:
            self._live_off()
            return
        if self.imu_live is None:
            self.imu_live = ImuLivePanel(self.page_wave, self,
                                         on_exit=self._live_off)
        else:
            # 面板只建一次，但 sdkconfig 可能被改过（用户直接编辑、或设备配置页
            # 写入过）。每次进实时模式重新同步一次 ODR / 量程，否则界面会一直
            # 用第一次读到的旧值，波形数值和帧率都会对不上。
            if not self.imu_live.collecting:
                self.imu_live._preset_from_project()
        self._live_on = True
        for w in (self._view_bar, self._lim_row, self._wave_chart):
            try:
                w.pack_forget()
            except Exception:               # noqa: BLE001
                pass
        self.imu_live.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.btn_live.configure(text="退出实时")


    def _live_off(self):
        if self.imu_live is not None:
            try:
                self.imu_live._stop()
            except Exception:               # noqa: BLE001
                pass
            self.imu_live.pack_forget()
        self._live_on = False
        # 按原顺序重新铺回去：查看栏 → 坐标范围栏 → 文件波形图
        self._view_bar.pack(side=tk.TOP, fill=tk.X)
        self._lim_row.pack(side=tk.TOP, fill=tk.X)
        self._wave_chart.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.btn_live.configure(text="实时采集")
        try:
            self.canvas.draw_idle()
        except Exception:                   # noqa: BLE001
            pass


    def destroy(self):
        for p in (getattr(self, "imu_live", None),
                  getattr(self, "imu_dev", None)):
            if p is not None:
                try:
                    p.shutdown()
                except Exception:           # noqa: BLE001
                    pass
        super().destroy()


    def _ensure_calc(self):
        """惰性创建计算面板。"""
        if self.calc_panel is not None:
            return
        self.calc_panel = CalcPanel(self.page_calc, self)
        self.calc_panel.pack(fill=tk.BOTH, expand=True)


    def _ensure_knee(self):
        """惰性创建拐点面板。"""
        if self.knee_panel is not None:
            return
        self.knee_panel = KneePanel(self.page_knee, self)
        self.knee_panel.pack(fill=tk.BOTH, expand=True)


    def _ensure_spec(self):
        """惰性创建频谱面板。"""
        if self.spec_panel is not None:
            return
        self.spec_panel = SpectrumPanel(self.page_spec, self)
        self.spec_panel.pack(fill=tk.BOTH, expand=True)


    def _ensure_mesh(self):
        """惰性创建网床面板。"""
        if self.mesh_panel is not None:
            return
        self.mesh_panel = MeshPanel(self.page_mesh, self)
        self.mesh_panel.pack(fill=tk.BOTH, expand=True)


    def _ensure_filter(self):
        """惰性创建筛选面板。"""
        if self.filter_panel is not None:
            return
        self.filter_panel = FilterPanel(self.page_filter, self)
        self.filter_panel.pack(fill=tk.BOTH, expand=True)


    def _ensure_bst(self):
        """惰性创建偏移面板。"""
        if self.bst_panel is not None:
            return
        self.bst_panel = BstPanel(self.page_bst, self)
        self.bst_panel.pack(fill=tk.BOTH, expand=True)


    def _make_chart(self, area):
        self.fig = _mpl.Figure(figsize=(12.5, 8.2), dpi=100)

        # 工具栏贴底，画布占满剩余
        tb_frame = tk.Frame(area)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=area)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.mpl_toolbar = _mpl.NavigationToolbar2Tk(self.canvas, tb_frame)
        self.mpl_toolbar.update()

        # 画布尺寸跟随页面。
        #
        # 这里必须用 add="+" 追加绑定，不能直接 bind 覆盖：
        # matplotlib 自己在画布的 <Configure> 上绑了 resize()，它做两件事——
        #   1) 按新像素尺寸重设 Figure；
        #   2) 把真正贴在画布上的那张位图（_tkphoto）也改成同样大小。
        # 一旦把它覆盖掉，第 2 步就再也不会执行，位图永远停在初始尺寸
        # （1250x820 这种），窗口一放大，图就只显示左上角那一块，
        # 右边一列子图和底部应变片被裁掉 —— 也就是"最大化后少了一节"。
        cv = self.canvas.get_tk_widget()
        cv.bind("<Configure>", self._on_chart_resize, add="+")
        self._last_cv_size = None

        # 滚轮翻条不在画布上单独绑，改绑在整个窗口上（见 _bind_keys），
        # 这样波形 / 数据表 / 统计 / 计算 / 频谱 五页都能用滚轮翻。

        # ---- 框选时段：在波形上按住左键拖一段，频谱页可只算这一段 ----
        # 走 matplotlib 的事件系统（拿得到 inaxes / xdata），不用 tk 的
        # <Button-1>——那边给的是 tk.Event，没有坐标轴和数值坐标。
        # 工具栏在缩放/平移时 _sel_press 自己会退让，不抢它的左键。
        self.canvas.mpl_connect("button_press_event", self._sel_press)
        self.canvas.mpl_connect("motion_notify_event", self._sel_drag)
        self.canvas.mpl_connect("button_release_event", self._sel_release)
        # 兜底：拖到画布外面松开时 matplotlib 收不到 release，用 tk 这层收尾
        cv.bind("<ButtonRelease-1>", self._sel_release_outside, add="+")

        self._rebuild_axes()

        # 高分屏（125% / 150% 缩放）下，第一次 <Configure> 可能发生在
        # matplotlib 拿到 DPI 比例之前，算出来的 Figure 会比画布大 1.25 倍；
        # 等窗口真正显示出来后再对齐一次，保证首屏就不被裁。
        cv.bind("<Map>", lambda e: self.after(80, self._sync_canvas), add="+")
        self.after(120, self._sync_canvas)


    def _on_chart_resize(self, event):
        """画布尺寸变化后重排子图边距。

        Figure 尺寸与位图尺寸由 matplotlib 自己的 <Configure> 处理
        （用 add="+" 绑定，排在它后面执行），这里只负责边距，
        不要再手工 set_size_inches，否则两者会打架。
        """
        w, h = event.width, event.height
        if w < 120 or h < 80:
            return
        if (w, h) == self._last_cv_size:
            return
        self._last_cv_size = (w, h)
        # 重排子图间距，让新尺寸下标题/刻度不被切
        self._wave_adjust()
        if self.log is None:
            return          # 还没数据，先不画（省掉一次空图全量绘制）
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass


    def _strain_name(self):
        """「数值」通道的显示名：应变片 / IMU az（PointLog）。"""
        if self.log is None:
            return "应变片"
        return getattr(self.log, "strain_name", "应变片")


    def _bind_keys(self):
        # ←→↑↓ 逐条翻，跨测点连续走（和滚轮一致）
        self.bind("<Left>", lambda e: self.prev_block())
        self.bind("<Right>", lambda e: self.next_block())
        self.bind("<Up>", lambda e: self.prev_block())
        self.bind("<Down>", lambda e: self.next_block())
        self.bind("<Prior>", lambda e: self.prev_point())   # PageUp：跳测点
        self.bind("<Next>", lambda e: self.next_point())    # PageDown：跳测点
        self.bind("<Home>", lambda e: self.first_block())
        self.bind("<End>", lambda e: self.last_block())
        self.bind("<Control-o>", lambda e: self._pick_dir_list())
        self.bind("<Escape>", lambda e: self._cancel_folder())

        # 滚轮翻条：绑在窗口上，五个标签页通用（子控件的事件会冒泡上来）
        self.bind("<MouseWheel>", self._on_wheel, add="+")
        self.bind("<Button-4>", self._on_wheel_linux, add="+")
        self.bind("<Button-5>", self._on_wheel_linux, add="+")


    # ---------------- 打开文件 ----------------

    def open_file(self):
        # 允许一次多选：选了几个就当成一批合并计算（同一坐标的数据首尾相接）
        paths = filedialog.askopenfilenames(
            title="选择日志 / IMU 数据文件（可 Ctrl/Shift 多选）",
            initialfile="pres_wave.log",
            filetypes=[("日志与 IMU CSV", "*.log *.txt *.csv"),
                       ("日志文件", "*.log"), ("IMU 数据 CSV", "*.csv"),
                       ("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        paths = [p for p in paths if p]
        if len(paths) == 1:
            self.open_path(paths[0])
        else:
            self.open_files_together(paths)


    def _set_cursor(self, value):
        """安全设置鼠标指针（窗口可能已被销毁）。"""
        try:
            self.configure(cursor=value)
        except tk.TclError:
            pass


    def _set_file_label(self, text):
        try:
            self.file_var.set(text)
        except tk.TclError:
            pass


    def open_path(self, path):
        try:
            self.configure(cursor="watch")
            self.file_var.set("解析中…")
            self.update_idletasks()
        except tk.TclError:
            return
        try:
            log = load_log(path)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("错误", f"解析文件失败：\n{e}", parent=self)
            self._set_file_label("未打开文件")
            return
        finally:
            self._set_cursor("")

        name = path.replace("\\", "/").split("/")[-1]

        if not log.blocks and getattr(log, "fmt", "") == "time":
            messagebox.showerror(
                "错误",
                "该文件是时间查日志，没有波形数据；时间页已删除。\n"
                "请打开 probe / 网格 / 采集记录等带数据的日志。",
                parent=self)
            self._set_file_label("未打开文件")
            return

        if not log.blocks:
            messagebox.showerror(
                "错误",
                "该文件没有解析到任何数据块。\n"
                "支持：probe 块（新采集固件）、#PT 块（PRTOUCH_GRID_LOG）、"
                "=== POINT #N === 采集记录格式、实时采集的 IMU CSV，"
                "以及逐帧加速度 CSV（frame,capture_id,sample,time_ms,y_raw）。",
                parent=self)
            self._set_file_label("未打开文件")
            return

        kind_map = {"probe": "probe", "grid": "网格", "point": "采集记录",
                    "presbuf": "presbuf（无坐标）", "imu_csv": "IMU 实时采集 CSV",
                    "yraw_csv": "逐帧加速度 CSV"}
        self._attach_log(log, name, kind_map.get(getattr(log, "fmt", "grid"),
                                                 "网格"))


    def _attach_log(self, log, name, kind):
        """把一个日志（单文件或文件夹索引）接到界面上，五个标签页共用。"""
        if self.log is not None:
            self.log.close()
        self.log = log

        # 网床页：打开新文件时当前就在这个页签上时不会触发 <<NotebookTabChanged>>，
        # 必须主动刷一次，否则还停在上一个文件的网床结果
        if self.mesh_panel is not None:
            try:
                self.mesh_panel.on_show()
            except Exception:              # noqa: BLE001
                pass

        # 偏移页：同理，bst_zoft 跟着文件走
        if self.bst_panel is not None:
            try:
                self.bst_panel.on_show()
            except Exception:              # noqa: BLE001
                pass

        # 新格式 / 老格式都没有硬件 tick，表格里把 tick 列改叫「序号」
        fmt = getattr(log, "fmt", "grid")
        tick_txt = "tick" if fmt == "grid" else "序号"
        try:
            self.tree_strain.heading("tick", text=tick_txt)
            self.tree_imu.heading("tick", text=tick_txt)
        except tk.TclError:
            pass

        # 本文件实际有哪些通道：有多少显示多少（六轴 / 只有 az / 只有应变片…）
        self._avail_imu = list(getattr(log, "imu_channels", IMU_CHANNELS))
        self._has_strain = bool(getattr(log, "has_strain", True))

        # 按实际通道调整界面（没有 IMU 就只留单通道；缺轴就只画有的）
        # 数据表标题跟着通道名走（应变片 / IMU az）
        self._apply_channel_layout()
        try:
            self._strain_title_lbl.configure(text=f"{self._strain_name()}明细")
        except tk.TclError:
            pass

        # 默认正序；「倒序」只作为手动切换的显示开关，不改变数据本身
        self.reverse_var.set(False)

        # 下拉：测点列表（勾选状态随文件清空）
        self._calc_excluded = set()
        # 换了文件以后「测点前 N 个」可能超过新文件的点数：夹到实际点数，
        # 免得标题写着「只算前 25 个」而文件里只有 10 个
        try:
            if getattr(self, "stat_npt_var", None) is not None:
                _tot = len(log.points)
                _v = int(round(float(str(self.stat_npt_var.get()).strip() or 0)))
                if _v > _tot:
                    self.stat_npt_var.set(str(_tot))
        except (TypeError, ValueError, tk.TclError):
            pass
        self._suppress = True
        self.point_menu.set_points(log.points, log.point_total())
        self.point_menu.current(0)
        self._suppress = False

        smax = log.sample_total(log.points[0]["point"]) or 1
        self.sample_spin.configure(from_=1, to=smax)

        # 调平下拉：只有带 run 参数的 probe 文件才有（网格/采集记录是单点重复测试）
        runs = getattr(log, "runs", [])
        if runs:
            self.run_combo.configure(state="readonly",
                                     values=[f"第 {r} 次" for r in runs])
            self.run_var.set(f"第 {runs[0]} 次")
        else:
            self.run_combo.configure(state="disabled", values=[])
            self.run_var.set("—")

        self.cur_point = log.points[0]["point"]
        self.cur_sample = 1
        self.cur_idx = log.find_block(self.cur_point, 1) or 0

        # 统计页：换文件了，旧结果全部作废；通道下拉按新文件重建
        self._stat_token += 1          # 作废还在跑的后台任务
        self._stat_busy = False
        self._stat_rows = []
        self._stat_key = None
        self._stat_fill_channels()

        drop_note = ""
        drop = getattr(log, "dropped", 0)
        if drop:
            drop_note = f"   |   已忽略 {drop} 块"

        if fmt == "merge":
            fail_note = ""
            if getattr(log, "n_failed", 0):
                fail_note = f"   |   {log.n_failed} 个文件没读出来"
            drop_txt = ""
            if drop:
                drop_txt = f"   |   已忽略 {drop} 块"
            info = (f"{name}   |   {log.n_files} 文件 · {log.n_blocks} 块"
                    f"   |   {log.point_total()} 测点 × {smax} 采样"
                    f"{drop_txt}{fail_note}")
        elif fmt == "presbuf":
            info = (f"{name}   |   {kind}   |   {log.n_blocks} 块"
                    f"（按文件顺序全部显示）{drop_note}")
        elif fmt == "imu_csv":
            pts_txt = " / ".join(str(p.get("label") or p["point"])
                                 for p in log.points)
            info = (f"{name}   |   {kind}   |   {pts_txt}"
                    f"   |   共 {getattr(log, 'n_rows', 0)} 点（原始值）")
        elif fmt == "yraw_csv":
            fs = float(getattr(log, "fs", float("nan")))
            fs_txt = f"{fs:.1f} Hz" if fs == fs else "未知"
            info = (f"{name}   |   {kind}   |   {log.n_blocks} 帧"
                    f"   |   共 {getattr(log, 'n_rows', 0)} 点（y_raw → ay）"
                    f"   |   采样率 {fs_txt}（按 time_ms 估算）")
        elif runs:
            info = (f"{name}   |   {kind}  |   {log.point_total()} 测点 × "
                    f"{smax} 采样   |   共 {max(runs)} 次调平{drop_note}")
        else:
            info = (f"{name}   |   {kind}  |   {log.point_total()} 测点 × "
                    f"{smax} 采样{drop_note}")
        self.file_var.set(info)
        # 标题显示软件名（不带版本号，按用户要求）；加载文件后补上文件名
        self.title(f"{APP_TITLE} —— {name}")
        self.refresh()

        # 筛选页：换文件时它可能正开着。放在 refresh() 之后 —— 此时计算页
        # 已按新文件的通道把默认表达式对齐（on_parent_changed），筛选页的
        # 「计算页公式 (同步)」读到的才是新文件该用的那条公式，而不是上一份的。
        if self.filter_panel is not None:
            try:
                self.filter_panel.on_show()
            except Exception:              # noqa: BLE001
                pass


    # ---------------- 导航 ----------------

    def _sample_max(self):
        if self.log is None:
            return 1
        return self.log.sample_total(self.cur_point) or 1


    def _on_point_exclude(self, excluded):
        """测点下拉里勾掉的点：统计不再算它们。"""
        self._calc_excluded = set(excluded)
        if self._stat_rows or self._stat_busy:
            self._stat_go(force=True)


    def _on_point_selected(self, _event=None):
        if self._suppress or self.log is None:
            return
        pos = self.point_menu.current()
        if pos < 0:
            return
        p = self.log.points[pos]
        self.cur_point = p["point"]
        self.sample_spin.configure(from_=1, to=p["count"] or 1)
        self.set_sample(min(self.cur_sample, p["count"] or 1))


    def _on_sample_spin(self):
        if self._suppress or self.log is None:
            return
        try:
            v = int(float(self.sample_var.get()))
        except ValueError:
            self.sample_var.set(str(self.cur_sample))
            return
        self.set_sample(v)


    def set_sample(self, sample):
        if self.log is None:
            return
        sample = max(1, min(self._sample_max(), int(sample)))
        idx = self.log.find_block(self.cur_point, sample)
        if idx is None:
            return
        self.cur_sample = sample
        self.cur_idx = idx
        self.refresh()


    def prev_sample(self):
        self.set_sample(self.cur_sample - 1)


    def next_sample(self):
        self.set_sample(self.cur_sample + 1)


    # ---- 跨测点连续翻（滚轮 / 方向键 / ◀▶ 用） ----

    def prev_block(self):
        self.step_block(-1)


    def next_block(self):
        self.step_block(1)


    def first_block(self):
        self._goto_block(0)


    def last_block(self):
        if self.log is None or not self.log.blocks:
            return
        self._goto_block(self.log.n_blocks - 1)


    def step_block(self, delta):
        """按全局块序号前后移动 delta 条，可以跨测点。

        块在索引里是**按测点分组**的（见 ProbeLog._build_index）：同一个点的
        各次采集连续排在一起，所以往下滚就是「这个点的第 1、2、3…次」，
        滚到该点最后一条才进下一个点，不用先翻完一整轮其它点。
        """
        if self.log is None or not self.log.blocks:
            return
        self._goto_block(self.cur_idx + int(delta))


    def _goto_block(self, idx):
        """跳到全局第 idx 条，并把「测点 / 采样」两个控件同步过去。"""
        if self.log is None or not self.log.blocks:
            return
        idx = max(0, min(self.log.n_blocks - 1, int(idx)))
        blk = self.log.block_meta(idx)
        self.cur_idx = idx
        self.cur_point = blk["point"]
        self.cur_sample = blk["sample"]

        pts = [p["point"] for p in self.log.points]
        if self.cur_point in pts:
            self._suppress = True
            try:
                self.point_menu.current(pts.index(self.cur_point))
                # 各测点的条数可能不一样（有的是 6 条、有的是 3 条）
                self.sample_spin.configure(
                    from_=1, to=self.log.sample_total(self.cur_point) or 1)
            finally:
                self._suppress = False
        self.refresh()


    def prev_point(self):
        if self.log is None:
            return
        pts = [p["point"] for p in self.log.points]
        if self.cur_point not in pts:
            return
        k = pts.index(self.cur_point)
        self._goto_point_pos((k - 1) % len(pts))


    def next_point(self):
        if self.log is None:
            return
        pts = [p["point"] for p in self.log.points]
        if self.cur_point not in pts:
            return
        k = pts.index(self.cur_point)
        self._goto_point_pos((k + 1) % len(pts))


    def _goto_point_pos(self, pos):
        self._suppress = True
        self.point_menu.current(pos)
        self._suppress = False
        p = self.log.points[pos]
        self.cur_point = p["point"]
        self.sample_spin.configure(from_=1, to=p["count"] or 1)
        self.set_sample(1)


    def _on_run_selected(self, _event=None):
        """选择了调平次数：跳到该次调平的第一块。"""
        if self.log is None or not self.log.runs:
            return
        s = self.run_var.get()
        try:
            run = int(s.replace("第", "").replace("次", "").strip())
        except ValueError:
            return
        idx = self.log.first_block_of_run(run)
        if idx is None:
            return
        b = self.log.block_meta(idx)
        self.cur_idx = idx
        self.cur_point = b["point"]
        self.cur_sample = b["sample"]
        pts = [p["point"] for p in self.log.points]
        if self.cur_point in pts:
            self._suppress = True
            self.point_menu.current(pts.index(self.cur_point))
            self.sample_spin.configure(
                from_=1, to=self.log.sample_total(self.cur_point) or 1)
            self._suppress = False
        self.refresh()


    # 这些控件自带滚动条/可滚动内容/输入框，滚轮留给它们自己用
    _WHEEL_OWN = (ttk.Entry, tk.Entry, ttk.Spinbox, tk.Spinbox,
                  ttk.Combobox, ttk.Treeview, tk.Text, tk.Listbox,
                  tk.Scrollbar, ttk.Scrollbar)


    def _on_wheel(self, event):
        """滚轮翻数据条：整个窗口都生效，五个标签页通用。

        波形 / 计算 / 频谱三页的图上滚 = 上一条，下滚 = 下一条，
        跨测点连续走；按住 Ctrl 一次跳 10 条。
        数据表、统计文字、下拉列表、输入框这些自己会滚动的控件不抢。
        """
        if self.log is None:
            return
        if isinstance(event.widget, self._WHEEL_OWN):
            return
        # Ctrl + 滚轮：一次跳 10 条，长文件快速翻
        step = 10 if (event.state & 0x0004) else 1
        if event.delta > 0:
            self.step_block(-step)
        elif event.delta < 0:
            self.step_block(step)
        return "break"


    def _on_wheel_linux(self, event):
        """Linux 下滚轮是 Button-4 / Button-5，没有 delta。"""
        if self.log is None:
            return
        if isinstance(event.widget, self._WHEEL_OWN):
            return
        self.step_block(-1 if event.num == 4 else 1)
        return "break"


    # ---------------- 刷新 ----------------

    def refresh(self, keep_sel=False):
        if self.log is None:
            return
        blk = self.log.block_meta(self.cur_idx)
        strain, imu = self.log.load_block(self.cur_idx)
        self._update_view_hint(len(imu))    # 顺带标一句「本块 IMU 超 650 点」

        # 记下当前块的时间列：框选时要按它把「点号」换算成「时刻」，
        # 这样同一个选区对应到应变片和 IMU（点数不同）上都是同一段时间
        self._cur_imu_t = (np.asarray(imu[:, 1], dtype=float)
                           if len(imu) else None)
        self._cur_strain_t = (np.asarray(strain[:, 1], dtype=float)
                              if len(strain) else None)
        if not keep_sel and self.sel_time is not None:
            # 换了数据块/文件，旧的选区已经没有意义
            self.sel_time = self.sel_idx = None
            self._sel_src_n = 0
            self._sel_update_label()
            self._sel_notify_spec()

        self._suppress = True
        self.sample_var.set(str(self.cur_sample))
        self._suppress = False

        # V34：「纵轴/横轴固定」及其后台扫描已删，换文件不再需要重扫。

        # 全局位置（跨测点连续编号）—— 滚轮 / 方向键翻的就是这个序号
        # 后面再带一句「本测点第几次」，滚轮时一眼看出这个点还剩多少次
        fmt = getattr(self.log, "fmt", "grid")
        if fmt in ("imu_csv", "yraw_csv"):
            lbl = blk.get("label") or ""
            self.pos_var.set(
                f"第 {self.cur_idx + 1}/{self.log.n_blocks} 条"
                f"　·　测点 {blk['point']} {lbl}".rstrip())
        else:
            pt_cnt = self.log.sample_total(blk["point"]) or 0
            self.pos_var.set(
                f"第 {self.cur_idx + 1}/{self.log.n_blocks} 条"
                f"　·　测点 {blk['point']} 第 {blk['sample']}/{pt_cnt} 次")

        # 同步调平下拉（只有带 run 的 probe 文件才有）
        if self.log.runs and self.log.fmt == "probe":
            r = blk.get("run") or 0
            if r:
                self._suppress = True
                self.run_var.set(f"第 {r} 次")
                self._suppress = False

        if self.view_mode == "all":
            self._draw_all(strain, imu)
        else:
            self._draw_single(strain, imu)

        # ---- 总标题 ----
        if fmt == "probe":
            extra = f"第 {blk['sample']} 次采集"
            run = blk.get("run") or 0
            if run:
                rtot = blk.get("run_total") or 0
                extra += f"    第 {run} 次调平" + (f"/共 {rtot} 次" if rtot else "")
        elif fmt == "point":
            z = blk.get("z")
            ztxt = f"    trigger_z={z:.4f}" if z is not None else ""
            extra = f"第 {blk['sample']} 次采样{ztxt}"
        elif fmt == "presbuf":
            extra = (f"第 {blk['sample']} 次采样"
                     f"（共 {self.log.n_blocks} 块）")
        elif fmt == "merge":
            # 文件夹模式：第 N 次是「这个测点在所有文件里的第 N 块」，
            # 后面缀上这一块来自哪个文件，别让人以为是一个大文件
            z = blk.get("z")
            ztxt = f"  z={z:.4f}" if z is not None else ""
            extra = (f"第 {blk['sample']} 次采样{ztxt}"
                     f"    ← {blk.get('src_name') or '—'}")
        elif fmt == "imu_csv":
            extra = f"连续采样 · 共 {blk.get('rows', 0)} 点"
            if getattr(self, "_wave_downsampled", False):
                extra += " · 波形按像素压缩显示，放大可看细节"
        elif fmt == "yraw_csv":
            fs = blk.get("fs")
            fs_txt = (f" · 采样率 {float(fs):.1f} Hz"
                      if fs is not None and np.isfinite(float(fs)) else "")
            extra = f"逐帧采集 · 共 {blk.get('rows', 0)} 点{fs_txt}"
            if getattr(self, "_wave_downsampled", False):
                extra += " · 波形按像素压缩显示，放大可看细节"
        else:
            extra = f"第 {blk['sample']} 次采样    z={blk['z']:.4f}"
        rev = "    倒序" if self.reverse_var.get() else ""
        # 有的老日志（扁平记录、没有 POINT 分组头）没有 X/Y，别让它炸
        if fmt in ("imu_csv", "yraw_csv") and blk.get("label"):
            coord = f"({blk['label']})"
        elif blk.get("x") is None or blk.get("y") is None:
            coord = "(无坐标)"
        else:
            coord = f"(X={blk['x']:.1f}, Y={blk['y']:.1f})"
        self.fig.suptitle(
            f"测点 {blk['point']}/{blk['point_total']}  "
            f"{coord}    {extra}{rev}",
            fontsize=10.5, fontweight="bold")

        self._wave_adjust()
        self._sel_draw()          # 选中时段的底色（数据被 clear 掉过，重新铺）
        self.canvas.draw()

        self._fill_tables(strain, imu)
        self._fill_stats(strain, imu, blk)

        if self.calc_panel is not None:
            self.calc_panel.on_parent_changed()
        if self.knee_panel is not None:
            self.knee_panel.on_parent_changed()
        if self.spec_panel is not None:
            self.spec_panel.on_parent_changed()
        self._stat_on_data_changed()


    def _coord_text(self, blk, with_z=False):
        """把块的 X/Y 格式化成文本。

        老日志（扁平记录、没有 `=== POINT #N X= Y= ===` 分组头）没有坐标，
        这时给「无坐标」而不是让 `f"{None:.3f}"` 抛 TypeError。
        """
        if blk.get("label"):
            return f"   {blk['label']}"
        if blk.get("x") is None or blk.get("y") is None:
            return "   无坐标"
        s = f"   X={blk['x']:.3f}  Y={blk['y']:.3f}"
        if with_z and blk.get("z") is not None:
            s += f"  z={blk['z']:.4f}"
        return s


    # ---------------- 导出 ----------------

    def _export_channels(self):
        """本文件实际有的通道：(键, 显示名)。"""
        items = [(c, IMU_TITLES.get(c, c)) for c in (self._avail_imu or [])]
        if self._has_strain:
            items.append(("raw", self._strain_name()))
        return items


    def export_current(self):
        """选一个坐标点和若干通道，导出该点每一次采集的全部时域。"""
        if self.log is None or not self.log.points:
            messagebox.showinfo("提示", "请先打开文件", parent=self)
            return
        chans = self._export_channels()
        if not chans:
            messagebox.showinfo("提示", "这个文件没有可导出的通道", parent=self)
            return
        win = tk.Toplevel(self)
        win.title("导出时域 CSV")
        win.transient(self)
        fit_geometry(win, 480, 460, min_w=380, min_h=320)
        tk.Label(win, text="导出选中测点的每一次采集，按时间接在一起。",
                 font=(UI_FONT, 9)).pack(anchor="w", padx=12, pady=(10, 4))

        row = tk.Frame(win)
        row.pack(fill=tk.X, padx=12)
        tk.Label(row, text="坐标点：", font=(UI_FONT, 9)).pack(side=tk.LEFT)
        labels = []
        ids = []
        for p in self.log.points:
            xs = f"{p['x']:g}" if p.get("x") is not None else "—"
            ys = f"{p['y']:g}" if p.get("y") is not None else "—"
            if p.get("label"):
                labels.append(f"#{p['point']}    {p['label']}")
            else:
                labels.append(f"#{p['point']}    X={xs}    Y={ys}")
            ids.append(p["point"])
        pt_var = tk.StringVar()
        combo = ttk.Combobox(row, textvariable=pt_var, values=labels,
                             state="readonly", width=28)
        combo.pack(side=tk.LEFT, padx=6)
        try:
            combo.current(ids.index(self.cur_point))
        except ValueError:
            combo.current(0)

        tk.Label(win, text="通道：", font=(UI_FONT, 9)).pack(
            anchor="w", padx=12, pady=(10, 2))
        box = tk.Frame(win)
        box.pack(fill=tk.X, padx=20)
        cvars = []
        for key, title in chans:
            v = tk.BooleanVar(value=True)
            cvars.append((key, v))
            tk.Checkbutton(box, text=f"{key}    {title}", variable=v,
                           font=(UI_FONT, 9), anchor="w").pack(anchor="w")

        def go():
            try:
                point = ids[labels.index(pt_var.get())]
            except ValueError:
                messagebox.showinfo("提示", "请选择坐标点", parent=win)
                return
            picked = [k for k, v in cvars if v.get()]
            if not picked:
                messagebox.showinfo("提示", "至少选一个通道", parent=win)
                return
            meta = next(p for p in self.log.points if p["point"] == point)
            xs = f"{meta['x']:g}" if meta.get("x") is not None else "na"
            ys = f"{meta['y']:g}" if meta.get("y") is not None else "na"
            path = filedialog.asksaveasfilename(
                parent=win, title="保存时域 CSV",
                defaultextension=".csv",
                initialfile=f"p{point}_X{xs}_Y{ys}.csv",
                filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
            if not path:
                return
            try:
                n = self._write_point_csv(path, point, picked)
            except OSError as e:
                messagebox.showerror("错误", f"导出失败：\n{e}", parent=win)
                return
            win.destroy()
            messagebox.showinfo("完成", f"已导出 {n} 次采集：\n{path}", parent=self)

        ttk.Button(win, text="导出", width=10, command=go).pack(pady=12)


    @staticmethod
    def _csv_num(v):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return ""
        if not np.isfinite(f):
            return ""
        return f"{f:.6g}"


    def _write_point_csv(self, path, point, picked):
        """该测点的全部采样写成一个 CSV。IMU 与单通道长度不同时分成两段。"""
        imu_ch = [c for c in picked if c in IMU_CHANNELS]
        want_raw = "raw" in picked
        raw_name = self._strain_name()
        idxs = [i for i in range(self.log.n_blocks)
                if self.log.block_meta(i).get("point") == point]
        loaded = []
        differ = False
        prev = self.file_var.get()
        try:
            for n_i, i in enumerate(idxs):
                self.file_var.set(f"导出 CSV  {n_i + 1}/{len(idxs)}")
                self.update_idletasks()
                blk = self.log.block_meta(i)
                strain, imu = self.log.load_block(i)
                strain = (np.asarray(strain) if strain is not None
                          else np.empty((0, 3)))
                imu = np.asarray(imu) if imu is not None else np.empty((0, 8))
                loaded.append((blk, strain, imu))
                if imu_ch and want_raw and len(imu) != len(strain):
                    differ = True
        finally:
            try:
                self.file_var.set(prev)
            except tk.TclError:
                pass

        def imu_vals(imu, k):
            return [self._csv_num(imu[k, IMU_COL0 + IMU_CHANNELS.index(c)])
                    for c in imu_ch]

        wrote = 0
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            if not differ:
                header = ["第几次", "t_s"] + list(imu_ch)
                if want_raw:
                    header.append(raw_name)
                w.writerow(header)
                for blk, strain, imu in loaded:
                    sample = blk.get("sample")
                    n = len(imu) if imu_ch else len(strain)
                    if n == 0:
                        continue
                    wrote += 1
                    for k in range(n):
                        if imu_ch:
                            t = float(imu[k, 1])
                            row = [sample, f"{t:.6f}"] + imu_vals(imu, k)
                        else:
                            t = float(strain[k, 1])
                            row = [sample, f"{t:.6f}"]
                        if want_raw:
                            row.append(self._csv_num(strain[k, 2])
                                       if k < len(strain) else "")
                        w.writerow(row)
            else:
                if imu_ch:
                    w.writerow(["第几次", "t_s"] + list(imu_ch))
                    for blk, strain, imu in loaded:
                        if not len(imu):
                            continue
                        wrote += 1
                        sample = blk.get("sample")
                        for k in range(len(imu)):
                            t = float(imu[k, 1])
                            w.writerow([sample, f"{t:.6f}"] + imu_vals(imu, k))
                    w.writerow([])
                if want_raw:
                    w.writerow(["第几次", "t_s", raw_name])
                    for blk, strain, imu in loaded:
                        if not len(strain):
                            continue
                        if not imu_ch:
                            wrote += 1
                        sample = blk.get("sample")
                        for k in range(len(strain)):
                            t = float(strain[k, 1])
                            w.writerow([sample, f"{t:.6f}",
                                        self._csv_num(strain[k, 2])])
        return wrote


    # ---------------- 计算窗口 ----------------

    def open_calc(self):
        """切到「计算」标签页（旧接口保留）。"""
        try:
            self.nb.select(self.page_calc)
        except tk.TclError:
            pass


    # ---------------- 供计算面板取数 ----------------

    def current_arrays(self):
        """返回 (env, title)。env 内含 ax..gz / t / idx 等 numpy 数组。"""
        if self.log is None:
            return None, "无数据"
        strain, imu = self.log.load_block(self.cur_idx)
        blk = self.log.block_meta(self.cur_idx)
        env = {}
        if len(imu):
            env = {ch: imu[:, IMU_COL0 + k].copy()
                   for k, ch in enumerate(IMU_CHANNELS)}
            env["t"] = imu[:, 1].copy()
            env["idx"] = np.arange(1, len(imu) + 1, dtype=float)
            title = (f"测点 {blk['point']}/{blk['point_total']} "
                     f"第 {blk['sample']} 次采样（{len(imu)} 点 IMU）")
        elif len(strain):
            # 老格式没有 IMU 六轴，单通道那一路其实就是 IMU az
            env = {self.single_var_name(): strain[:, 2].copy()}
            env["t"] = strain[:, 1].copy()
            env["idx"] = strain[:, 0].copy()
            title = (f"测点 {blk['point']}/{blk['point_total']} "
                     f"第 {blk['sample']} 次采样"
                     f"（{len(strain)} 点{self._strain_name()}）")
        else:
            return None, "无数据"
        return env, title


    def current_strain(self):
        if self.log is None:
            return None
        strain, _ = self.log.load_block(self.cur_idx)
        return strain


    def current_block_meta(self):
        if self.log is None:
            return None
        return self.log.block_meta(self.cur_idx)


    # ---------------- 打开文件夹（多个文件一起算） ----------------

    def open_folder(self):
        """选一个文件夹：里面所有日志**一起算**，但不合并成一个文件。"""
        init = None
        if self.log is not None and getattr(self.log, "path", ""):
            p = self.log.path
            init = p if os.path.isdir(p) else os.path.dirname(p)
        try:
            folder = filedialog.askdirectory(
                title="选择日志文件夹（含子目录也行）",
                initialdir=init, mustexist=True)
        except tk.TclError:
            folder = filedialog.askdirectory(title="选择日志文件夹")
        if folder:
            self.open_folder_path(folder)


    def open_folder_path(self, folder):
        """扫文件夹 → 后台建块索引 → 直接在主窗口里打开（不弹任何新窗口）。

        索引期间工具栏的文件名标签就是进度条；想中断按 Esc。
        """
        if not folder or not os.path.isdir(folder):
            return None
        if getattr(self, "_folder_busy", False):
            return None
        try:
            items = scan_log_folder(folder)
        except OSError as e:
            messagebox.showerror("错误", f"扫描文件夹失败：\n{e}", parent=self)
            return None
        if not items:
            messagebox.showinfo(
                "提示",
                "这个文件夹里没有找到 .log 文件（支持 .log / .txt，含子目录）。",
                parent=self)
            return None

        paths = [d["path"] for d in items]
        self._folder_total = len(paths)
        self._folder_word = "读取文件夹"
        self._folder_kind = "文件夹"
        self._folder_prev_label = self.file_var.get()
        self._folder_busy = True
        self._folder_alive = True
        self._folder_q = queue.Queue()
        self._set_cursor("watch")
        self._set_file_label(f"读取文件夹… 0/{len(paths)}")
        threading.Thread(target=self._folder_worker,
                         args=(folder, paths), daemon=True,
                         name="folder-index").start()
        self.after(80, self._folder_poll)
        return None


    def open_files_together(self, paths):
        """把选中的几个文件当成一批打开（和「打开文件夹」同一套逻辑）。

        目录栏里 Ctrl 多选文件走这里：不合并成一个新文件、不落盘，
        只是把这几份日志的块按 (X, Y) 归并成一张索引 —— 同一个坐标的
        块算同一个测点的不同次采集，统计页一次出整批的结论。
        """
        paths = [p for p in (paths or []) if p and os.path.isfile(p)]
        if not paths:
            return None
        if len(paths) == 1:
            return self.open_path(paths[0])
        if getattr(self, "_folder_busy", False):
            return None
        try:
            folder = os.path.commonpath(
                [os.path.dirname(os.path.abspath(p)) for p in paths])
        except ValueError:                  # 跨盘符：退到第一个文件所在目录
            folder = os.path.dirname(os.path.abspath(paths[0]))
        self._folder_total = len(paths)
        self._folder_word = f"读取 {len(paths)} 个文件"
        self._folder_kind = "多选"
        self._folder_prev_label = self.file_var.get()
        self._folder_busy = True
        self._folder_alive = True
        self._folder_q = queue.Queue()
        self._set_cursor("watch")
        self._set_file_label(f"{self._folder_word}… 0/{len(paths)}")
        threading.Thread(target=self._folder_worker,
                         args=(folder, paths), daemon=True,
                         name="folder-index").start()
        self.after(80, self._folder_poll)
        return None


    def _folder_worker(self, folder, paths):
        """后台线程：只建索引，不碰任何 Tk 控件。"""
        q = self._folder_q
        log = FolderLog(folder, paths)
        try:
            ok = log.build(
                progress=lambda i, n: q.put(("p", i, n)),
                should_stop=lambda: not self._folder_alive)
        except Exception as e:                  # noqa: BLE001
            q.put(("err", f"{type(e).__name__}: {e}"))
            return
        q.put(("done", log if ok else None))


    def _folder_poll(self):
        """主线程收进度 / 收结果。"""
        try:
            while True:
                msg = self._folder_q.get_nowait()
                kind = msg[0]
                if kind == "p":
                    _, i, name = msg
                    tot = max(int(getattr(self, "_folder_total", 1)), 1)
                    word = getattr(self, "_folder_word", "读取文件夹")
                    self._set_file_label(
                        f"{word}… {i}/{tot}（{i * 100 // tot}%）  {name}")
                    continue
                self._folder_busy = False
                self._set_cursor("")
                if kind == "err":
                    messagebox.showerror("错误",
                                         f"读取文件夹失败：\n{msg[1]}",
                                         parent=self)
                    self._set_file_label(getattr(
                        self, "_folder_prev_label", "未打开文件"))
                    return
                log = msg[1]
                if log is None:                 # 按 Esc 取消了
                    # 恢复到读之前那行信息（别留一句过期的进度）
                    self._set_file_label(getattr(
                        self, "_folder_prev_label", "未打开文件"))
                    return
                if not log.blocks:
                    messagebox.showerror(
                        "错误",
                        "这些文件里没有解析到任何数据块。\n"
                        "支持：probe 块（新采集固件）、#PT 块（PRTOUCH_GRID_LOG）、"
                        "以及 === POINT #N === 采集记录格式。",
                        parent=self)
                    self._set_file_label("未打开文件")
                    return
                name = os.path.basename(log.folder.rstrip("\\/")) or log.folder
                kind = getattr(self, "_folder_kind", "文件夹")
                if kind == "多选":
                    # 合并模式下面本来就会写「N 文件 · M 块」，
                    # 这里只标一句「多选」，别把文件数写两遍
                    name = f"{name}（多选）"
                self._attach_log(log, name, kind)
                return
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            if self._folder_busy:
                self.after(80, self._folder_poll)
        except tk.TclError:
            pass


    def _cancel_folder(self):
        """读取文件夹途中按 Esc：让后台线程在下一个文件处收手。"""
        if getattr(self, "_folder_busy", False):
            self._folder_alive = False
            self._set_file_label("正在取消…")
