# -*- coding: utf-8 -*-
"""数据表页：通道布局、表格生成与填充。

由原 grid_viewer.py 的 GridViewerWindow 按页拆出的 Mixin，
方法体未改动；主窗口多继承这几个 Mixin 拼回原来的类。
"""

import tkinter as tk
from tkinter import ttk

from waveanalyzer.config import IMU_CHANNELS, IMU_COL0, IMU_LOG_CAP, IMU_TITLES


class TablePageMixin:
    """数据表页"""


    def _make_tables(self, page):
        """数据表页：左 IMU 六轴明细、右应变片明细，并排显示。"""
        body = tk.Frame(page, bg="#f5f5f5")
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        # --- 左：IMU ---
        self.imu_wrap = tk.Frame(body, bg="#f5f5f5")
        tk.Label(self.imu_wrap, text="IMU 六轴明细", bg="#f5f5f5",
                 font=("Microsoft YaHei", 9, "bold"),
                 anchor="w").pack(side=tk.TOP, fill=tk.X, pady=(0, 2))
        box = tk.Frame(self.imu_wrap, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True)

        cols = ("idx", "tick", "t_s") + tuple(IMU_CHANNELS)
        self.tree_imu = ttk.Treeview(box, columns=cols, show="headings",
                                     height=6)
        for cid, text, w in (("idx", "点", 46), ("tick", "tick", 96),
                             ("t_s", "t_s", 88)):
            self.tree_imu.heading(cid, text=text)
            self.tree_imu.column(cid, width=w, anchor="center", stretch=False)
        for ch in IMU_CHANNELS:
            self.tree_imu.heading(ch, text=ch)
            self.tree_imu.column(ch, width=64, anchor="center", stretch=False)
        sb1 = ttk.Scrollbar(box, orient="vertical",
                            command=self.tree_imu.yview)
        self.tree_imu.configure(yscrollcommand=sb1.set)
        self.tree_imu.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb1.pack(side=tk.RIGHT, fill=tk.Y)

        # --- 右：应变片 / IMU az（PointLog）---
        self.strain_wrap = tk.Frame(body, bg="#f5f5f5")
        self._strain_title_lbl = tk.Label(
            self.strain_wrap, text="应变片明细", bg="#f5f5f5",
            font=("Microsoft YaHei", 9, "bold"), anchor="w")
        self._strain_title_lbl.pack(side=tk.TOP, fill=tk.X, pady=(0, 2))
        box2 = tk.Frame(self.strain_wrap, bg="#f5f5f5")
        box2.pack(fill=tk.BOTH, expand=True)

        cols2 = ("idx", "tick", "t_s", "raw")
        self.tree_strain = ttk.Treeview(box2, columns=cols2,
                                        show="headings", height=6)
        for cid, text, w in (("idx", "点", 56), ("tick", "tick", 120),
                             ("t_s", "t_s", 110), ("raw", "raw 原始值", 130)):
            self.tree_strain.heading(cid, text=text)
            self.tree_strain.column(cid, width=w, anchor="center",
                                    stretch=False)
        sb2 = ttk.Scrollbar(box2, orient="vertical",
                            command=self.tree_strain.yview)
        self.tree_strain.configure(yscrollcommand=sb2.set)
        self.tree_strain.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb2.pack(side=tk.RIGHT, fill=tk.Y)

        # 默认两者都显示；没有 IMU 通道时只留右表（见 _apply_channel_layout）
        self.imu_wrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True,
                           padx=(0, 6))
        self.strain_wrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._imu_visible = True


    def single_var_name(self):
        """单通道格式在计算页里的变量名：采集记录就是 az，其余是 raw。"""
        return "az" if self._strain_name() == "IMU az" else "raw"


    def calc_vars(self):
        """计算页可用的通道变量名（只列本文件真有的通道）。"""
        if self._avail_imu:
            return list(self._avail_imu)
        return [self.single_var_name()]


    def _update_view_hint(self, n_imu=None):
        """状态栏那句提示：缺通道 + 本块 IMU 点数越界。

        固件 IMU 缓冲上限是 650 点（prtouch_v3_wrapper 的 pres_log_count），
        超了说明 FIFO 没停在触发上 —— 数据本身越界，不是读多了。
        实测 2 号机 单次调平_失败_5_5.log 有 142 块超，最多 2601 点。
        """
        hint = getattr(self, "_chan_hint", "")
        if n_imu is not None and n_imu > IMU_LOG_CAP:
            over = f"本块 IMU {n_imu} 点，超过固件上限 {IMU_LOG_CAP}"
            hint = (hint + "　" + over) if hint else over
        try:
            self.view_hint.configure(text=hint)
        except tk.TclError:
            pass


    def _current_view_items(self):
        """当前文件可用的查看项 (key, label) 列表。

        按"文件里有多少通道就给多少"来生成：
          - 有 IMU 通道 → 「全览」 + 每个单轴；
          - 有单通道数据（应变片 / IMU az）→ 单通道项；
          - 两样都没有 → 只留全览（空图）。
        """
        imu = list(self._avail_imu)
        items = []
        if len(imu) > 1:
            items.append(("all", "全览"))
            items += [(c, IMU_TITLES[c]) for c in imu]
        elif imu:
            # 只有一路通道：全览就是这一路，不必再列一次单轴
            items.append(("all", IMU_TITLES[imu[0]]))
        if self._has_strain:
            items.append(("strain", self._strain_name()))
        if not items:
            items = [("all", "全览")]
        return items


    def _apply_channel_layout(self):
        """按本文件实际有的通道决定界面元素。

        有的固件只采 az、有的六轴齐全——有多少显示多少：
          - 没有 IMU 通道：隐藏左侧 IMU 表；
          - 有 IMU 但缺某些轴：表格只显示实际有的列。

        注意：不要用 `winfo_ismapped()` 判断是否已显示——窗口刚创建、
        还没映射到屏幕时它恒为 0。这里用显式标记记录当前状态。
        """
        imu = list(self._avail_imu)
        if imu:
            if not self._imu_visible:
                self.imu_wrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True,
                                   padx=(0, 6))
            self._imu_visible = True
            try:
                self.tree_imu.configure(
                    displaycolumns=("idx", "tick", "t_s") + tuple(imu))
            except tk.TclError:
                pass
        else:
            if self._imu_visible:
                self.imu_wrap.pack_forget()
            self._imu_visible = False

        # 提示文本：缺通道时说明一下，六轴齐全时不占地方
        missing = [c for c in IMU_CHANNELS if c not in imu]
        if not imu and self._has_strain:
            hint = f"本文件只有 {self._strain_name()} 数据，没有 IMU 六轴"
        elif imu and missing:
            have_txt, miss_txt = "、".join(imu), "、".join(missing)
            hint = (f"本文件只有 {have_txt} 有数据（{miss_txt} 未采集）"
                    if len(imu) > 1 else
                    f"本文件只采到 {have_txt}（{miss_txt} 未采集）")
        else:
            hint = ""
        self._chan_hint = hint
        self._update_view_hint()

        items = self._current_view_items()
        self._view_items = items
        self.view_combo.configure(values=[v for _, v in items])
        keys = [k for k, _ in items]
        if self.view_mode not in keys:
            self.view_mode = "all" if "all" in keys else keys[0]
        self.view_var.set(dict(items)[self.view_mode])
        # 「坐标范围」的 Y 目标下拉也跟着本文件的通道走
        self._lim_refresh_targets()
        self._rebuild_axes()


    def _fill_tables(self, strain, imu):
        """填底部两张明细表；勾选「倒序」时行序也跟着翻转。"""
        rev = self.reverse_var.get()

        for row in self.tree_imu.get_children():
            self.tree_imu.delete(row)
        order_imu = range(len(imu) - 1, -1, -1) if rev else range(len(imu))
        for i in order_imu:
            vals = [i + 1, f"{imu[i, 0]:.0f}", f"{imu[i, 1]:.6f}"]
            vals += [f"{imu[i, IMU_COL0 + k]:.0f}" for k in range(6)]
            self.tree_imu.insert("", "end", values=vals)

        for row in self.tree_strain.get_children():
            self.tree_strain.delete(row)
        order_st = (range(len(strain) - 1, -1, -1) if rev
                    else range(len(strain)))
        for i in order_st:
            self.tree_strain.insert("", "end", values=(
                i + 1, f"{strain[i, 0]:.0f}", f"{strain[i, 1]:.6f}",
                f"{strain[i, 2]:.0f}"))
