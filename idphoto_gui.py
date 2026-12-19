# -*- coding: utf-8 -*-
"""
离线证件照制作工具 —— Tkinter 图形界面

实时预览 / 拖拽裁剪 / 底色切换 / 尺寸预设与自定义 / 抠图模式 /
撤销 · 重做 · 重置 / JPG·PNG 导出（画质与体积控制）
全部处理在本地完成，不访问网络。
"""

import os
import queue
import sys
import threading
import numpy as np
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser
from PIL import Image, ImageTk

import idphoto_core as core

APP_TITLE = "离线证件照制作工具（完全本地运行）"

BG_CHOICES = [
    ("白色", core.BG_WHITE),
    ("蓝色", core.BG_BLUE),
    ("红色", core.BG_RED),
]

MIN_CROP = 60  # 裁剪框最小边（原图像素）


def rgb_to_hex(rgb):
    return "#%02X%02X%02X" % tuple(rgb)


class App(object):

    def __init__(self, root, initial_path=None):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("1200x780")
        root.minsize(1040, 680)

        # ---------------- 状态数据
        self.orig = None            # 原图 BGR ndarray
        self.orig_pil = None
        self.alpha = None           # 抠图 alpha（原图尺寸 uint8）
        self.alpha_key = None       # alpha 对应的参数签名
        self.img_serial = 0
        self.crop = (0, 0, 0, 0)    # 原图坐标裁剪框
        self.spec_id = 0            # 预设序号；-1 = 自定义
        self.custom = {"unit": "mm", "w": "25", "h": "35", "dpi": "300"}
        self.bg_color = core.BG_WHITE
        self.seg_mode = core.SEG_AUTO
        self.ck_color = None        # BGR
        self.ck_tol = 35
        self.quality = 92
        self.max_kb = ""

        self._seg_gen = 0
        self._seg_running = False
        self._seg_queue = queue.Queue()
        self._undo = []
        self._redo = []
        self.view = "preview"
        self._pick_armed = False
        self._drag = None
        self._pending_snap = None   # 连续操作（滑杆/滚轮）按下时暂存的快照
        self.last_composite = None
        self._photo = None
        self._img_ref = None

        self._build_ui()
        self._bind_keys()
        self._render()
        if initial_path:
            self.root.after(200, lambda: self._load_path(initial_path))

    # ================================================= UI 构建

    def _build_ui(self):
        top = ttk.Frame(self.root, padding=(8, 6))
        top.pack(side=tk.TOP, fill=tk.X)

        self.btn_import = ttk.Button(top, text="导入照片", command=self.on_import)
        self.btn_import.pack(side=tk.LEFT)

        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        self.view_var = tk.StringVar(value="preview")
        ttk.Radiobutton(top, text="预览成品", variable=self.view_var,
                        value="preview", command=self.on_view_change).pack(side=tk.LEFT)
        ttk.Radiobutton(top, text="调整裁剪", variable=self.view_var,
                        value="crop", command=self.on_view_change).pack(side=tk.LEFT, padx=4)
        ttk.Button(top, text="自动定位人像", command=self.on_autolocate).pack(side=tk.LEFT, padx=8)

        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        ttk.Button(top, text="撤销", command=self.on_undo).pack(side=tk.LEFT)
        ttk.Button(top, text="重做", command=self.on_redo).pack(side=tk.LEFT, padx=4)
        ttk.Button(top, text="重置", command=self.on_reset).pack(side=tk.LEFT)

        ttk.Button(top, text="导出 JPG", command=lambda: self.on_export("jpg")).pack(side=tk.RIGHT)
        ttk.Button(top, text="导出 PNG", command=lambda: self.on_export("png")).pack(side=tk.RIGHT, padx=6)

        # 主区：左画布 + 右面板
        main = ttk.Frame(self.root)
        main.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(main, bg="#3A3A3A", highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=4)

        panel = ttk.Frame(main, padding=(2, 0))
        panel.grid(row=0, column=1, sticky="ns", padx=(0, 8))

        # ---- 输出尺寸
        lf = ttk.LabelFrame(panel, text="输出尺寸", padding=6)
        lf.pack(fill=tk.X, pady=(10, 6))
        self.spec_names = [p[0] for p in core.PRESETS] + ["自定义"]
        self.spec_combo = ttk.Combobox(lf, values=self.spec_names, state="readonly",
                                       width=24)
        self.spec_combo.current(0)
        self.spec_combo.pack(fill=tk.X)
        self.spec_combo.bind("<<ComboboxSelected>>", self.on_spec_change)
        self.spec_info = ttk.Label(lf, text="", foreground="#555")
        self.spec_info.pack(anchor="w", pady=(3, 0))

        cf = ttk.Frame(lf)
        cf.pack(fill=tk.X, pady=(4, 0))
        self.custom_unit = tk.StringVar(value="mm")
        ttk.Radiobutton(cf, text="毫米", variable=self.custom_unit,
                        value="mm", command=self.on_custom_edit).pack(side=tk.LEFT)
        ttk.Radiobutton(cf, text="像素", variable=self.custom_unit,
                        value="px", command=self.on_custom_edit).pack(side=tk.LEFT, padx=4)
        self.lbl_custom_px = ttk.Label(cf, text="", foreground="#777")
        self.lbl_custom_px.pack(side=tk.RIGHT)

        grid = ttk.Frame(lf)
        grid.pack(fill=tk.X, pady=(2, 0))
        for c, t in enumerate(("宽", "高", "DPI")):
            ttk.Label(grid, text=t).grid(row=0, column=c * 2, padx=(8 if c else 0, 2))
            e = ttk.Entry(grid, width=7)
            e.insert(0, self.custom.get(("w", "h", "dpi")[c]))
            e.bind("<Return>", self.on_custom_edit)
            e.bind("<FocusOut>", self.on_custom_edit)
            e.bind("<FocusIn>", self._entry_focus_push)
            e.grid(row=0, column=c * 2 + 1)
        self.entries_custom = grid.winfo_children()
        self.lbl_custom_px.config(text="→ 295×413 px")

        # ---- 底色
        lf = ttk.LabelFrame(panel, text="底色", padding=6)
        lf.pack(fill=tk.X, pady=(0, 6))
        row = ttk.Frame(lf)
        row.pack(fill=tk.X)
        for name, rgb in BG_CHOICES:
            ttk.Button(row, text=name, width=6,
                       command=lambda c=rgb: self.on_bg_color(c)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="自定义…", command=self.on_bg_custom).pack(side=tk.LEFT)
        self.lbl_bg = tk.Canvas(lf, width=30, height=14, highlightthickness=1,
                                highlightbackground="#999")
        self.lbl_bg.pack(side=tk.RIGHT)

        # ---- 抠图
        lf = ttk.LabelFrame(panel, text="抠图方式", padding=6)
        lf.pack(fill=tk.X, pady=(0, 6))
        self.seg_var = tk.StringVar(value=self.seg_mode)
        for text, val in (("自动抠图（GrabCut）", core.SEG_AUTO),
                          ("颜色键抠图（取色+容差）", core.SEG_COLORKEY),
                          ("不抠图（保留原背景）", core.SEG_NONE)):
            ttk.Radiobutton(lf, text=text, variable=self.seg_var,
                            value=val, command=self.on_seg_change).pack(anchor="w")
        ck = ttk.Frame(lf)
        ck.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(ck, text="从照片取色", command=self.on_pick_color).pack(side=tk.LEFT)
        self.btn_pick = ck.winfo_children()[-1]
        self.lbl_ck = tk.Canvas(ck, width=30, height=14, highlightthickness=1,
                                highlightbackground="#999")
        self.lbl_ck.pack(side=tk.RIGHT)
        row = ttk.Frame(lf)
        row.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(row, text="容差").pack(side=tk.LEFT)
        self.tol_scale = ttk.Scale(row, from_=0, to=100, value=self.ck_tol,
                                   command=self.on_tol_change)
        self.tol_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.tol_scale.bind("<ButtonPress-1>", self._scale_press)
        self.tol_scale.bind("<ButtonRelease-1>", self._scale_release)
        self.lbl_tol = ttk.Label(row, text="35", width=4)
        self.lbl_tol.pack(side=tk.RIGHT)

        # ---- 导出设置
        lf = ttk.LabelFrame(panel, text="导出设置（JPG）", padding=6)
        lf.pack(fill=tk.X, pady=(0, 6))
        row = ttk.Frame(lf)
        row.pack(fill=tk.X)
        ttk.Label(row, text="画质").pack(side=tk.LEFT)
        self.q_scale = ttk.Scale(row, from_=30, to=98, value=self.quality,
                                 command=self.on_quality_change)
        self.q_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.q_scale.bind("<ButtonPress-1>", self._scale_press)
        self.q_scale.bind("<ButtonRelease-1>", self._scale_release)
        self.lbl_q = ttk.Label(row, text="92", width=4)
        self.lbl_q.pack(side=tk.RIGHT)
        row = ttk.Frame(lf)
        row.pack(fill=tk.X, pady=(3, 0))
        ttk.Label(row, text="限制体积(KB，可空)").pack(side=tk.LEFT)
        e = ttk.Entry(row, width=8)
        e.insert(0, "")
        e.bind("<Return>", self.on_kb_edit)
        e.bind("<FocusOut>", self.on_kb_edit)
        e.pack(side=tk.LEFT, padx=6)
        self.entry_kb = e

        tip = ("提示：切换「调整裁剪」可直接拖动裁剪框；\n"
               "颜色键模式下点击「从照片取色」后在照片上\n"
               "点选背景处；所有处理均在本地完成。")
        ttk.Label(panel, text=tip, foreground="#777", justify="left").pack(anchor="w", pady=4)

        # ---- 状态栏
        self.status = ttk.Label(self.root, text="请先导入一张人像照片（JPG/PNG/BMP/WEBP/TIFF）",
                                relief=tk.SUNKEN, anchor="w", padding=(8, 4))
        self.status.pack(side=tk.BOTTOM, fill=tk.X)

        self._sync_widgets()
        self._load_widgets_from_state()
        self.canvas.bind("<Configure>", lambda e: self._render())
        for seq, fn in (("<ButtonPress-1>", self.on_press),
                        ("<B1-Motion>", self.on_drag),
                        ("<ButtonRelease-1>", self.on_release),
                        ("<MouseWheel>", self.on_wheel)):
            self.canvas.bind(seq, fn)

    def _bind_keys(self):
        self.root.bind("<Control-z>", lambda e: self.on_undo())
        self.root.bind("<Control-y>", lambda e: self.on_redo())
        self.root.bind("<Control-o>", lambda e: self.on_import())

    # ================================================= 参数与快照

    def _snapshot(self):
        return dict(crop=self.crop, spec_id=self.spec_id,
                    custom=dict(self.custom), bg=self.bg_color,
                    seg_mode=self.seg_mode, ck_color=self.ck_color,
                    ck_tol=self.ck_tol)

    def _push(self):
        self._undo.append(self._snapshot())
        if len(self._undo) > 60:
            self._undo.pop(0)
        self._redo = []

    def _apply_state(self, s):
        self.crop = s["crop"]
        self.spec_id = s["spec_id"]
        self.custom = dict(s["custom"])
        self.bg_color = s["bg"]
        self.seg_mode = s["seg_mode"]
        self.ck_color = s["ck_color"]
        self.ck_tol = s["ck_tol"]
        self._load_widgets_from_state()
        self._recompute()

    def _scale_press(self, _e):
        self._pending_snap = self._snapshot()

    def _scale_release(self, _e):
        if self._pending_snap is not None:
            before = self._pending_snap
            self._pending_snap = None
            if before != self._snapshot():
                self._undo.append(before)
                self._redo = []

    def _entry_focus_push(self, _e):
        self._push()

    def _px(self):
        """当前输出像素 (px_w, px_h, dpi)；无效返回 None。"""
        try:
            if self.spec_id >= 0:
                _, _, _, pw, ph, dpi = core.PRESETS[self.spec_id]
                return int(pw), int(ph), int(dpi)
            c = self.custom
            unit = c.get("unit", "mm")
            w = float(c.get("w") or 0)
            h = float(c.get("h") or 0)
            dpi = float(c.get("dpi") or 300)
            if unit == "mm":
                if not (5 <= w <= 200 and 5 <= h <= 200):
                    return None
                px_w = int(round(w / 25.4 * dpi))
                px_h = int(round(h / 25.4 * dpi))
            else:
                px_w, px_h = int(w), int(h)
            if not (50 <= px_w <= 6000 and 50 <= px_h <= 6000):
                return None
            if not (72 <= dpi <= 1200):
                return None
            return px_w, px_h, int(round(dpi))
        except (ValueError, TypeError, IndexError):
            return None

    def _aspect(self):
        p = self._px()
        if p is None and self.crop[2] > 0 and self.crop[3] > 0:
            return self.crop[2] / float(self.crop[3])
        return p[0] / float(p[1]) if p else 295.0 / 413.0

    # ================================================= 事件：导入 / 视图 / 撤销

    def on_import(self):
        path = filedialog.askopenfilename(
            title="选择要制作证件照的照片",
            filetypes=[("图片文件", "*.jpg *.jpeg *.png *.bmp *.webp *.tif *.tiff"),
                       ("所有文件", "*.*")])
        if not path:
            return
        self._load_path(path)

    def _load_path(self, path):
        try:
            orig, notes = core.load_image(path)
        except core.LoadError as e:
            messagebox.showerror("无法导入照片", str(e), parent=self.root)
            return
        self.orig = orig
        self.orig_pil = Image.fromarray(orig[:, :, ::-1])
        self.img_serial += 1
        self.alpha = None
        self.alpha_key = None
        self._undo = []
        self._redo = []
        self._autolocate_crop()
        self._push()            # 以「刚导入时的自动构图」作为撤销栈底（重置的目标状态）
        self._recompute()
        msg = "已导入 %s（%d×%d 像素）" % (os.path.basename(path), orig.shape[1], orig.shape[0])
        if notes:
            msg += "；" + "；".join(notes)
        self.set_status(msg)

    def on_view_change(self):
        self.view = self.view_var.get()
        self._render()

    def on_undo(self):
        if not self._undo:
            self.set_status("没有可撤销的操作")
            return
        self._redo.append(self._snapshot())
        self._apply_state(self._undo.pop())

    def on_redo(self):
        if not self._redo:
            self.set_status("没有可重做的操作")
            return
        self._undo.append(self._snapshot())
        self._apply_state(self._redo.pop())

    def on_reset(self):
        """重置为导入照片时的默认状态（可撤销）。"""
        if self.orig is None:
            return
        if self._undo:
            self._push()
            snap = dict(self._undo[0])
        else:
            snap = self._snapshot()
        self._apply_state(snap)
        self.set_status("已重置（撤销可用 Ctrl+Z 回到当前状态）")

    # ================================================= 事件：规格 / 底色 / 抠图

    def on_spec_change(self, _e=None):
        idx = self.spec_combo.current()
        self._push()
        if 0 <= idx < len(core.PRESETS):
            self.spec_id = idx
            p = core.PRESETS[idx]
            # 自定义输入框同步显示该预设的毫米尺寸与 DPI（用户改任一值即转为自定义）
            self.custom.update({"w": str(p[1]), "h": str(p[2]),
                                "dpi": str(p[5]), "unit": "mm"})
        else:
            self.spec_id = -1
        self._load_widgets_from_state()
        self._fit_crop_to_aspect()
        self._recompute()

    def on_custom_edit(self, _e=None):
        kids = [w for w in self.entries_custom if isinstance(w, ttk.Entry)]
        self.custom.update({"w": kids[0].get(), "h": kids[1].get(), "dpi": kids[2].get(),
                            "unit": self.custom_unit.get()})
        if self.spec_id != -1:
            self._push()
            self.spec_id = -1
            self.spec_combo.current(len(self.spec_names) - 1)
        self._load_widgets_from_state()
        self._fit_crop_to_aspect()
        self._recompute()

    def _fit_crop_to_aspect(self):
        """输出规格变化后，把裁剪框等比调整到新宽高比。"""
        if self.orig is None or self.crop[2] < 2 or self.crop[3] < 2:
            return
        aspect = self._aspect()
        H, W = self.orig.shape[:2]
        cx = self.crop[0] + self.crop[2] / 2.0
        cy = self.crop[1] + self.crop[3] / 2.0
        w, h = self.crop[2], self.crop[3]
        if abs(w / float(h) - aspect) > 1e-3:
            if w / float(h) > aspect:      # 太宽 → 缩宽
                w = h * aspect
            else:                          # 太高 → 缩高
                h = w / aspect
        self.crop = core.clamp_rect(cx - w / 2.0, cy - h / 2.0, w, h, W, H)

    def on_bg_color(self, rgb):
        self._push()
        self.bg_color = tuple(int(c) for c in rgb)
        self._sync_widgets()
        self._render()

    def on_bg_custom(self):
        c = colorchooser.askcolor(color=rgb_to_hex(self.bg_color), title="自定义底色",
                                  parent=self.root)
        if not c or c[0] is None:
            return
        self._push()
        self.bg_color = tuple(int(round(v)) for v in c[0])
        self._sync_widgets()
        self._render()

    def on_seg_change(self):
        self._push()
        self.seg_mode = self.seg_var.get()
        if self.seg_mode == core.SEG_COLORKEY and self.ck_color is None:
            self.ck_color = core.sample_corner_color(self.orig)
            self.set_status("颜色键模式：已按四角自动取色，可用「从照片取色」重新取色")
        self._load_widgets_from_state()
        self._recompute()

    def on_pick_color(self):
        if self.orig is None:
            self.set_status("请先导入照片")
            return
        self._pick_armed = True
        self.set_status("取色模式：请在照片上点击背景位置（再点一次可重新取）")

    def on_tol_change(self, v):
        self.ck_tol = int(float(v))
        self.lbl_tol.config(text=str(self.ck_tol))
        self._debounce_recompute()

    def on_quality_change(self, v):
        self.quality = int(float(v))
        self.lbl_q.config(text=str(self.quality))

    def on_kb_edit(self, _e=None):
        self.max_kb = self.entry_kb.get().strip()

    # ================================================= 抠图调度

    def _mask_key(self):
        if self.seg_mode == core.SEG_NONE:
            return None
        return (self.img_serial, self.seg_mode,
                None if self.ck_color is None else tuple(self.ck_color), self.ck_tol)

    def _recompute(self):
        """参数变化入口：需要时重算抠图（后台线程），然后渲染。"""
        if self.orig is None:
            self._render()
            return
        key = self._mask_key()
        if key is not None and key != self.alpha_key:
            self._start_segmentation()
            return
        self._render()

    def _debounce_recompute(self):
        if getattr(self, "_debounce_id", None):
            self.root.after_cancel(self._debounce_id)
        self._debounce_id = self.root.after(220, self._recompute)

    def _start_segmentation(self):
        if self._seg_running:
            self._seg_gen += 1          # 标记待重跑，当前线程结束后自动重算
            return
        self._seg_running = True
        gen = self._seg_gen
        key = self._mask_key()
        bgr = self.orig.copy()
        mode = self.seg_mode
        ck = tuple(self.ck_color) if self.ck_color else None
        tol = self.ck_tol
        self.set_status("正在抠图，请稍候…")

        def worker():
            try:
                if mode == core.SEG_AUTO:
                    a, info = core.segment_auto(bgr)
                else:
                    a, info = core.segment_colorkey(bgr, ck, tol)
            except Exception as e:
                a, info = None, {"error": str(e)}
            # 后台线程只写队列，不触碰任何 Tk 对象
            self._seg_queue.put((gen, key, a, info))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(60, self._poll_seg)

    def _poll_seg(self):
        """主线程轮询抠图结果。"""
        try:
            gen, key, a, info = self._seg_queue.get_nowait()
        except queue.Empty:
            if self._seg_running:
                self.root.after(60, self._poll_seg)
            return
        self._seg_done(gen, key, a, info)

    def _seg_done(self, gen, key, alpha, info):
        self._seg_running = False
        if gen != self._seg_gen:       # 期间参数又变了 → 立即按最新参数重算
            self._start_segmentation()
            return
        self.alpha = alpha
        self.alpha_key = key
        if info.get("error"):
            self.set_status("抠图失败：%s；可改用「颜色键抠图」或「不抠图」模式" % info["error"])
        elif self.seg_mode == core.SEG_AUTO:
            if info.get("low_confidence"):
                self.set_status("自动抠图效果可能不理想，建议改用「颜色键抠图」或换一张纯色背景照片")
            elif info.get("face_found"):
                self.set_status("已定位人脸并完成自动抠图")
            else:
                self.set_status("未检测到清晰人脸，已按默认构图抠图；建议切换「调整裁剪」手动调整")
        else:
            r = info.get("subject_ratio", 0)
            if r < 0.05 or r > 0.95:
                self.set_status("取色结果异常（主体占比 %.0f%%），请重新取色或调整容差" % (r * 100))
            else:
                self.set_status("颜色键抠图完成（主体占比 %.0f%%）" % (r * 100))
        self._render()

    # ================================================= 画布交互

    def on_autolocate(self):
        if self.orig is None:
            self.set_status("请先导入照片")
            return
        self._push()
        self._autolocate_crop(push=False)
        self._render()
        self.set_status("已按人脸重新定位裁剪框")

    def _autolocate_crop(self, push=True):
        if self.orig is None:
            return
        H, W = self.orig.shape[:2]
        s = min(1.0, core.MAX_SEG_SIDE / float(max(W, H)))
        small = cv2_resize(self.orig, s)
        face = core.detect_face(small)
        if face is not None:
            face = tuple(int(v / s) for v in face)
        self.crop = core.suggest_crop(self.orig.shape, face, self._aspect())

    def on_press(self, e):
        if self.orig is None:
            return
        if self._pick_armed:
            pt = self._to_orig(e.x, e.y)
            if pt is not None:
                x, y = pt
                H, W = self.orig.shape[:2]
                x = min(max(0, x), W - 1)
                y = min(max(0, y), H - 1)
                b, g, r = self.orig[y, x]
                self._push()
                self.ck_color = (int(b), int(g), int(r))
                self.seg_mode = core.SEG_COLORKEY
                self.seg_var.set(self.seg_mode)
                self._pick_armed = False
                self._load_widgets_from_state()
                self._recompute()
                self.set_status("已取色 RGB(%d,%d,%d)，正在重新抠图…" % (r, g, b))
            return
        if self.view != "crop":
            return
        p = self._to_orig(e.x, e.y)
        if p is None:
            return
        h = self._hit_handle(e.x, e.y)
        self._pending_snap = self._snapshot()
        if h:
            self._drag = {"kind": "resize", "handle": h}
        elif self._in_rect(p):
            self._drag = {"kind": "move", "last": p}
        else:
            self._drag = {"kind": "draw", "anchor": p}

    def on_drag(self, e):
        if not self._drag or self.orig is None:
            return
        H, W = self.orig.shape[:2]
        p = self._to_orig(e.x, e.y)
        if p is None:
            return
        d = self._drag
        if d["kind"] == "move":
            dx = p[0] - d["last"][0]
            dy = p[1] - d["last"][1]
            x, y, w, h = self.crop
            x = min(max(0, x + dx), W - w)
            y = min(max(0, y + dy), H - h)
            self.crop = (int(x), int(y), w, h)
            d["last"] = p
        elif d["kind"] == "draw":
            a = d["anchor"]
            self.crop = self._rect_from_anchor(a, p, self._aspect())
        elif d["kind"] == "resize":
            self.crop = self._resize_by_handle(d["handle"], p)
        self._render()

    def on_release(self, _e):
        if self._drag is not None:
            self._drag = None
            if self._pending_snap is not None:
                before = self._pending_snap
                self._pending_snap = None
                if before != self._snapshot():
                    self._undo.append(before)
                    self._redo = []
            self._render()

    def on_wheel(self, e):
        """滚轮缩放裁剪框（围绕中心，等比）。"""
        if self.view != "crop" or self.orig is None:
            return
        if self._pending_snap is None:
            self._pending_snap = self._snapshot()
            self.root.after(700, self._wheel_history_commit)
        H, W = self.orig.shape[:2]
        f = 1.06 if e.delta > 0 else 1 / 1.06
        cx = self.crop[0] + self.crop[2] / 2.0
        cy = self.crop[1] + self.crop[3] / 2.0
        w = max(MIN_CROP, self.crop[2] * f)
        h = w / self._aspect()
        self.crop = core.clamp_rect(cx - w / 2.0, cy - h / 2.0, w, h, W, H)
        self._render()

    def _wheel_history_commit(self):
        if self._pending_snap is not None:
            before = self._pending_snap
            self._pending_snap = None
            if before != self._snapshot():
                self._undo.append(before)
                self._redo = []

    # ---- 几何辅助

    def _rect_from_anchor(self, a, p, aspect):
        H, W = self.orig.shape[:2]
        w = abs(p[0] - a[0])
        h = w / aspect
        if p[1] < a[1]:
            h_max = a[1]
        else:
            h_max = H - a[1]
        if h > h_max:
            h = h_max
            w = h * aspect
        w = min(w, W - a[0] if p[0] >= a[0] else a[0])
        if w <= MIN_CROP or h <= MIN_CROP:
            return self.crop
        x = a[0] if p[0] >= a[0] else a[0] - w
        y = a[1] if p[1] >= a[1] else a[1] - h
        return core.clamp_rect(x, y, w, h, W, H)

    def _resize_by_handle(self, handle, p):
        x, y, w, h = self.crop
        aspect = self._aspect()
        H, W = self.orig.shape[:2]
        if "n" in handle or "s" in handle:
            if "e" in handle or "w" in handle:  # 角
                ax = x if "e" in handle else x + w
                ay = y if "s" in handle else y + h
            else:                                # 上/下边
                ax, ay = x + w / 2.0, (y if "s" in handle else y + h)
        else:                                    # 左/右边
            ax, ay = (x if "e" in handle else x + w), y + h / 2.0
        w_new = abs(p[0] - ax)
        w_new = min(w_new, (W - ax) if p[0] >= ax else ax)
        h_new = w_new / aspect
        h_new = min(h_new, (H - ay) if p[1] >= ay else ay)
        if h_new * aspect < w_new:
            pass
        w_new = min(w_new, h_new * aspect)
        w_new = max(MIN_CROP, w_new)
        h_new = w_new / aspect
        nx = ax if p[0] >= ax else ax - w_new
        ny = ay if p[1] >= ay else ay - h_new
        return core.clamp_rect(nx, ny, w_new, h_new, W, H)

    def _hit_handle(self, cx, cy, tol=10):
        pts = self._handle_points()
        for name, (hx, hy) in pts.items():
            if abs(hx - cx) <= tol and abs(hy - cy) <= tol:
                return name
        return None

    def _in_rect(self, p):
        x, y, w, h = self.crop
        return x <= p[0] <= x + w and y <= p[1] <= y + h

    # ================================================= 渲染

    def _fit(self, iw, ih):
        cw = max(50, self.canvas.winfo_width())
        ch = max(50, self.canvas.winfo_height())
        s = min(cw / float(iw), ch / float(ih))
        return s, (cw - iw * s) / 2.0, (ch - ih * s) / 2.0

    def _to_orig(self, cx, cy):
        if self.orig is None:
            return None
        H, W = self.orig.shape[:2]
        s, ox, oy = self._fit(W, H)
        return (int((cx - ox) / s), int((cy - oy) / s))

    def _handle_points(self):
        x, y, w, h = self.crop
        s, ox, oy = self._fit(self.orig.shape[1], self.orig.shape[0])
        m = lambda px, py: (ox + px * s, oy + py * s)
        return {
            "nw": m(x, y), "n": m(x + w / 2, y), "ne": m(x + w, y),
            "e": m(x + w, y + h / 2), "se": m(x + w, y + h),
            "s": m(x + w / 2, y + h), "sw": m(x, y + h), "w": m(x, y + h / 2),
        }

    def _build_composite(self):
        """按当前参数生成成品（BGR ndarray）。抠图未就绪时置 None。"""
        px = self._px()
        if self.orig is None or px is None:
            self.last_composite = None
            return
        pw, ph, _ = px
        if self.seg_mode == core.SEG_NONE:
            alpha = None
        else:
            alpha = self.alpha
            if alpha is None:
                self.last_composite = None
                return
        self.last_composite = core.compose(self.orig, alpha, self.crop, pw, ph, self.bg_color)

    def _render(self):
        c = self.canvas
        c.delete("all")
        if self.orig is None:
            c.create_text(c.winfo_width() / 2 or 300, c.winfo_height() / 2 or 200,
                          text="请先点击「导入照片」\n（支持 JPG / PNG / BMP / WEBP / TIFF）",
                          fill="#BBBBBB", font=("Microsoft YaHei", 14), justify="center")
            self._update_info()
            return
        px = self._px()
        self._build_composite()
        if self.view == "crop":
            self._render_crop_view()
        else:
            self._render_preview_view()
        self._update_info()

    def _render_crop_view(self):
        c = self.canvas
        H, W = self.orig.shape[:2]
        s, ox, oy = self._fit(W, H)
        img = self.orig_pil
        tw, th = int(W * s), int(H * s)
        self._img_ref = ImageTk.PhotoImage(img.resize((max(1, tw), max(1, th)), Image.BILINEAR))
        c.create_image(ox, oy, image=self._img_ref, anchor=tk.NW)
        x, y, w, h = [v * s for v in self.crop]
        rx, ry = ox + x, oy + y
        rw, rh = w, h
        # 半透明遮罩（灰色点阵）
        for pts in ((0, 0, tw, ry), (0, ry, rx, rh), (rx + rw, ry, tw - rx - rw, rh),
                    (0, ry + rh, tw, th - ry - rh)):
            if pts[2] > 1 and pts[3] > 1:
                c.create_rectangle(pts[0], pts[1], pts[0] + pts[2], pts[1] + pts[3],
                                   fill="black", stipple="gray50", outline="")
        c.create_rectangle(rx, ry, rx + rw, ry + rh, outline="#FF4444", width=2,
                           dash=(6, 4))
        for name, (hx, hy) in self._handle_points().items():
            c.create_rectangle(hx - 4, hy - 4, hx + 4, hy + 4,
                               fill="white", outline="#333333")
        c.create_text(rx + 8, ry + rh - 12, text="拖动调整裁剪框 · 滚轮缩放",
                      anchor=tk.SW, fill="#FFD600", font=("Microsoft YaHei", 10))

    def _render_preview_view(self):
        c = self.canvas
        px = self._px()
        if self.last_composite is None or px is None:
            # 抠图尚未完成：先展示当前裁剪的原样
            if self.orig is not None:
                self._render_crop_like_orig()
            return
        img = Image.fromarray(self.last_composite[:, :, ::-1])
        s, ox, oy = self._fit(img.size[0], img.size[1])
        tw, th = max(1, int(img.size[0] * s)), max(1, int(img.size[1] * s))
        self._img_ref = ImageTk.PhotoImage(img.resize((tw, th), Image.BILINEAR))
        c.create_image(ox, oy, image=self._img_ref, anchor=tk.NW)
        c.create_rectangle(ox - 1, oy - 1, ox + tw + 1, oy + th + 1,
                           outline="#666666")
        c.create_text(ox + 8, oy + th - 12,
                      text="%d×%d px" % (px[0], px[1]), anchor=tk.SW,
                      fill="#FFD600", font=("Microsoft YaHei", 10))
        if self._seg_running:
            c.create_text(c.winfo_width() / 2, 24, text="抠图处理中…",
                          fill="#FFFFFF", font=("Microsoft YaHei", 12))

    def _render_crop_like_orig(self):
        c = self.canvas
        H, W = self.orig.shape[:2]
        s, ox, oy = self._fit(W, H)
        self._img_ref = ImageTk.PhotoImage(self.orig_pil.resize(
            (max(1, int(W * s)), max(1, int(H * s))), Image.BILINEAR))
        c.create_image(ox, oy, image=self._img_ref, anchor=tk.NW)

    def _update_info(self):
        px = self._px()
        if px is None:
            self.spec_info.config(text="自定义尺寸无效（像素 50-6000，DPI 72-1200）",
                                  foreground="#C0392B")
        elif self.spec_id == -1:
            self.spec_info.config(text="自定义 → %d×%d px @%ddpi" % (px[0], px[1], px[2]),
                                  foreground="#555")
        else:
            p = core.PRESETS[self.spec_id]
            self.spec_info.config(
                text="%s → %d×%d px @%ddpi" % (p[0], px[0], px[1], px[2]), foreground="#555")
        self.lbl_custom_px.config(text="→ %d×%d px" % px[:2] if px else "→ 无效")

    # ================================================= 状态同步

    def _sync_widgets(self):
        self.lbl_bg.config(bg=rgb_to_hex(self.bg_color))
        if self.ck_color:
            b, g, r = self.ck_color
            self.lbl_ck.config(bg=rgb_to_hex((r, g, b)))

    def _load_widgets_from_state(self):
        self.spec_combo.current(self.spec_id if self.spec_id >= 0
                                else len(self.spec_names) - 1)
        kids = [w for w in self.entries_custom if isinstance(w, ttk.Entry)]
        vals = (self.custom.get("w", ""), self.custom.get("h", ""), self.custom.get("dpi", "300"))
        for e, v in zip(kids, vals):
            cur = e.get()
            if cur != v:
                e.delete(0, tk.END)
                e.insert(0, v)
        self.custom_unit.set(self.custom.get("unit", "mm"))
        self.seg_var.set(self.seg_mode)
        self.tol_scale.set(self.ck_tol)
        self.lbl_tol.config(text=str(self.ck_tol))
        self.q_scale.set(self.quality)
        self.lbl_q.config(text=str(self.quality))
        self._sync_widgets()

    def set_status(self, msg):
        self.status.config(text=msg)

    # ================================================= 导出

    def on_export(self, fmt):
        if self.orig is None:
            messagebox.showinfo("导出", "请先导入照片", parent=self.root)
            return
        if self._seg_running:
            self.set_status("抠图处理中，请稍候再导出…")
            return
        px = self._px()
        if px is None:
            messagebox.showerror("导出失败", "自定义尺寸无效，请检查宽、高与 DPI", parent=self.root)
            return
        px_w, px_h, dpi = px
        if self.last_composite is None:
            self._recompute()
            if self.last_composite is None:
                messagebox.showerror("导出失败", "成品尚未生成，请稍候重试", parent=self.root)
                return
        bg_name = "自定义"
        for name, rgb in BG_CHOICES:
            if tuple(rgb) == tuple(self.bg_color):
                bg_name = name + "底"
                break
        if bg_name == "自定义":
            bg_name = "自定义底"
        label = ("自定义" if self.spec_id == -1
                 else core.PRESETS[self.spec_id][0].split(" ")[0])
        ext = "jpg" if fmt == "jpg" else "png"
        default_name = "证件照_%s_%s.%s" % (label, bg_name, ext)
        path = filedialog.asksaveasfilename(
            title="导出证件照 (%s)" % ext.upper(), defaultextension="." + ext,
            initialfile=default_name,
            filetypes=[("JPEG 图片", "*.jpg *.jpeg")] if fmt == "jpg"
                      else [("PNG 图片", "*.png")])
        if not path:
            return
        max_kb = None
        if fmt == "jpg":
            try:
                max_kb = int(self.max_kb) if self.max_kb else None
            except ValueError:
                messagebox.showwarning("导出", "限制体积不是有效数字，将不限制大小", parent=self.root)
        try:
            info = core.save_image(self.last_composite, path, dpi,
                                   quality=self.quality, max_kb=max_kb)
        except Exception as e:
            messagebox.showerror("导出失败", "保存文件失败：%s" % e, parent=self.root)
            return
        kb = info["bytes"] / 1024.0
        msg = "已导出 %s（%.0f KB" % (os.path.basename(path), kb)
        if info.get("quality") is not None:
            msg += "，画质 %d" % info["quality"]
        if info.get("scaled"):
            msg += "，已自动缩放以满足体积要求"
        msg += "）"
        if info.get("warning"):
            msg += "  ⚠ " + info["warning"]
        self.set_status(msg)


def cv2_resize(bgr, s):
    import cv2
    if s >= 1.0:
        return bgr
    H, W = bgr.shape[:2]
    return cv2.resize(bgr, (int(W * s), int(H * s)), interpolation=cv2.INTER_AREA)


def _resource_path(*parts):
    """定位随程序分发的资源文件（打包后位于 PyInstaller 解包目录 _MEIPASS）。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def launch(initial_path=None):
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    try:
        root.iconbitmap(_resource_path("assets", "app.ico"))
    except Exception:
        pass
    App(root, initial_path=initial_path)
    root.mainloop()
