"""主界面：图鉴浏览、状态标记、识别控制与设置。"""

import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import capture, config, updater, logutil
from . import ui_cards as ui_cards_module
from . import ui_collect as ui_collect_module
from .catalog import (Catalog, PART_NORMAL_CAT, PART_PRIME_CAT, display_cat,
                      is_prime_part)
from .engine import RecognitionEngine
from .hotkey import HotkeyManager
from .overlay import Overlay
from .state import (RELIC_STATES, STATUS_COLOR, STATUS_LABEL, STATUS_MASTERED, STATUS_OWNED,
                    STATUS_UNKNOWN, State)
from .ui_cards import CardGrid
from .ui_collect import CollectPanel, ReviewWindow, ask_conflict_choices, ask_uncertain_choices
from .ui_pick import ScreenSnip

BG = "#f4f0e8"
PANEL = "#fffdf8"
PANEL_2 = "#efe7d8"
FG = "#2b2b33"
SUB = "#8a8272"
ACCENT = "#b08a3c"
GOLD = "#b08a3c"
BORDER = "#e3d9c6"
SELECT_BG = "#e8dcc2"
ACCENT_ACTIVE = "#c39a4d"

LIGHT_PALETTE = {
    "BG": "#f4f0e8", "PANEL": "#fffdf8", "PANEL_2": "#efe7d8", "BORDER": "#e3d9c6",
    "FG": "#2b2b33", "SUB": "#8a8272", "ACCENT": "#b08a3c", "SELECT": "#e8dcc2",
    "CARD": "#fffdf8", "CARD_ACTIVE": "#efe7d8", "MASTERED": "#146b3a",
    "OWNED": "#b08a3c", "UNKNOWN": "#9a9186", "OK": "#3e8f5f", "DECOR": "#d8cbb0",
    "PART_BG": "#f3e8ff", "PART_FG": "#5b21b6", "RELIC": "#c9a6ff", "LINK": "#8ec5ff",
}
DARK_PALETTE = {
    "BG": "#14161d", "PANEL": "#1c2029", "PANEL_2": "#262b36", "BORDER": "#3a4150",
    "FG": "#e9e4d8", "SUB": "#9aa0ad", "ACCENT": "#d0a850", "SELECT": "#3a3358",
    "CARD": "#1c2029", "CARD_ACTIVE": "#262b36", "MASTERED": "#5fd695",
    "OWNED": "#d9b35c", "UNKNOWN": "#8b90a0", "OK": "#57c98a", "DECOR": "#5a556e",
    "PART_BG": "#2c2048", "PART_FG": "#c9a7ff", "RELIC": "#c9a6ff", "LINK": "#8ec5ff",
}


def _theme_color_map(to_dark):
    """把浅色主题里的颜色值映射成暗色（或反向），用于运行时切换已有窗口颜色。"""
    src, dst = (LIGHT_PALETTE, DARK_PALETTE) if to_dark else (DARK_PALETTE, LIGHT_PALETTE)
    mapping = {}
    for key, value in src.items():
        target = dst.get(key)
        if target:
            mapping[value.lower()] = target
    # 少量额外固定色
    if to_dark:
        mapping.update({"#c39a4d": "#e0be6a", "#f3e8ff": "#2c2048", "#5b21b6": "#c9a7ff",
                        "#146b3a": "#5fd695", "#3e8f5f": "#57c98a"})
    else:
        mapping.update({"#e0be6a": "#c39a4d", "#2c2048": "#f3e8ff", "#c9a7ff": "#5b21b6"})
    return mapping

FONT = ("Microsoft YaHei UI", 10)
FONT_BOLD = ("Microsoft YaHei UI", 10, "bold")
FONT_TITLE = ("Georgia", 18, "bold")
FONT_SMALL = ("Microsoft YaHei UI", 9)

# 各分类对应的筛选选项；没有意义的筛选直接隐藏
EQUIP_FILTER_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护",
                     "守护武器", "曲翼枪械", "曲翼近战"}


def farm_advice(item):
    cat = item.get("cat") or ""
    drops = item.get("drops") or []
    lines = []
    lab = item.get("research")
    region = item.get("region")
    if region:
        lines.append(f"所属区域：{region}（随国服版本更新加入）")
    if lab:
        lines.append(f"氏族道场研究：加入氏族后，在「{lab}」用研究点数解锁设计图，再前往铸造厂制作。")
    if cat == "资源":
        if not lab:
            lines.append("获取方式：先在商店或集团换取设计图，再在铸造厂用其他资源制作。")
        if drops:
            lines.append("下方掉落仅为可替代的材料来源，以游戏内资料库为准。")
    elif item.get("how"):
        lines.extend(item["how"])
    if drops:
        top = sorted(drops, key=lambda d: -(d.get("chance") or 0))[:5]
        lines.append("推荐刷取顺序：")
        for i, d in enumerate(top, start=1):
            chance = d.get("chance")
            chance_text = f"{chance}%" if chance not in (None, "") else "概率未公开"
            lines.append(f"  {i}. {d['loc']} · {chance_text}（{d.get('rarity') or '—'}）")
    recipe = item.get("recipe")
    name = item.get("zh") or ""
    if "圣装" in name or "Prime" in name:
        lines.append("圣装条目主要来自虚空遗物，可在遗物界面按名称筛选后组队开启。")
    if not drops and not item.get("how") and not lab and not recipe:
        lines.append("暂无公开掉落数据，请以游戏内资料库为准。")
    return lines


class App:
    def __init__(self, root):
        self.root = root
        self.settings = config.load_settings()
        # 窗口对截图/录屏是否隐形：默认关闭，允许系统截屏与录屏拍到程序界面
        capture.set_hide_from_capture(bool(self.settings.get("window_hide_from_capture", False)))
        config.ensure_dirs()
        self.catalog = Catalog()
        self.state = State()
        self.engine = RecognitionEngine(self.settings, self.catalog, self.state,
                                        on_auto_mark=self._on_auto_mark)
        from .item_icons import ItemIconLibrary
        self.icon_lib = ItemIconLibrary(self.catalog)
        self.engine.icon_lib = self.icon_lib
        self.overlay = Overlay(root, self.settings)
        self.hotkeys = None
        self.current_cat = "全部"
        self.keyword = ""
        self.rows = []
        self._refresh_job = None
        self._needs_refresh = False
        self._last_result = None
        self._updating = False
        self.detail_item = None
        self._hotkey_queue = queue.Queue()
        self._last_scroll_note = ""
        self.float_bar = None
        self.review = None
        self.review_visible = False
        self.account_box = None
        self.account_var = tk.StringVar()
        self._dark_mode = False
        self.filter_status = tk.StringVar(value="全部")
        self.filter_part = tk.StringVar(value="全部")
        self.filter_rank = tk.StringVar(value="全部")
        self.cat_filters = {}

        self._build_style()
        self._build_header()
        self._build_statusbar()
        self._build_tabs()
        if bool(self.settings.get("night_mode", False)):
            self._apply_theme(True)
        capture.exclude_from_capture(self.root)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_tree()
        self._refresh_counts()
        self._bind_hotkeys()
        self._apply_background()
        self.engine.start_engine()
        threading.Thread(target=self._build_icon_library, daemon=True).start()
        # 暗卡强识别模型后台预热，避免第一次遇到暗卡时卡顿
        threading.Thread(target=self.engine.ocr.warmup_strong, daemon=True).start()
        self.root.after(120, self._poll)

    def _build_icon_library(self):
        """首次运行下载公开图标并建立哈希库，之后启动直接加载。"""
        try:
            added = self.icon_lib.build()
            logutil.log(f"图标库就绪：{len(self.icon_lib.icons)} 个（本次新增 {added}）")
        except Exception as exc:
            logutil.log_exception("构建图标库失败", exc)

    # ---------- 样式 ----------
    def _build_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, font=FONT)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=FG, font=FONT)
        style.configure("Sub.TLabel", background=BG, foreground=SUB, font=FONT_SMALL)
        style.configure("Title.TLabel", background=BG, foreground=FG, font=FONT_TITLE)
        style.configure("TButton", background=PANEL_2, foreground=FG, borderwidth=0,
                        focusthickness=0, padding=(12, 6), font=FONT)
        style.map("TButton", background=[("active", "#26324a")])
        style.configure("Accent.TButton", background=ACCENT, foreground="#fffdf8",
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Accent.TButton", background=[("active", ACCENT_ACTIVE)])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=PANEL, foreground=SUB, padding=(18, 8),
                        borderwidth=0, font=FONT)
        style.map("TNotebook.Tab", background=[("selected", PANEL_2)],
                  foreground=[("selected", FG)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                        borderwidth=0, rowheight=28, font=FONT)
        style.configure("Treeview.Heading", background=PANEL_2, foreground=SUB,
                        borderwidth=0, font=FONT_SMALL, padding=(6, 6))
        style.map("Treeview", background=[("selected", SELECT_BG)],
                  foreground=[("selected", FG)])
        style.configure("TEntry", fieldbackground=PANEL_2, foreground=FG, borderwidth=0,
                        insertcolor=FG)
        style.configure("TCombobox", fieldbackground=PANEL_2, background=PANEL_2,
                        foreground=FG, arrowcolor=FG, bordercolor=BORDER,
                        lightcolor=PANEL_2, darkcolor=PANEL_2, padding=4)
        style.map("TCombobox",
                  fieldbackground=[("readonly", PANEL_2)],
                  foreground=[("readonly", FG)],
                  background=[("readonly", PANEL_2)])
        self.root.option_add("*TCombobox*Listbox.background", PANEL_2)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_ACTIVE)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#2b2b33")
        style.configure("TCheckbutton", background=BG, foreground=FG, font=FONT)
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=PANEL_2,
                        borderwidth=0)

    # ---------- 顶部 ----------
    def _build_header(self):
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(bar, text="WARFRAME 图鉴", bg=BG, fg=FG, font=FONT_TITLE).pack(side="left")
        tk.Label(bar, text="纯截图识别 · 不读取游戏内存 · 不修改游戏数据", bg=BG, fg=SUB,
                 font=FONT_SMALL).pack(side="left", padx=(12, 0), pady=(6, 0))

        right = tk.Frame(bar, bg=BG)
        right.pack(side="right")
        self.var_top = tk.BooleanVar(value=False)
        tk.Label(right, text="WARFRAME", bg=BG, fg="#d8cbb0", font=("Georgia", 10, "bold")).pack(side="left", padx=(0, 10))
        ttk.Button(right, text="清空数据", command=self._clear_data).pack(side="left", padx=(0, 6))
        # 清空数据旁：窗口对截图/录屏隐形开关（默认关闭，允许系统截屏；打开后自动识别不会扫到自己）
        self.var_capture_hide = tk.BooleanVar(
            value=bool(self.settings.get("window_hide_from_capture", False)))
        self.capture_hide_btn = ttk.Checkbutton(
            right, text="窗口对截图隐形", variable=self.var_capture_hide,
            command=self._toggle_capture_hide)
        self.capture_hide_btn.pack(side="left", padx=(0, 10))
        ttk.Button(right, text="更换背景", command=self._choose_background).pack(side="left", padx=(0, 6))
        ttk.Button(right, text="默认背景", command=self._clear_background).pack(side="left", padx=(0, 6))
        self.night_btn = ttk.Button(
            right, text="☀" if self._dark_mode else "🌙", width=3,
            command=self._toggle_night)
        self.night_btn.pack(side="left", padx=(0, 12))
        self._apply_topmost()

    # ---------- 主体 ----------
    def _apply_topmost(self):
        try:
            self.root.attributes("-topmost", bool(self.var_top.get()))
        except tk.TclError:
            pass
        self.settings["window_topmost"] = bool(self.var_top.get())

    def _toggle_capture_hide(self):
        """顶部开关：窗口是否对截图/录屏隐形（默认关，允许系统截屏和录屏）。"""
        hide = bool(self.var_capture_hide.get())
        self.settings["window_hide_from_capture"] = hide
        config.save_settings(self.settings)
        capture.set_hide_from_capture(hide)
        self.status_var.set(
            "窗口已对截图/录屏隐形：自动识别不会扫到自己（此时系统截屏拍不到本窗口）" if hide
            else "窗口可被截屏/录屏拍到：系统截屏、录屏正常显示本窗口")

    # ---------- 背景图 ----------
    def _choose_background(self):
        path = filedialog.askopenfilename(
            title="选择背景图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp")])
        if not path:
            return
        self.settings["bg_image"] = path
        config.save_settings(self.settings)
        self._apply_background()
        self.status_var.set("背景已更换")

    def _clear_background(self):
        self.settings["bg_image"] = ""
        config.save_settings(self.settings)
        self._apply_background()
        self.status_var.set("已恢复默认背景")

    def _toggle_night(self):
        """小月亮按钮：一键切换日间 / 夜间暗色调。"""
        self._apply_theme(not self._dark_mode)
        self.settings["night_mode"] = bool(self._dark_mode)
        try:
            config.save_settings(self.settings)
        except Exception:
            pass
        self.status_var.set("已切换到夜间模式" if self._dark_mode else "已切换到日间模式")

    def _apply_theme(self, dark):
        global BG, PANEL, PANEL_2, FG, SUB, ACCENT, GOLD, BORDER, SELECT_BG, ACCENT_ACTIVE
        self._dark_mode = bool(dark)
        pal = DARK_PALETTE if dark else LIGHT_PALETTE
        BG = pal["BG"]
        PANEL = pal["PANEL"]
        PANEL_2 = pal["PANEL_2"]
        FG = pal["FG"]
        SUB = pal["SUB"]
        ACCENT = pal["ACCENT"]
        GOLD = pal["ACCENT"]
        BORDER = pal["BORDER"]
        SELECT_BG = pal["SELECT"]
        ACCENT_ACTIVE = "#e0be6a" if dark else "#c39a4d"
        # 同步其他模块的调色板，之后新建的弹窗、卡片也使用当前主题
        ui_cards_module.BG = pal["BG"]
        ui_cards_module.CARD = pal["CARD"]
        ui_cards_module.CARD_ACTIVE = pal["CARD_ACTIVE"]
        ui_cards_module.FG = pal["FG"]
        ui_cards_module.SUB = pal["SUB"]
        ui_cards_module.STATUS_FG = {0: pal["UNKNOWN"], 1: pal["OWNED"], 2: pal["MASTERED"]}
        ui_collect_module.BG = pal["BG"]
        ui_collect_module.PANEL = pal["PANEL"]
        ui_collect_module.PANEL_2 = pal["PANEL_2"]
        ui_collect_module.BORDER = pal["BORDER"]
        ui_collect_module.FG = pal["FG"]
        ui_collect_module.SUB = pal["SUB"]
        try:
            self.root.configure(bg=BG)
        except tk.TclError:
            pass
        self._build_style()
        mapping = _theme_color_map(dark)
        seen = set()
        widgets = []
        overlay_win = getattr(getattr(self, "overlay", None), "win", None)

        def walk(widget):
            if id(widget) in seen or widget is overlay_win:
                return
            seen.add(id(widget))
            widgets.append(widget)
            try:
                for child in widget.winfo_children():
                    walk(child)
            except Exception:
                pass

        walk(self.root)
        for extra in (getattr(self, "review", None), getattr(self, "float_bar", None)):
            if extra is not None:
                try:
                    walk(extra)
                except Exception:
                    pass
        opts = ("background", "foreground", "activebackground", "activeforeground",
                "selectbackground", "selectforeground", "selectcolor",
                "highlightbackground", "insertbackground")
        for widget in widgets:
            for opt in opts:
                try:
                    cur = str(widget.cget(opt)).lower()
                except Exception:
                    continue
                new = mapping.get(cur)
                if new:
                    try:
                        widget.configure(**{opt: new})
                    except Exception:
                        pass
        # Treeview / 文本标签重新上色
        self.tree.tag_configure("st0", foreground=pal["UNKNOWN"])
        self.tree.tag_configure("st1", foreground=pal["OWNED"])
        self.tree.tag_configure("st2", foreground=pal["MASTERED"])
        self.detail.tag_configure("h1", foreground=pal["FG"])
        self.detail.tag_configure("h2", foreground=pal["ACCENT"])
        self.detail.tag_configure("muted", foreground=pal["SUB"])
        self.detail.tag_configure("ok", foreground=pal["OK"])
        self.detail.tag_configure("warn", foreground=pal["OWNED"])
        self.detail.tag_configure("bad", foreground=pal["UNKNOWN"])
        self.detail.tag_configure("mastered", foreground=pal["MASTERED"])
        self.detail.tag_configure("part_mastered", foreground=pal["PART_FG"],
                                  background=pal["PART_BG"])
        self.drop_view.tag_configure("h2", foreground=pal["ACCENT"])
        self.drop_view.tag_configure("muted", foreground=pal["SUB"])
        self.drop_view.tag_configure("relic", foreground=pal["RELIC"])
        self.drop_view.tag_configure("mastered", foreground=pal["MASTERED"])
        self.drop_view.tag_configure("part_mastered", foreground=pal["PART_FG"])
        try:
            self._refresh_tree()
        except Exception:
            pass
        if getattr(self, "night_btn", None) is not None:
            try:
                self.night_btn.configure(text="☀" if dark else "🌙")
            except tk.TclError:
                pass
        try:
            self._apply_background()
        except Exception:
            pass

    def _clear_data(self):
        """手动清空本地图鉴数据；平时更新 / 重开程序绝不会自动删除数据。"""
        if not messagebox.askyesno(
                "清空数据",
                "确定要清空当前账号的全部图鉴数据吗？\n\n"
                "会清空：已获得 / 已精通状态、部件与遗物数量、赋能等级与数量、收藏。\n"
                "不会删除：图鉴条目、设置、背景图、图标缓存。",
                parent=self.root):
            return
        self.state.clear_current()
        try:
            self.collect.pending.clear()
            self.collect.lines = []
            self.collect._refresh()
        except Exception:
            pass
        self._refresh_tree()
        self._refresh_counts()
        if self.detail_item is not None:
            self._show_detail(self.detail_item)
        self.status_var.set("本地图鉴数据已清空")

    def _apply_background(self):
        """把自定义图片铺在窗口最底层，压暗后作为底色。"""
        path = self.settings.get("bg_image") or ""
        if getattr(self, "_bg_label", None) is not None:
            self._bg_label.destroy()
            self._bg_label = None
        self._bg_photo = None
        if not path or not os.path.exists(path):
            return
        try:
            from PIL import Image, ImageEnhance, ImageTk
            image = Image.open(path).convert("RGB")
            width = max(1600, self.root.winfo_screenwidth())
            height = max(900, self.root.winfo_screenheight())
            scale = max(width / image.width, height / image.height)
            image = image.resize((int(image.width * scale), int(image.height * scale)))
            left = (image.width - width) // 2
            top = (image.height - height) // 2
            image = image.crop((left, top, left + width, top + height))
            image = ImageEnhance.Brightness(image).enhance(0.88)
            self._bg_photo = ImageTk.PhotoImage(image)
            self._bg_label = tk.Label(self.root, image=self._bg_photo, bd=0, bg=BG)
            self._bg_label.place(x=0, y=0, relwidth=1, relheight=1)
            self._bg_label.lower()
        except Exception as exc:
            logutil.log(f"背景图加载失败：{exc}")

    def toggle_float_bar(self):
        """采集页按钮：打开 / 关闭逐行核对小窗。"""
        self._toggle_scan()

    # ---------- 手动框选识别 ----------
    def open_region_picker(self):
        """整屏冻结，让用户框选一块区域后识别，结果填进核对窗。"""
        self.collect.abort_capture()
        self.collect.stop_auto()
        self.engine.disable()
        ScreenSnip(self, self._snip_done)

    def _snip_done(self, crop, offset, screen):
        """框选完成：只识别这一块，识别结果填进核对窗等确认。"""
        icon_augment = bool(self.settings.get("icon_augment", True))
        mode_inventory = self.engine.screen_mode == "inventory"
        # 先把核对窗顶出来并归零，让用户立刻看到“正在识别”的反馈
        if self.review is None:
            self.review = ReviewWindow(self)
        self.review_visible = True
        self.review.show()
        self.review.set_progress(0, "正在识别文字…")
        self._snip_progress(2, "正在识别文字…")

        def work():
            try:
                # 大区域也至少放大 2 倍，否则“最高等级”这类小字会整片漏检
                if crop.width >= 700:
                    up = 2.0
                else:
                    up = max(2.0, min(3.2, 1400.0 / max(1, crop.width)))
                big = crop.resize((max(1, int(crop.width * up)), max(1, int(crop.height * up))))
                lines = self.engine.ocr.recognize(big, include_quantities=True, scale=1.0)
                from .mastery_scan import drop_overlay_labels
                lines = drop_overlay_labels(lines)
                self._snip_progress(45, "文字识别完成，正在核对暗卡…")
                from . import card_state
                from .mastery_scan import card_blocks, is_card_name_line
                # 先把 OCR 行按卡片聚成组：一张卡上的名称、最高等级/无等级、数量等算同一张卡，
                # 只对“名称条发暗”的卡片做增强识别，进度也按卡片张数统计。
                boxed_lines = [line for line in lines
                               if line.get("box") and not line.get("quantity_zone")]
                values = card_state.score_many(big, [line["box"] for line in boxed_lines])
                score_by_line = {id(line): value for line, value in zip(boxed_lines, values)}
                dark_cards = []
                if icon_augment:
                    for block in card_blocks(boxed_lines, up):
                        names = [line for line in block if is_card_name_line(line)]
                        if not names:
                            continue
                        primary = max(names, key=lambda l: len("".join((l.get("text") or "").split())))
                        value = score_by_line.get(id(primary))
                        if value is not None and value <= 0.12:
                            dark_cards.append(names)
                if dark_cards and icon_augment:
                    total = min(40, len(dark_cards))
                    self._snip_progress(60, f"正在强化识别 {total} 张暗卡…")
                    try:
                        strong_ok = (bool(self.settings.get("strong_rec_enabled", True))
                                     and self.engine.ocr.strong.available())
                        from .mastery_scan import _is_equip, _is_scan
                        accept = _is_scan if mode_inventory else _is_equip

                        def usable(text):
                            """认出来的文字必须能对上图鉴条目，否则认为没认出来。"""
                            if not text:
                                return False
                            return self.engine.matcher.match_line(
                                text, None, accept=accept) is not None

                        # PP-OCRv5 server 深识别：模型已放进 assets/models 就自动启用；
                        # 单行约 5~15 秒，每屏最多精修 1 行，避免框选识别卡太久。
                        deep_ok = self.engine.ocr.strong.deep_available()
                        strong_left = 1 if deep_ok else 0
                        strong_deadline = time.perf_counter() + 6.0
                        for card_index, names in enumerate(dark_cards[:40], start=1):
                            for line in names:
                                bx, by, bw, bh = line["box"]
                                # 只裁名称条本身并留一点余量，放大交给强模型
                                left = int(max(0, bx - 6))
                                right = int(min(big.width, bx + bw + 6))
                                top = int(max(0, by - 4))
                                bottom = int(min(big.height, by + bh + 4))
                                if right - left < 16 or bottom - top < 8:
                                    continue
                                piece = big.crop((left, top, right, bottom))
                                if strong_ok:
                                    text, score = self.engine.ocr.recognize_line(piece)
                                    if usable(text) and score >= 0.35:
                                        line["text"] = text
                                        line["score"] = max(float(line.get("score") or 0), score)
                                        line["via"] = "暗卡强识别"
                                    elif strong_left > 0 and time.perf_counter() < strong_deadline:
                                        strong_left -= 1
                                        text2, score2 = self.engine.ocr.recognize_line(
                                            piece, tier="strong")
                                        if usable(text2) and score2 >= 0.3:
                                            line["text"] = text2
                                            line["score"] = max(float(line.get("score") or 0), score2)
                                            line["via"] = "暗卡深识别"
                                else:
                                    # 没有强模型时退回普通模型增强识别
                                    from PIL import ImageEnhance, ImageOps
                                    alt = ImageOps.autocontrast(piece.convert("L"), cutoff=1)
                                    alt = ImageEnhance.Contrast(alt).enhance(2.2).convert("RGB")
                                    alt = alt.resize((alt.width * 2, alt.height * 2))
                                    extra = self.engine.ocr.recognize(alt, include_quantities=False,
                                                                      scale=1.0)
                                    if extra and extra[0].get("text"):
                                        line["text"] = extra[0]["text"]
                            if card_index % 4 == 0 and card_index < total:
                                self._snip_progress(
                                    60 + min(10, card_index // 4),
                                    f"正在强化识别暗卡 {card_index}/{total}…")
                    except Exception as exc:
                        logutil.log_exception("暗卡增强识别失败", exc)
                ox, oy = offset
                for line in lines:
                    if line.get("box"):
                        bx, by, bw, bh = line["box"]
                        line["box"] = (bx / up + ox, by / up + oy, bw / up, bh / up)
                try:
                    from .mastery_scan import _is_equip, _is_inventory_item, strong_scan_unmatched_cells
                    lines = strong_scan_unmatched_cells(
                        screen, lines, self.engine.matcher,
                        _is_inventory_item if mode_inventory else _is_equip,
                        self.engine.ocr, max_cells=12)
                except Exception as exc:
                    logutil.log_exception("框选卡片格强识别失败", exc)
                from . import card_state
                from .mastery_scan import (attach_dialog_crops, parse, parse_inventory,
                                           sort_screen_rows, split_card_grid, split_uncertain)
                if mode_inventory:
                    # 仓库模式：只识别部件 / 遗物 / 赋能，绝不产出战甲武器本体
                    rows = parse_inventory(lines, self.engine.matcher)
                    rows = [r for r in rows
                            if r["item"].get("cat") in {"部件", "遗物", "赋能"}]
                    if rows:
                        from .arcane_rank import fill_arcane_ranks
                        fill_arcane_ranks(screen, rows)
                    rows, conflicts = split_card_grid(rows)
                    rows = sort_screen_rows(rows)
                    rows, uncertain = split_uncertain(rows)
                    groups = []
                    for row in rows:
                        if groups and abs(row["box"][1] - groups[-1][0]["box"][1]) <= max(8, row["box"][3] * 1.8):
                            groups[-1].append(row)
                        else:
                            groups.append([row])
                    for group in groups:
                        group.sort(key=lambda r: r["box"][0])
                    ordered = [row for group in groups for row in group]
                    if conflicts or uncertain:
                        attach_dialog_crops(conflicts, uncertain, screen)
                        self._snip_progress(100, f"识别完成：{len(ordered)} 项，有 {len(conflicts) + len(uncertain)} 项待确认")
                        self.root.after(0, lambda r=ordered, c=conflicts, u=uncertain:
                                        self._finish_manual_conflict(r, c, u))
                        return
                    self._snip_progress(100, f"识别完成：{len(ordered)} 项")
                    self.root.after(0, lambda: self._apply_manual(ordered, groups))
                    return
                rows = parse(lines, self.engine.matcher)
                # 同一张卡不要因为丢了“圣装”前缀就多出一个普通版
                prime_names = {r["item"]["zh"] for r in rows
                               if (r["item"].get("zh") or "").startswith("圣装")}
                kept = []
                for row in rows:
                    name = row["item"].get("zh") or ""
                    if not name.startswith("圣装") and ("圣装" + name) in prime_names:
                        same_card = any(
                            (other["item"].get("zh") or "") == "圣装" + name
                            and abs(other["box"][0] - row["box"][0]) <= max(24, row["box"][2])
                            and abs(other["box"][1] - row["box"][1]) <= max(14, row["box"][3] * 2.2)
                            for other in rows)
                        if same_card:
                            continue
                    kept.append(row)
                rows = kept
                rows = self._refine_by_screen(rows, lines)
                # 小字“最高等级”容易整片漏检，对没判成精通的卡片单独放大复核一次
                if icon_augment:
                    self._snip_progress(72, "正在复核精通标记…")
                    for row in rows:
                        if row.get("status") == "mastered":
                            continue
                        x, y, w, h = row["box"]
                        top = int(y + h * 0.5)
                        left = int(max(0, x - 6))
                        right = int(min(screen.width, x + w + 8))
                        bottom = int(min(screen.height, top + max(18, h * 1.8)))
                        if right - left < 12 or bottom - top < 10:
                            continue
                        strip = screen.crop((left, top, right, bottom))
                        strip = strip.resize((strip.width * 3, strip.height * 3))
                        for extra in self.engine.ocr.recognize(strip, include_quantities=False,
                                                               scale=1.0):
                            if "最高等级" in (extra.get("text") or ""):
                                row["status"] = "mastered"
                                row["via"] = "局部复核：最高等级"
                                break
                if rows:
                    dims = card_state.classify(
                        screen, [r["box"] for r in rows],
                        float(self.settings.get("dim_sensitivity", 1.0)))
                    for row, dim in zip(rows, dims):
                        if dim is True:
                            row["status"] = "hidden"
                            row["via"] = "名称条无白底（未获得）"
                        elif dim is False and row["status"] == "unknown":
                            row["status"] = "owned"
                            row["via"] = "名称条白底（已获得）"
                # 精通模式只保留装备本体，不混入仓库的部件 / 遗物 / 赋能
                if not icon_augment:
                    self._snip_progress(75, "正在整理识别结果…")
                groups = []
                for row in sorted(rows, key=lambda r: r["box"][1]):
                    if groups and abs(row["box"][1] - groups[-1][0]["box"][1]) <= max(8, row["box"][3] * 1.8):
                        groups[-1].append(row)
                    else:
                        groups.append([row])
                # 严格按截图顺序：从上到下，同一行内从左到右
                for group in groups:
                    group.sort(key=lambda r: r["box"][0])
                ordered = [row for group in groups for row in group]
                if self.icon_lib.ready() and icon_augment:
                    self._snip_progress(86, "正在匹配图标…")
                    try:
                        self._icon_augment(screen, ordered, groups)
                    except Exception as exc:
                        logutil.log_exception("图标匹配补充失败", exc)
                ordered, conflicts = split_card_grid(ordered)
                ordered, uncertain = split_uncertain(ordered)
                if conflicts or uncertain:
                    attach_dialog_crops(conflicts, uncertain, screen)
                    self._snip_progress(100, f"识别完成：{len(ordered)} 项，有 {len(conflicts) + len(uncertain)} 项待确认")
                    self.root.after(0, lambda r=ordered, c=conflicts, u=uncertain:
                                    self._finish_manual_conflict(r, c, u))
                else:
                    self._snip_progress(100, f"识别完成：{len(ordered)} 项")
                    self.root.after(0, lambda: self._apply_manual(ordered, groups))
            except Exception as exc:
                logutil.log_exception("框选识别失败", exc)
                self.root.after(0, lambda e=exc: self.status_var.set(f"框选识别失败：{e}"))

        threading.Thread(target=work, daemon=True).start()

    def _save_custom(self, name, desc, how):
        path = config.CUSTOM_ITEMS_PATH
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                data = []
        except Exception:
            data = []
        result, found = [], False
        for raw in data:
            if isinstance(raw, str):
                raw = {"name": raw}
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            if raw["name"] == name:
                raw = {"name": name, "desc": desc, "how": how}
                found = True
            result.append(raw)
        if not found:
            result.append({"name": name, "desc": desc, "how": how})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)

    def _edit_custom(self, item):
        """编辑未收录物品的介绍与获取方式。"""
        name = item.get("zh") or ""
        desc = simpledialog.askstring("编辑介绍", f"{name} 的介绍：",
                                      initialvalue=item.get("desc") or "", parent=self.root)
        if desc is None:
            return
        how = simpledialog.askstring("编辑获取方式", f"{name} 的获取方式：",
                                     initialvalue=(item.get("how") or [""])[0], parent=self.root)
        if how is None:
            return
        item["desc"] = desc
        item["how"] = [how] if how else []
        try:
            self._save_custom(name, desc, how)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self._show_detail(item)

    def _snip_progress(self, percent, text=""):
        """把识别进度同步到核对窗的进度条，后台线程调用后回到主线程执行。"""
        def apply():
            if text:
                self.status_var.set(text)
            review = getattr(self, "review", None)
            if review is not None:
                try:
                    review.set_progress(percent, text)
                except tk.TclError:
                    pass
        self.root.after(0, apply)

    def _icon_augment(self, screen, ordered, groups):
        """用图标匹配补上 OCR 漏掉的卡片（尤其是暗卡）。"""
        from .mastery_scan import MASTERABLE_CATS

        known = {r["item"]["id"] for r in ordered}
        for group in groups:
            xs = sorted(r["box"][0] for r in group)
            if len(xs) < 2:
                continue
            gaps = [b - a for a, b in zip(xs, xs[1:]) if 40 < b - a < 400]
            if not gaps:
                continue
            gaps.sort()
            column = gaps[len(gaps) // 2]
            name_y = min(r["box"][1] for r in group)
            name_h = max(r["box"][3] for r in group)
            columns = set(xs)
            left = xs[0]
            while left - column > 8:
                left -= column
                columns.add(left)
            right = xs[-1]
            while right + column < screen.width - 8:
                right += column
                columns.add(right)
            for x in sorted(columns):
                if any(abs(x - known_x) < column * 0.5 for known_x in xs):
                    continue
                icon_h = max(24, column * 0.72)
                top = int(name_y - icon_h * 0.95)
                if top < 0:
                    continue
                crop = screen.crop((int(x), top, int(x + column * 0.92), int(top + icon_h)))
                item, distance = self.icon_lib.match(crop)
                if not item or item["id"] in known:
                    continue
                # 图标库只补可精通装备，部件 / Zaw 零件等一律不要
                if item.get("cat") not in MASTERABLE_CATS:
                    continue
                known.add(item["id"])
                row = {"item": item, "name": item.get("zh"), "status": "hidden",
                       "box": (x, name_y, column * 0.9, name_h),
                       "via": f"图标匹配（距离 {distance}）"}
                group.append(row)
                ordered.append(row)

    def _group_rows_for_review(self, rows):
        groups = []
        for row in sorted(rows, key=lambda r: r["box"][1]):
            if groups and abs(row["box"][1] - groups[-1][0]["box"][1]) <= max(8, row["box"][3] * 1.8):
                groups[-1].append(row)
            else:
                groups.append([row])
        for group in groups:
            group.sort(key=lambda r: r["box"][0])
        return groups

    def _finish_manual_conflict(self, rows, conflicts, uncertain=None):
        """手动框选 / 补扫时同格多结果或结果不确定：弹窗让用户确认后再进入核对清单。"""
        chosen = ask_conflict_choices(self, conflicts) if conflicts else []
        picked = ask_uncertain_choices(self, uncertain) if uncertain else []
        final = sort_screen_rows(list(rows) + list(chosen) + list(picked))
        self._apply_manual(final, self._group_rows_for_review(final))

    def _apply_manual(self, rows, groups):
        self.collect.pending.clear()
        self.collect._scan_seen_ids = set()
        self.collect._scan_seen_cats = set()
        self.collect._deleted_ids = set()
        self.collect.full_scan = False
        self.collect.lines = []
        self.collect.line_index = 0
        self.collect.add_results(rows)
        self.collect.set_lines(groups)
        if self.review is None:
            self.review = ReviewWindow(self)
        self.review_visible = True
        self.review.show()
        if rows:
            self.status_var.set(f"框选识别完成：{len(rows)} 项，请在核对窗里确认后写入")
        else:
            self.status_var.set("这块区域没有识别到图鉴里的物品")

    def _refine_by_screen(self, rows, lines=None):
        """同一屏一般属于同一个分类页：纠正跑偏分类的条目，并补回没被认出的卡片。

        例：整屏都是曲翼枪械，某张卡被认成主武器“德拉”会纠正为“菲德菈”；
        暗卡把“蕈菇”认成“草菇”时，也会在曲翼枪械词表里补回“蕈菇”。
        """
        from collections import Counter

        from .mastery_scan import MASTERABLE_CATS

        cats = Counter(r["item"].get("cat") for r in rows
                       if r["item"].get("cat") in MASTERABLE_CATS)
        if not cats:
            return rows
        main_cat, count = cats.most_common(1)[0]
        if count < 2 or count < len(rows) * 0.6:
            return rows
        fixed = 0
        for row in rows:
            cat = row["item"].get("cat")
            if cat == main_cat:
                continue
            text = row.get("text") or row["item"].get("zh") or ""
            alt = self.engine.matcher.match_in_cats(text, {main_cat}, 0.55, True)
            if alt is None:
                continue
            row["item"] = alt.item
            row["name"] = alt.item.get("zh")
            row["via"] = f"同屏纠错（{cat} → {main_cat}）"
            fixed += 1
        added = 0
        if lines:
            used = {(r.get("text") or "").strip() for r in rows}
            taken = {r["item"]["id"] for r in rows}
            for line in lines:
                if line.get("quantity_zone") or not line.get("box"):
                    continue
                text = (line.get("text") or "").strip()
                if len(text) < 2 or len(text) > 10 or text in used:
                    continue
                if any(word in text for word in ("等级", "设计图")):
                    continue
                alt = self.engine.matcher.match_in_cats(text, {main_cat}, 0.6, True)
                if alt is None or alt.item["id"] in taken:
                    continue
                rows.append({
                    "item": alt.item,
                    "name": alt.item.get("zh"),
                    "text": text,
                    "status": "owned",
                    "box": line["box"],
                    "via": f"同屏补字（{main_cat}）",
                })
                taken.add(alt.item["id"])
                used.add(text)
                added += 1
        if fixed or added:
            logutil.log(f"同屏纠错：修正 {fixed} 项，补回 {added} 项 → {main_cat}")
        return rows

    def _build_tabs(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=18, pady=(0, 8))

        self.tab_atlas = tk.Frame(self.notebook, bg=BG)
        self.tab_scan = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(self.tab_atlas, text="图鉴")
        self.collect = CollectPanel(self.notebook, self)
        self.notebook.add(self.collect.frame, text="精通采集")
        self._build_atlas(self.tab_atlas)
        self._build_scan(self.tab_scan)

    def _build_atlas(self, parent):
        wrap = tk.Frame(parent, bg=BG)
        wrap.pack(fill="both", expand=True, pady=8)

        # 左侧分类
        left = tk.Frame(wrap, bg=PANEL, width=170)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)
        tk.Label(left, text="分类", bg=PANEL, fg=SUB, font=FONT_SMALL).pack(anchor="w", padx=14, pady=(12, 6))
        self.cat_list = tk.Listbox(left, bg=PANEL, fg=FG, selectbackground=SELECT_BG,
                                   selectforeground="#ffffff", bd=0, highlightthickness=0,
                                   activestyle="none", font=FONT, exportselection=False)
        self.cat_list.pack(fill="both", expand=True, padx=8, pady=(0, 10))
        self.cat_list.bind("<<ListboxSelect>>", self._on_cat_select)
        self._fill_categories()

        # 中间列表
        center = tk.Frame(wrap, bg=BG)
        center.pack(side="left", fill="both", expand=True)
        # 顶部固定工具栏（搜索 + 筛选），物品列表在下方独立滚动
        toolbar = tk.Frame(center, bg=BG)
        toolbar.pack(fill="x", pady=(0, 8))
        search_bar = tk.Frame(toolbar, bg=BG)
        search_bar.pack(fill="x")
        tk.Label(search_bar, text="搜索", bg=BG, fg=SUB, font=FONT_SMALL).pack(side="left", padx=(0, 8))
        self.search_var = tk.StringVar()
        entry = ttk.Entry(search_bar, textvariable=self.search_var, font=FONT)
        entry.pack(side="left", fill="x", expand=True)
        self.search_var.trace_add("write", lambda *_: self._schedule_refresh())
        ttk.Button(search_bar, text="刷新", command=self._refresh_tree).pack(side="left", padx=6)
        ttk.Button(search_bar, text="卡片 / 列表", command=self._switch_view).pack(side="left")

        # 第二行筛选条件（按分类动态显示/隐藏，固定在顶部不随物品滚动）
        self.filter_bar = tk.Frame(toolbar, bg=BG)
        self.filter_bar.pack(fill="x", pady=(6, 0))
        self.lbl_status = tk.Label(self.filter_bar, text="状态", bg=BG, fg=SUB, font=FONT_SMALL)
        self.status_filter_box = ttk.Combobox(
            self.filter_bar, textvariable=self.filter_status, state="readonly", width=8,
            values=["全部", "已精通", "未精通", "未获得"])
        self.lbl_status.grid(row=0, column=0, padx=(0, 4), sticky="w")
        self.status_filter_box.grid(row=0, column=1, padx=(0, 10), sticky="w")
        self.status_filter_box.bind("<<ComboboxSelected>>", lambda e: self._on_filter_change())
        self.lbl_part = tk.Label(self.filter_bar, text="部件", bg=BG, fg=SUB, font=FONT_SMALL)
        self.part_filter_box = ttk.Combobox(
            self.filter_bar, textvariable=self.filter_part, state="readonly", width=8,
            values=["全部", "圣装部件", "普通部件"])
        self.lbl_part.grid(row=0, column=2, padx=(0, 4), sticky="w")
        self.part_filter_box.grid(row=0, column=3, padx=(0, 10), sticky="w")
        self.part_filter_box.bind("<<ComboboxSelected>>", lambda e: self._on_part_filter())
        self.lbl_rank = tk.Label(self.filter_bar, text="等级", bg=BG, fg=SUB, font=FONT_SMALL)
        self.rank_filter_box = ttk.Combobox(
            self.filter_bar, textvariable=self.filter_rank, state="readonly", width=7,
            values=["全部", "0级", "1级", "2级", "3级", "4级", "5级"])
        self.lbl_rank.grid(row=0, column=4, padx=(0, 4), sticky="w")
        self.rank_filter_box.grid(row=0, column=5, padx=(0, 10), sticky="w")
        self.rank_filter_box.bind("<<ComboboxSelected>>", lambda e: self._on_filter_change())

        # 物品内容区：只有这里随滚轮滚动
        self.content = tk.Frame(center, bg=BG)
        self.content.pack(fill="both", expand=True)
        cols = ("name", "cat", "status", "quantity", "mr")
        self.tree = ttk.Treeview(self.content, columns=cols, show="headings", selectmode="extended")
        self.tree.heading("name", text="名称")
        self.tree.heading("cat", text="分类")
        self.tree.heading("status", text="状态")
        self.tree.heading("quantity", text="数量")
        self.tree.heading("mr", text="段位需求")
        self.tree.column("name", width=260, anchor="w")
        self.tree.column("cat", width=90, anchor="center")
        self.tree.column("status", width=90, anchor="center")
        self.tree.column("quantity", width=90, anchor="center")
        self.tree.column("mr", width=70, anchor="center")
        self.tree.tag_configure("st0", foreground="#9a9186")
        self.tree.tag_configure("st1", foreground="#b08a3c")
        self.tree.tag_configure("st2", foreground="#3e8f5f")
        # 圣装部件已精通：深紫底 + 浅紫粗体字
        self.tree.tag_configure("part_mastered", background="#3a1f5e", foreground="#f5e9ff",
                                font=("Microsoft YaHei UI", 10, "bold"))
        self._sync_filters_for_category()
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double)

        self.cards = CardGrid(self.content, self)
        self.cards.pack(fill="both", expand=True)

        self.menu = tk.Menu(self.root, tearoff=0, bg=PANEL_2, fg=FG,
                            activebackground="#2b7ff5", activeforeground="white", bd=0)
        self.menu.add_command(label="标记为未获得", command=lambda: self._mark(STATUS_UNKNOWN))
        self.menu.add_command(label="标记为已获得", command=lambda: self._mark(STATUS_OWNED))
        self.menu.add_command(label="标记为已精通", command=lambda: self._mark(STATUS_MASTERED))
        self.menu.add_separator()
        self.menu.add_command(label="收藏 / 取消收藏", command=self._toggle_favorite)
        self.tree.bind("<Button-3>", self._show_menu)

        # 右侧常驻详情：点击卡片后在这里列出母体、蓝图与各合成组件。
        right = tk.Frame(wrap, bg=PANEL, width=350)
        self.detail_panel = right
        right.pack(side="left", fill="y", padx=(10, 0))
        right.pack_propagate(False)

        # 上下两块用可拖动分隔条分开：上面是物品与合成组件，下面是获取方式。
        # 详情内容短时不再留出一大片空白，下面的获取方式也能拿到足够高度；
        # 需要时可以按住中间的分隔条上下拖动调整。
        self.detail_panes = tk.PanedWindow(
            right, orient="vertical", bg=BORDER, sashwidth=7, sashrelief="flat",
            bd=0, opaqueresize=False, showhandle=False)
        self.detail_panes.pack(fill="both", expand=True)

        top_pane = tk.Frame(self.detail_panes, bg=PANEL)
        tk.Label(top_pane, text="物品与合成组件（点组件看获取方式）", bg=PANEL, fg=SUB,
                 font=FONT_SMALL).pack(side="top", anchor="w", padx=14, pady=(10, 4))
        detail_frame = tk.Frame(top_pane, bg=PANEL)
        detail_frame.pack(side="top", fill="both", expand=True)
        self.detail = tk.Text(detail_frame, bg=PANEL, fg=FG, bd=0, highlightthickness=0, wrap="word",
                              font=FONT, padx=14, pady=6, spacing1=2, spacing3=4, height=6)
        detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=self.detail.yview)
        self.detail.configure(yscrollcommand=detail_scroll.set)
        self.detail.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")

        bottom_pane = tk.Frame(self.detail_panes, bg=PANEL)
        tk.Label(bottom_pane, text="获取方式（点组件或物品后显示）", bg=PANEL, fg=SUB,
                 font=FONT_SMALL).pack(side="top", anchor="w", padx=14, pady=(6, 2))
        drop_frame = tk.Frame(bottom_pane, bg=PANEL_2)
        drop_frame.pack(side="top", fill="both", expand=True, padx=(10, 10), pady=(0, 10))
        self.drop_view = tk.Text(drop_frame, bg=PANEL_2, fg=FG, bd=0, highlightthickness=0,
                                 wrap="word", font=FONT_SMALL, padx=12, pady=6,
                                 spacing1=1, spacing3=3, height=6)
        drop_scroll = ttk.Scrollbar(drop_frame, orient="vertical", command=self.drop_view.yview)
        self.drop_view.configure(yscrollcommand=drop_scroll.set)
        self.drop_view.pack(side="left", fill="both", expand=True)
        drop_scroll.pack(side="right", fill="y")

        self.detail_panes.add(top_pane, stretch="always", minsize=120)
        # 获取方式默认占 360 高，分隔条往上提，下面遗物列表一次能看全；
        # 上面的详情/合成组件仍可独立滚动，也可以拖分隔条调整
        self.detail_panes.add(bottom_pane, stretch="never", minsize=150, height=360)
        self.detail.tag_configure("h1", font=("Microsoft YaHei UI", 14, "bold"), foreground="#ffffff")
        self.detail.tag_configure("h2", font=FONT_BOLD, foreground=ACCENT)
        self.detail.tag_configure("muted", foreground=SUB, font=FONT_SMALL)
        self.detail.tag_configure("ok", foreground="#3e8f5f")
        self.detail.tag_configure("warn", foreground="#b08a3c")
        self.detail.tag_configure("bad", foreground="#9a9186")
        self.detail.tag_configure("link", foreground="#8ec5ff")
        self.detail.tag_configure("mastered", foreground="#146b3a", font=FONT_BOLD)
        self.detail.tag_configure("part_mastered", foreground="#5b21b6", background="#f3e8ff",
                                  font=FONT_BOLD)
        self.detail.configure(state="disabled")
        self.drop_view.tag_configure("h2", font=FONT_BOLD, foreground=ACCENT)
        self.drop_view.tag_configure("muted", foreground=SUB, font=FONT_SMALL)
        self.drop_view.tag_configure("relic", foreground="#c9a6ff")
        self.drop_view.tag_configure("mastered", foreground="#146b3a", font=FONT_BOLD)
        self.drop_view.tag_configure("part_mastered", foreground="#6d28d9", font=FONT_BOLD)
        self.drop_view.configure(state="disabled")
        # 鼠标滚轮在详情 / 获取方式里都能直接滚动
        for widget in (self.detail, self.drop_view):
            widget.bind("<MouseWheel>",
                        lambda e, w=widget: (w.yview_scroll(int(-1 * (e.delta / 120)), "units"),
                                             "break")[1])

    def _build_scan(self, parent):
        wrap = tk.Frame(parent, bg=BG)
        wrap.pack(fill="both", expand=True, pady=8)

        left = tk.Frame(wrap, bg=PANEL)
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))

        tk.Label(left, text="识别控制", bg=PANEL, fg=SUB, font=FONT_SMALL).pack(anchor="w", padx=16, pady=(14, 6))
        row = tk.Frame(left, bg=PANEL)
        row.pack(fill="x", padx=16)
        self.scan_btn = ttk.Button(row, text="开始核对（F8）", style="Accent.TButton",
                                   command=self._toggle_scan)
        self.scan_btn.pack(side="left")
        # 校准入口已随 F9 热键一并移除
        ttk.Button(row, text="识别一次", command=self._scan_once_now).pack(side="left")

        self.scan_state = tk.Label(left, text="未开启", bg=PANEL, fg=SUB, font=FONT, justify="left")
        self.scan_state.pack(anchor="w", padx=16, pady=(10, 0))
        tk.Label(left, text="一个快捷键走完整条流程：\n"
                            "1. 打开 个人档案 → 配备，或 仓库 → 出售，按快捷键开始\n"
                            "2. 配备页标注精通状态；部件页标注实际数量\n"
                            "3. 滚动界面自动累积，再按一次结束并弹出清单\n"
                            "4. 核对状态和数量后点“确认写入图鉴”才保存",
                 bg=PANEL, fg=SUB, font=FONT_SMALL, justify="left").pack(anchor="w", padx=16, pady=(6, 0))


        tk.Label(left, text="最近识别结果", bg=PANEL, fg=SUB, font=FONT_SMALL).pack(anchor="w", padx=16, pady=(16, 6))
        cols = ("name", "cat", "status", "via")
        self.recog_tree = ttk.Treeview(left, columns=cols, show="headings", height=9)
        for key, text, width in (("name", "名称", 240), ("cat", "分类", 90),
                                 ("status", "本地状态", 90), ("via", "命中方式", 90)):
            self.recog_tree.heading(key, text=text)
            self.recog_tree.column(key, width=width, anchor="w" if key == "name" else "center")
        self.recog_tree.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.recog_tree.bind("<<TreeviewSelect>>", self._on_recog_select)
        btn_row = tk.Frame(left, bg=PANEL)
        btn_row.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(btn_row, text="把选中的结果标为已精通",
                   command=lambda: self._mark_recog(STATUS_MASTERED)).pack(side="left")
        ttk.Button(btn_row, text="标为已获得",
                   command=lambda: self._mark_recog(STATUS_OWNED)).pack(side="left", padx=8)

        tk.Label(left, text="未识别文本（选中后可绑定到图鉴，下次自动识别）",
                 bg=PANEL, fg=SUB, font=FONT_SMALL).pack(anchor="w", padx=16, pady=(4, 4))
        self.unmatched_list = tk.Listbox(left, bg=PANEL_2, fg=FG, bd=0, highlightthickness=0,
                                        height=5, font=FONT, exportselection=False,
                                        selectbackground=SELECT_BG)
        self.unmatched_list.pack(fill="x", padx=16, pady=(0, 6))
        ttk.Button(left, text="绑定到图鉴条目", command=self._bind_unmatched).pack(anchor="w", padx=16, pady=(0, 12))

        right = tk.Frame(wrap, bg=PANEL, width=380)
        right.pack(side="left", fill="y")
        right.pack_propagate(False)
        tk.Label(right, text="设置", bg=PANEL, fg=SUB, font=FONT_SMALL).pack(anchor="w", padx=16, pady=(14, 8))

        form = tk.Frame(right, bg=PANEL)
        form.pack(fill="x", padx=16)
        self.var_toggle = tk.StringVar(value=self.settings.get("hotkey_toggle", "f8"))
        self.var_calib = tk.StringVar(value=self.settings.get("hotkey_calibrate", "f9"))
        self.var_interval = tk.IntVar(value=int(self.settings.get("scan_interval_ms", 1200)))
        self.var_warn = tk.IntVar(value=int(self.settings.get("warn_no_detect_sec", 10)))
        self.var_scale = tk.DoubleVar(value=float(self.settings.get("ocr_scale", 1.0)))
        self.var_font = tk.IntVar(value=int(self.settings.get("overlay_font_size", 13)))
        self.var_icon = tk.BooleanVar(value=bool(self.settings.get("icon_match_enabled", True)))
        self.var_automark = tk.BooleanVar(value=bool(self.settings.get("icon_auto_mark", True)))
        self.var_threshold = tk.DoubleVar(value=float(self.settings.get("icon_threshold", 0.8)))
        ratio = self.settings.get("scan_region_ratio")
        self.var_full_window = tk.BooleanVar(value=ratio is None)
        self.var_ratio = tk.StringVar(value=",".join(str(v) for v in ratio) if ratio else "")

        def add_row(label, var):
            line = tk.Frame(form, bg=PANEL)
            line.pack(fill="x", pady=5)
            tk.Label(line, text=label, bg=PANEL, fg=FG, font=FONT, width=14, anchor="w").pack(side="left")
            ttk.Entry(line, textvariable=var, width=12).pack(side="left")

        add_row("采集快捷键", self.var_toggle)
        add_row("校准快捷键", self.var_calib)
        add_row("扫描间隔(ms)", self.var_interval)
        add_row("无检测提醒(s)", self.var_warn)
        add_row("OCR 缩放", self.var_scale)
        add_row("标注字号", self.var_font)
        add_row("图标阈值", self.var_threshold)
        add_row("识别区域比例", self.var_ratio)
        tk.Label(form, text="格式：左,上,右,下（0~1）", bg=PANEL, fg=SUB, font=FONT_SMALL).pack(anchor="w")
        ttk.Checkbutton(form, text="识别整个窗口（更慢）", variable=self.var_full_window).pack(anchor="w", pady=(4, 0))
        ttk.Checkbutton(form, text="启用精通图标匹配", variable=self.var_icon).pack(anchor="w", pady=(8, 0))
        ttk.Checkbutton(form, text="图标命中时自动标记为已精通", variable=self.var_automark).pack(anchor="w", pady=(4, 0))

        ttk.Button(right, text="保存设置", style="Accent.TButton",
                   command=self._save_settings).pack(fill="x", padx=16, pady=(16, 6))
        ttk.Button(right, text="重置标注位置", command=self._reset_region).pack(fill="x", padx=16, pady=4)
        ttk.Button(right, text="在线模型（可选）…", command=self._open_cloud_dialog).pack(fill="x", padx=16, pady=4)
        ttk.Button(right, text="更新图鉴数据（公开源）", command=self._update_catalog).pack(fill="x", padx=16, pady=4)

        data_row = tk.Frame(right, bg=PANEL)
        data_row.pack(fill="x", padx=16, pady=(4, 12))
        ttk.Button(data_row, text="导出状态", command=self._export_state).pack(side="left", expand=True, fill="x")
        ttk.Button(data_row, text="导入状态", command=self._import_state).pack(side="left", expand=True, fill="x", padx=(8, 0))

        self.data_info = tk.Label(right, text="", bg=PANEL, fg=SUB, font=FONT_SMALL, justify="left")
        self.data_info.pack(anchor="w", padx=16, pady=(4, 12))
        meta = self.catalog.meta
        self.data_info.configure(
            text=f"图鉴条目：{meta.get('count')}\n数据版本：{meta.get('packageVersion') or meta.get('gameVersion')}\n"
                 f"生成时间：{meta.get('generated')}\n数据来源：{meta.get('source')}")

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg=PANEL, height=30)
        bar.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value="就绪")
        tk.Label(bar, textvariable=self.status_var, bg=PANEL, fg=SUB, font=FONT_SMALL).pack(
            side="left", padx=16, pady=6)
        self.counts_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.counts_var, bg=PANEL, fg=SUB, font=FONT_SMALL).pack(
            side="right", padx=16)

    # ---------- 图鉴交互 ----------
    def _fill_categories(self):
        self.cat_list.delete(0, "end")
        self._cats = ["全部"] + self.catalog.categories()
        for c in self._cats:
            self.cat_list.insert("end", c)
        self.cat_list.selection_set(0)

    def _save_cat_filters(self, cat=None):
        """把当前筛选条件记到当前分类名下，供切回该分类时恢复。"""
        cat = self.current_cat if cat is None else cat
        self.cat_filters[cat] = {
            "status": self.filter_status.get(),
            "part": self.filter_part.get(),
            "rank": self.filter_rank.get(),
        }

    def _restore_cat_filters(self, cat):
        saved = self.cat_filters.get(cat) or {}
        options = self._filter_options(cat)
        status = saved.get("status", "全部")
        part = saved.get("part", "全部")
        rank = saved.get("rank", "全部")
        self.filter_status.set(status if status in options["status"] else "全部")
        self.filter_part.set(part if part in options["part"] else "全部")
        self.filter_rank.set(rank if rank in options["rank"] else "全部")
        self._sync_filters_for_category()

    @staticmethod
    def _filter_options(cat):
        """当前分类下真正有意义的筛选项，其余选项直接隐藏。"""
        all_status = ["全部", "已精通", "未精通", "未获得"]
        arcane_ranks = ["全部", "0级", "1级", "2级", "3级", "4级", "5级"]
        relic_ranks = ["全部"] + list(RELIC_STATES)
        if cat == "全部":
            return {"status": all_status,
                    "part": ["全部", PART_PRIME_CAT, PART_NORMAL_CAT],
                    "rank": arcane_ranks}
        if cat in EQUIP_FILTER_CATS:
            return {"status": all_status, "part": ["全部"], "rank": ["全部"]}
        if cat == PART_PRIME_CAT:
            return {"status": all_status, "part": ["全部"], "rank": ["全部"]}
        if cat == PART_NORMAL_CAT:
            return {"status": ["全部", "已获得", "未获得"], "part": ["全部"], "rank": ["全部"]}
        if cat == "赋能":
            return {"status": ["全部", "已获得", "未获得"], "part": ["全部"],
                    "rank": arcane_ranks}
        if cat == "遗物":
            return {"status": ["全部", "已获得", "未获得"], "part": ["全部"],
                    "rank": relic_ranks}
        # MOD、资源、外观等分类不需要这些筛选
        return {"status": ["全部"], "part": ["全部"], "rank": ["全部"]}

    def _sync_filters_for_category(self):
        options = self._filter_options(self.current_cat)
        pairs = (
            ("status", self.filter_status, self.lbl_status, self.status_filter_box),
            ("part", self.filter_part, self.lbl_part, self.part_filter_box),
            ("rank", self.filter_rank, self.lbl_rank, self.rank_filter_box),
        )
        for key, var, label, box in pairs:
            values = options[key]
            try:
                box.configure(values=values)
                if var.get() not in values:
                    var.set("全部")
                if len(values) > 1:
                    label.grid()
                    box.grid()
                    box.configure(state="readonly")
                else:
                    label.grid_remove()
                    box.grid_remove()
            except tk.TclError:
                pass

    def _on_filter_change(self):
        self._sync_filters_for_category()
        self._save_cat_filters()
        self._schedule_refresh()

    def _on_cat_select(self, _event=None):
        sel = self.cat_list.curselection()
        if not sel:
            return
        new_cat = self._cats[sel[0]]
        if new_cat == self.current_cat:
            return
        self._save_cat_filters(self.current_cat)
        self.current_cat = new_cat
        self._restore_cat_filters(new_cat)
        self._schedule_refresh()

    def _schedule_refresh(self):
        if self._refresh_job:
            self.root.after_cancel(self._refresh_job)
        self._refresh_job = self.root.after(220, self._refresh_tree)

    def _on_part_filter(self):
        # 筛选条件按分类独立记录；不再强行切左侧分类
        self._save_cat_filters()
        self._schedule_refresh()

    def effective_status(self, item):
        """展示用状态；因果关系只有一条：母体先精通，且部件自己真的扫到过，才显示“已精通”。

        - 圣装部件：必须自己已在仓库里扫到（状态 ≥ 已获得、数量 ≥ 1），
          并且母体（圣装战甲 / 武器 / 守护等）已精通，才显示“已精通”；
          母体精通但从没扫到的部件仍然是未获得、数量 0，不会变紫。
        - 普通部件、战甲、武器本身不套用部件高亮颜色，只按自己的状态显示。
        """
        status = self.state.get_status(item["id"])
        if is_prime_part(item):
            if status >= STATUS_OWNED:
                parent = self.catalog.parent_of(item)
                if parent is not None and self.state.get_status(parent["id"]) >= STATUS_MASTERED:
                    return STATUS_MASTERED
                return min(status, STATUS_OWNED)
            return status
        if item.get("cat") == "遗物" and status == STATUS_UNKNOWN and self.state.relic_total(item["id"]):
            return STATUS_OWNED
        return status

    def quantity_text(self, item):
        """列表里的数量列：部件 / 遗物 / 赋能显示实际持有量，没识别到的显示 × 0。"""
        cat = item.get("cat")
        if cat == "部件":
            return f"× {self.state.get_quantity(item['id'])}"
        if cat == "遗物":
            return f"× {self.state.relic_total(item['id'])}"
        if cat == "赋能":
            total = self.state.get_arcane_total(item["id"])
            if not total:
                return "× 0"
            rank = self.state.get_arcane_max_rank(item["id"])
            return f"{rank}级 × {total}" if rank else f"× {total}"
        return "—"

    def _row_values(self, item):
        status = self.effective_status(item)
        return (item.get("zh") or item.get("en"), display_cat(item),
                STATUS_LABEL.get(status, "未获得"), self.quantity_text(item), item.get("mr") or 0)

    def _row_tags(self, item):
        status = self.effective_status(item)
        if is_prime_part(item) and status >= STATUS_MASTERED:
            return ("part_mastered",)
        return (f"st{status}",)

    def _refresh_tree(self):
        self._refresh_job = None
        keyword = self.search_var.get().strip()
        cat = None if self.current_cat == "全部" else self.current_cat
        items = self.catalog.search(keyword, cat)
        part_filter = self.filter_part.get()
        if cat in (PART_PRIME_CAT, PART_NORMAL_CAT):
            part_filter = "全部"  # 左侧分类已经是部件子列表时不再叠加过滤
        if part_filter == PART_PRIME_CAT:
            items = [it for it in items if is_prime_part(it)]
        elif part_filter == PART_NORMAL_CAT:
            items = [it for it in items
                     if it.get("cat") != "部件" or not is_prime_part(it)]
        status_filter = self.filter_status.get()
        if status_filter != "全部":
            def keep_status(it):
                st = self.effective_status(it)
                if status_filter == "已精通":
                    return st >= STATUS_MASTERED
                if status_filter == "未精通":
                    return st == STATUS_OWNED
                if status_filter == "已获得":
                    return st >= STATUS_OWNED
                if status_filter == "未获得":
                    return st == STATUS_UNKNOWN
                return True
            items = [it for it in items if keep_status(it)]
        # 等级筛选：赋能按 0~5 级，遗物按完整/优良/无瑕/光辉
        rank_filter = self.filter_rank.get()
        if rank_filter != "全部":
            if rank_filter in RELIC_STATES:
                items = [it for it in items
                         if it.get("cat") == "遗物"
                         and self.state.get_relic_count(it["id"], rank_filter) > 0]
            else:
                try:
                    wanted_rank = int(rank_filter.replace("级", ""))
                except ValueError:
                    wanted_rank = None
                if wanted_rank is not None:
                    items = [it for it in items
                             if it.get("cat") == "赋能"
                             and wanted_rank in self.state.get_arcane_stacks(it["id"])]
        self.tree.delete(*self.tree.get_children())
        self.rows = items
        for it in items:
            self.tree.insert("", "end", iid=it["id"], tags=self._row_tags(it),
                             values=self._row_values(it))
        self.status_var.set(f"共 {len(items)} 条")
        self.cards.set_items(items)

    def _switch_view(self):
        if self.cards.winfo_ismapped():
            self.cards.pack_forget()
            self.tree.pack(fill="both", expand=True)
        else:
            self.tree.pack_forget()
            self.cards.pack(fill="both", expand=True)
        self._refresh_tree()

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        item = self.catalog.get(sel[0])
        if item:
            self._show_detail(item)

    def _on_double(self, _event=None):
        self._mark(STATUS_MASTERED)

    def _show_detail(self, item):
        self.detail_item = item
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        raw_status = self.state.get_status(item["id"])
        status = self.effective_status(item)
        is_relic = item.get("cat") == "遗物"
        is_part = item.get("cat") == "部件"
        is_arcane = item.get("cat") == "赋能"
        relic_total = self.state.relic_total(item["id"]) if is_relic else 0
        self.detail.insert("end", f"{item.get('zh')}\n", "h1")
        self.detail.insert("end", f"{item.get('en')}　·　{display_cat(item)} / {item.get('sub')}\n", "muted")
        status_line = f"本地状态：{STATUS_LABEL.get(status)}"
        if is_prime_part(item) and status >= STATUS_MASTERED and raw_status < STATUS_MASTERED:
            parent = self.catalog.parent_of(item)
            if parent:
                status_line += f"（母体「{parent.get('zh')}」已精通）"
        if status >= STATUS_MASTERED:
            status_tag = "part_mastered" if is_prime_part(item) else "mastered"
        else:
            status_tag = {1: "warn", 0: "bad"}.get(status, "bad")
        self.detail.insert("end", status_line + "\n", status_tag)
        if is_part:
            quantity = self.state.get_quantity(item["id"])
            self.detail.insert("end", "\n本地数量（点击可修改）\n", "h2")
            start = self.detail.index("end-1c")
            self.detail.insert("end", f"× {quantity}\n", "ok" if quantity else "muted")
            end = self.detail.index("end-1c")
            qty_tag = "edit_part_qty"
            self.detail.tag_add(qty_tag, start, end)
            self.detail.tag_configure(qty_tag, underline=True)
            self.detail.tag_bind(qty_tag, "<Button-1>", lambda e, it=item: self._edit_part_quantity(it))
        if is_relic:
            self.detail.insert("end", "\n遗物状态（点击某一行可改数量）\n", "h2")
            for name in RELIC_STATES:
                count = self.state.get_relic_count(item["id"], name)
                start = self.detail.index("end-1c")
                self.detail.insert("end", f"{name}　× {count}\n", "ok" if count else "bad")
                end = self.detail.index("end-1c")
                tag = f"relic_{name}"
                self.detail.tag_add(tag, start, end)
                self.detail.tag_configure(tag, foreground="#c9a6ff")
                self.detail.tag_bind(tag, "<Button-1>", lambda e, s=name: self._edit_relic(item, s))
        if is_arcane:
            stacks = self.state.get_arcane_stacks(item["id"])
            total = sum(stacks.values())
            self.detail.insert("end", f"\n赋能持有（共 {total} 个，点击某一行可改数量）\n", "h2")
            if stacks:
                for rank in sorted(stacks, reverse=True):
                    count = stacks[rank]
                    start = self.detail.index("end-1c")
                    self.detail.insert("end", f"{rank}级　× {count}\n", "ok")
                    end = self.detail.index("end-1c")
                    tag = f"arcane_{rank}"
                    self.detail.tag_add(tag, start, end)
                    self.detail.tag_configure(tag, underline=True)
                    self.detail.tag_bind(tag, "<Button-1>",
                                         lambda e, it=item, r=rank: self._edit_arcane_rank(it, r))
            else:
                self.detail.insert("end", "尚未记录持有数量\n", "muted")
            start = self.detail.index("end-1c")
            self.detail.insert("end", "添加 / 修改等级与数量\n", "link")
            end = self.detail.index("end-1c")
            add_tag = "add_arcane"
            self.detail.tag_add(add_tag, start, end)
            self.detail.tag_configure(add_tag, underline=True, foreground="#8ec5ff")
            self.detail.tag_bind(add_tag, "<Button-1>", lambda e, it=item: self._edit_arcane_add(it))
        components = self.catalog.components_for(item)
        if components:
            # 已持有只按本地真实数量判断：数量 ≥ 1 才算持有，母体精通不算组件已持有
            held = sum(1 for part in components if self.state.get_quantity(part["id"]) > 0)
            self.detail.insert("end", f"\n合成组件（已持有 {held}/{len(components)}）\n", "h2")
            for index, part in enumerate(components):
                quantity = self.state.get_quantity(part["id"])
                # 只显示真实本地数量：0 就是 0，有数量就显示数字，不再显示“已精通/已拥有”或紫色
                tag = "ok" if quantity > 0 else "bad"
                start = self.detail.index("end-1c")
                self.detail.insert("end", f"{part.get('zh')}　{quantity}\n", tag)
                end = self.detail.index("end-1c")
                click_tag = f"comp_{index}"
                self.detail.tag_add(click_tag, start, end)
                self.detail.tag_configure(click_tag, underline=True)
                self.detail.tag_bind(click_tag, "<Button-1>",
                                     lambda e, p=part: self._show_part_drops(p))
        elif item.get("cat") in {"战甲", "主武器", "副武器", "近战武器", "守护"}:
            self.detail.insert("end", "\n合成组件\n", "h2")
            self.detail.insert("end", "公开数据中未收录独立组件，可能直接兑换或掉落成品。\n", "muted")
        if item.get("mr"):
            self.detail.insert("end", f"\n段位需求：{item['mr']}\n")
        if item.get("desc"):
            desc = re.sub(r"<[^>]+>", "", item["desc"]).strip()
            self.detail.insert("end", "\n简介\n", "h2")
            self.detail.insert("end", f"{desc}\n")
        # 获取方式只由底部固定的「获取方式」区域显示（点组件或物品后更新），
        # 详情里不再重复插入“获取方式”标题，避免两处重复且相距太远、内容看不到
        if item.get("tradable"):
            self.detail.insert("end", "\n可交易：是\n", "muted")
        if (item.get("id") or "").startswith("custom:"):
            self.detail.insert("end", "\n未收录物品\n", "h2")
            self.detail.insert("end", "国服公开数据没有这条，可手动补充简介和获取方式。\n", "muted")
            start = self.detail.index("end-1c")
            self.detail.insert("end", "编辑介绍与获取方式\n", "link")
            end = self.detail.index("end-1c")
            edit_tag = "editcustom"
            self.detail.tag_add(edit_tag, start, end)
            self.detail.tag_configure(edit_tag, underline=True, foreground="#8ec5ff")
            self.detail.tag_bind(edit_tag, "<Button-1>", lambda e, it=item: self._edit_custom(it))
        self.detail.configure(state="disabled")
        self.detail.yview_moveto(0)
        self._show_part_drops(components[0] if components else item)

    def _show_part_drops(self, part):
        """显示选中组件 / 物品的获取方式：遗物（核桃）掉落、直接掉落或获取说明。"""
        view = self.drop_view
        view.configure(state="normal")
        view.delete("1.0", "end")
        view.insert("end", f"{part.get('zh') or '获取方式'}\n", "h2")
        is_blueprint = "设计图" in (part.get("zh") or "") or "Blueprint" in (part.get("uid") or "")
        is_part = part.get("cat") == "部件"
        drops = part.get("drops") or []
        if is_part:
            status = self.effective_status(part)
            raw_status = self.state.get_status(part["id"])
            if status >= STATUS_MASTERED:
                line = "状态：已精通"
                if is_prime_part(part) and raw_status < STATUS_MASTERED:
                    parent = self.catalog.parent_of(part)
                    if parent:
                        line += f"（母体「{parent.get('zh')}」已精通）"
                view.insert("end", line + "\n",
                            "part_mastered" if is_prime_part(part) else "mastered")
            elif status >= STATUS_OWNED or self.state.get_quantity(part["id"]) > 0:
                view.insert("end", "状态：已获得\n", "h2")
            else:
                view.insert("end", "状态：未获得\n", "muted")
            quantity = self.state.get_quantity(part["id"])
            view.insert("end", f"本地数量：× {quantity}\n", "ok" if quantity else "muted")
        # 圣装部件（枪管、枪托、枪机、机体、头部神经光元、连接器等）是从虚空遗物开出来的，
        # 不能当成“已铸造的部件”；只有既不是设计图、又没有掉落数据的普通部件才是铸造获得
        if not is_blueprint and is_part and not drops and not is_prime_part(part):
            view.insert("end", "这是已铸造的部件，不通过掉落获得。\n", "muted")
            view.configure(state="disabled")
            view.yview_moveto(0)
            return
        relics = [d for d in drops if d.get("type") == "relic"]
        others = [d for d in drops if d.get("type") != "relic"]
        if others:
            view.insert("end", "直接掉落\n", "h2")
            for d in others[:8]:
                chance = d.get("chance")
                line = f"  {d.get('loc')}"
                if chance not in (None, ""):
                    line += f" · {chance}%"
                view.insert("end", line + "\n")
        if relics:
            view.insert("end", "遗物（核桃）\n", "h2")
            grouped = {}
            order = []
            for d in relics:
                loc = d.get("loc") or ""
                base = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", loc)
                state_name = loc[len(base):].strip(" ()（）") or "完整"
                if base not in grouped:
                    grouped[base] = []
                    order.append(base)
                grouped[base].append((state_name, d.get("chance")))
            for base in order[:16]:
                pieces = []
                relic = self.catalog.relic_by_name.get(base)
                for state_name, chance in grouped[base]:
                    have = self.state.get_relic_count(relic["id"], state_name) if relic else 0
                    head = f"{state_name} {chance}%" if chance not in (None, "") else state_name
                    pieces.append(f"{head}（{have}）")
                view.insert("end", f"  {base}：{' / '.join(pieces)}\n", "relic")
        if not others and not relics:
            hows = [h for h in (part.get("how") or []) if h]
            if hows:
                view.insert("end", "获取方式\n", "h2")
                for h in hows:
                    view.insert("end", f"  {h}\n")
            for line in farm_advice(part):
                if line in hows:
                    continue
                view.insert("end", f"{line}\n", "muted" if "暂无公开掉落数据" in line else "")
            if part.get("tradable"):
                view.insert("end", "该物品可交易，可在玩家市场或虚空商人处核对。\n", "muted")
        view.configure(state="disabled")
        view.yview_moveto(0)

    def _edit_relic(self, item, state_name):
        value = simpledialog.askinteger(
            "遗物数量", f"{item.get('zh')} · {state_name}\n请输入实际数量：",
            parent=self.root, initialvalue=self.state.get_relic_count(item["id"], state_name),
            minvalue=0, maxvalue=99999)
        if value is None:
            return
        self.state.set_relic_count(item["id"], state_name, value)
        if value and self.state.get_status(item["id"]) < STATUS_OWNED:
            self.state.set_status(item["id"], STATUS_OWNED)
        self._show_detail(item)
        self._refresh_tree()
        self._refresh_counts()

    def _edit_part_quantity(self, item):
        value = simpledialog.askinteger(
            "部件数量", f"{item.get('zh')}\n请输入实际持有数量（0 表示未获得）：",
            parent=self.root, initialvalue=self.state.get_quantity(item["id"]),
            minvalue=0, maxvalue=99999)
        if value is None:
            return
        self.state.set_quantity(item["id"], value)
        if value and self.state.get_status(item["id"]) < STATUS_OWNED:
            self.state.set_status(item["id"], STATUS_OWNED)
        self._show_detail(item)
        self._refresh_tree()
        self._refresh_counts()

    def _edit_arcane_rank(self, item, rank):
        """修改某个等级赋能的持有数量，填 0 表示删掉这一档。"""
        stacks = self.state.get_arcane_stacks(item["id"])
        value = simpledialog.askinteger(
            "赋能数量", f"{item.get('zh')} · {rank}级\n请输入这一档的持有数量（0 表示没有）：",
            parent=self.root, initialvalue=stacks.get(rank, 0),
            minvalue=0, maxvalue=99999)
        if value is None:
            return
        stacks[rank] = value
        self.state.set_arcane_stacks(item["id"], stacks)
        self._show_detail(item)
        self._refresh_tree()
        self._refresh_counts()

    def _edit_arcane_add(self, item):
        """手动补录一档赋能等级与数量（等级 0~5）。"""
        rank = simpledialog.askinteger(
            "赋能等级", f"{item.get('zh')}\n请输入等级（0~5，5 个点全满为 5 级）：",
            parent=self.root, initialvalue=5, minvalue=0, maxvalue=5)
        if rank is None:
            return
        stacks = self.state.get_arcane_stacks(item["id"])
        value = simpledialog.askinteger(
            "赋能数量", f"{item.get('zh')} · {rank}级\n请输入持有数量：",
            parent=self.root, initialvalue=stacks.get(rank, 1),
            minvalue=0, maxvalue=99999)
        if value is None:
            return
        stacks[rank] = value
        self.state.set_arcane_stacks(item["id"], stacks)
        self._show_detail(item)
        self._refresh_tree()
        self._refresh_counts()

    def _show_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        self.menu.tk_popup(event.x_root, event.y_root)

    def _selected_items(self):
        return [iid for iid in self.tree.selection() if iid in self.catalog.by_id]

    def _mark(self, status):
        ids = self._selected_items()
        if not ids:
            return
        self.state.bulk_set(ids, status)
        for iid in ids:
            item = self.catalog.get(iid)
            if item and self.tree.exists(iid):
                self.tree.item(iid, tags=self._row_tags(item), values=self._row_values(item))
        self._refresh_counts()
        self.status_var.set(f"已更新 {len(ids)} 条为「{STATUS_LABEL.get(status)}」")

    def _toggle_favorite(self):
        for iid in self._selected_items():
            self.state.toggle_favorite(iid)
        self.status_var.set("已更新收藏")

    def _refresh_counts(self):
        c = self.state.counts(self.catalog)
        pct = (c["mastered"] / c["total"] * 100) if c["total"] else 0
        self.counts_var.set(f"已获得 {c['owned']} / {c['total']}　已精通 {c['mastered']}（{pct:.1f}%）")

    # ---------- 识别控制 ----------
    def _bind_hotkeys(self):
        # 热键回调运行在系统热键线程，只把动作放进队列，由主线程轮询执行
        bindings = {
            self.settings.get("hotkey_toggle", "f8"): lambda: self._hotkey_queue.put("toggle"),
        }
        if self.hotkeys:
            self.hotkeys.stop()
            time.sleep(0.2)
        logutil.log(f"绑定快捷键 {list(bindings.keys())}")
        self.hotkeys = HotkeyManager(bindings, on_error=self._on_hotkey_error,
                                     on_ready=self._on_hotkey_ready)
        self.hotkeys.start()

    def _on_hotkey_error(self, failures):
        self._hotkey_queue.put(("error", failures))

    def _on_hotkey_ready(self, specs):
        self._hotkey_queue.put(("ready", specs))

    def _show_hotkey_error(self, failures):
        text = "、".join(f"{k}（{v}）" for k, v in failures)
        self.status_var.set(f"快捷键注册失败：{text}")
        messagebox.showwarning(
            "快捷键注册失败",
            f"以下快捷键无法注册：{text}\n\n可能被其他程序占用（例如截图、录屏工具），"
            "请到“识别与设置”页换一个快捷键后保存。")

    def _show_hotkey_ready(self, specs):
        self.status_var.set(f"快捷键已就绪：{'、'.join(s.upper() for s in specs)}")

    def _run_hotkey(self, action):
        logutil.log(f"执行快捷键动作 {action!r}")
        if isinstance(action, tuple):
            kind, payload = action
            if kind == "error":
                self._show_hotkey_error(payload)
            elif kind == "ready":
                self._show_hotkey_ready(payload)
            return
        if action == "toggle":
            self._toggle_scan()

    def _toggle_scan(self):
        """F8：打开 / 关闭逐行核对窗。"""
        logutil.log("切换核对窗，当前可见=" + str(self.review_visible))
        if self.review_visible:
            self._hide_review()
        else:
            self._show_review()

    def _show_review(self):
        key = self.settings.get("hotkey_toggle", "f8").upper()
        if self.review is None:
            self.review = ReviewWindow(self)
        self.review_visible = True
        self.review.show()
        self.scan_btn.configure(text=f"关闭核对窗（{key}）")
        self.root.title("● 核对中 · Warframe 图鉴收集助手")
        self.status_var.set("核对窗已打开：点“识别屏幕”框选区域，确认后写入")
        try:
            import winsound
            winsound.Beep(920, 120)
        except Exception:
            pass

    def _hide_review(self):
        key = self.settings.get("hotkey_toggle", "f8").upper()
        self.review_visible = False
        if self.review is not None:
            try:
                self.review.hide()
            except tk.TclError:
                self.review = None
        self.scan_btn.configure(text=f"开始核对（{key}）")
        self.root.title("Warframe 图鉴收集助手 · 纯截图识别")
        self.status_var.set("核对窗已关闭，再按一次可重新打开")
        try:
            import winsound
            winsound.Beep(620, 120)
        except Exception:
            pass

    def set_recognition_mode(self, mode):
        """由 F8 核对窗右上角的模式选择调用：精通模式 / 仓库模式。"""
        mode = "inventory" if mode == "inventory" else "mastery"
        if self.collect.capture_running or self.collect.session is not None:
            self.status_var.set("滚动截屏识别 / 后台识别进行中，暂不能切换识别模式")
            if self.review is not None:
                try:
                    self.review.mode_var.set(self.engine.screen_mode)
                except Exception:
                    pass
            return
        self.engine.set_screen_mode(mode)
        self.settings["recognition_mode"] = mode
        try:
            config.save_settings(self.settings)
        except Exception:
            pass
        if mode == "inventory":
            self.status_var.set("识别模式：仓库模式（部件 / 遗物 / 赋能 / 数量）")
        else:
            self.status_var.set("识别模式：精通模式（战甲 / 武器 / 守护 / 曲翼精通）")
        if self.review is not None:
            try:
                self.review.mode_var.set(mode)
            except Exception:
                pass

    def _scan_once_now(self):
        if not self.engine.is_enabled:
            self.engine.enable()
        self.status_var.set("已触发扫描…")

    def _reset_region(self):
        self.settings["capture_region"] = None
        config.save_settings(self.settings)
        self.status_var.set("已恢复为自动跟随游戏窗口")

    def _on_auto_mark(self, ids):
        self.root.after(0, lambda: self._apply_auto_mark(ids))

    def _apply_auto_mark(self, ids):
        for iid in ids:
            item = self.catalog.get(iid)
            if item and self.tree.exists(iid):
                self.tree.item(iid, tags=self._row_tags(item), values=self._row_values(item))
        self._refresh_counts()

    # ---------- 结果轮询 ----------
    def _poll(self):
        # 先预约下一轮，确保任何弹窗等待或异常都不会让 F8/主窗口恢复通道断掉；
        # 用独立标记防止弹窗 wait_window 期间重复进入结果处理。
        try:
            self.root.after(120, self._poll)
        except Exception:
            pass
        try:
            # 快捷键动作只在主线程执行，避免后台线程直接调用 Tk 导致静默失败
            while True:
                try:
                    action = self._hotkey_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._run_hotkey(action)
                except Exception as exc:
                    logutil.log_exception("快捷键动作执行失败", exc)
                    self.status_var.set(f"快捷键执行失败：{exc}")
            now = time.time()
            last_poll = getattr(self, "_last_poll_ts", 0.0)
            if last_poll and now - last_poll > 3.0:
                logutil.log(f"界面轮询停顿 {now - last_poll:.1f}s（已恢复）")
            self._last_poll_ts = now
            if getattr(self.collect, "_stop_pending", False):
                busy = getattr(self.engine, "busy", None)
                stopped = not (busy is not None and busy.is_set())
                waited = now - float(getattr(self.collect, "_stop_requested_at", 0.0) or 0.0)
                if stopped or waited >= 20.0:
                    if not stopped:
                        logutil.log(f"自动滚动：等待当前屏识别结束超过 {waited:.0f}s，强制停止")
                    self.collect.finish_deferred_stop()
            if getattr(self, "_handling_result", False):
                return
            latest = None
            accept_result = (self.engine.is_enabled
                             or bool(getattr(self.collect, "_stop_pending", False)))
            try:
                while True:
                    item = self.engine.results.get_nowait()
                    if accept_result:
                        latest = item
                    # 已停止/已禁用后残留的队列结果直接丢弃，避免停止后还弹确认框卡住界面
            except queue.Empty:
                pass
            if latest is not None:
                self._last_result = latest
                self._handling_result = True
                try:
                    self._handle_result(latest)
                except Exception as exc:
                    logutil.log_exception("处理识别结果失败", exc)
                finally:
                    self._handling_result = False
                    # 通知引擎：本屏结果已经显示到界面，可以开始计时滚动
                    self.engine.notify_displayed()
            now_enabled = self.engine.is_enabled
            # 采集被关闭时兜底收起识别浮层，任何停止路径都不会残留“识别中”
            if getattr(self, "_was_enabled", False) and not now_enabled:
                try:
                    self.overlay.hide()
                except Exception:
                    pass
            self._was_enabled = now_enabled
            if now_enabled:
                self._refresh_warning()
        except Exception as exc:
            logutil.log_exception("轮询异常", exc)

    def _handle_result(self, result):
        stop_pending = bool(getattr(self.collect, "_stop_pending", False))
        conflicts = getattr(result, "conflicts", None)
        if conflicts and (not self.engine.is_enabled or stop_pending):
            conflicts = []
            result.conflicts = []
        if conflicts:
            # 同一卡片位置出现多个识别结果：引擎已暂停滚动与识别，先让用户选择
            self.status_var.set("同一卡片位置识别出多个结果，已暂停，请确认（确认后继续）")
            try:
                chosen = ask_conflict_choices(self, conflicts)
                if chosen:
                    result.matches = list(result.matches or []) + list(chosen)
            finally:
                result.conflicts = []
                try:
                    self.engine.resolve_conflict()
                except Exception:
                    pass
        uncertain = getattr(result, "uncertain", None)
        if uncertain and (not self.engine.is_enabled or stop_pending):
            uncertain = []
            result.uncertain = []
        if uncertain:
            # 不确定的识别结果（模糊匹配/低置信度）：不擅自发配，弹窗让用户确认或跳过
            self.status_var.set("有不确定的识别结果，已暂停，请确认（确认后继续）")
            try:
                chosen = ask_uncertain_choices(self, uncertain)
                if chosen:
                    result.matches = list(result.matches or []) + list(chosen)
            finally:
                result.uncertain = []
                try:
                    self.engine.resolve_conflict()
                except Exception:
                    pass
        # 最近识别结果列表只是辅助展示，出错不能影响清单累积与浮层刷新
        try:
            self._update_recog_list(result)
        except Exception as exc:
            logutil.log(f"更新识别结果列表失败：{exc}")
        try:
            self._update_unmatched(result)
        except Exception as exc:
            logutil.log(f"更新未识别文本失败：{exc}")
        if self.engine.is_enabled or stop_pending:
            # 等待当前屏识别结束时，最后这一屏的正常结果也要进清单
            self.collect.add_results(result.matches)
            self.collect.set_lines(result.groups)
            if not stop_pending:
                self.collect.note_auto(result)
        note = result.scroll_note or ""
        if note != self._last_scroll_note:
            self._last_scroll_note = note
            if note:
                self.status_var.set(note)
        if not self.engine.is_enabled:
            return
        if result.region:
            self.overlay.attach(result.region)
        status = None
        if result.matches:
            status = (f"识别中 · {result.engine_name} · 命中 {len(result.matches)} 项 · "
                      f"{result.total_ms:.0f}ms")
        elif result.message:
            status = f"识别中 · {result.message}"
        warning = self._warning_text()
        if result.labels:
            self.overlay.render(result.labels, status_text=status, warning=warning)
        else:
            self.overlay.render([], status_text=status, warning=warning)

        if result.ok:
            self.scan_state.configure(
                text=f"最近一次：{result.total_ms:.0f}ms（截图 {result.capture_ms:.0f} / "
                     f"OCR {result.ocr_ms:.0f} / 匹配 {result.match_ms:.0f}）\n"
                     f"OCR 行数 {result.ocr_lines} · 引擎 {result.engine_name} · "
                     f"图标命中 {result.icon_hits}")
        elif result.message:
            self.scan_state.configure(text=result.message)

    def _warning_text(self):
        if not self.engine.is_enabled:
            return None
        silence = time.time() - self.engine.last_detect_at
        warn_sec = int(self.settings.get("warn_no_detect_sec", 10))
        if silence >= warn_sec:
            return f"已 {int(silence)} 秒未识别到图鉴条目，建议按快捷键关闭识别"
        return None

    def _refresh_warning(self):
        result = self._last_result
        if not self.engine.is_enabled:
            return
        warning = self._warning_text()
        if warning:
            labels = result.labels if result and result.matches else []
            self.overlay.render(labels, status_text="识别中", warning=warning)

    def _update_recog_list(self, result):
        children = self.recog_tree.get_children()
        if not result.matches:
            return
        self.recog_tree.delete(*children)
        for m in result.matches[:60]:
            if isinstance(m, dict):
                item = m["item"]
                # 同一赋能可能在不同等级各有一张卡，列表里只显示一行，避免重复 id 报错
                if self.recog_tree.exists(item["id"]):
                    continue
                status_text = {"mastered": "已精通", "unranked": "未精通", "owned": "已获得"}.get(
                    m.get("status"), "未确定")
                if item.get("cat") == "部件" and m.get("quantity"):
                    status_text = f"已获得 × {m['quantity']}"
                elif item.get("cat") == "赋能":
                    rank = m.get("arcane_rank")
                    qty = m.get("quantity")
                    parts = []
                    if rank is not None:
                        parts.append(f"{rank}级")
                    if qty:
                        parts.append(f"× {qty}")
                    if parts:
                        status_text = "已获得 " + " ".join(parts)
                self.recog_tree.insert("", "end", iid=item["id"],
                                       values=(item.get("zh"), item.get("cat"), status_text, m.get("via", "")))
                continue
            if self.recog_tree.exists(m.item["id"]):
                continue
            status = self.state.get_status(m.item["id"])
            self.recog_tree.insert("", "end", iid=m.item["id"],
                                   values=(m.item.get("zh"), m.item.get("cat"),
                                           STATUS_LABEL.get(status), m.method))

    def _update_unmatched(self, result):
        self.unmatched_list.delete(0, "end")
        self._unmatched_texts = []
        for line in (result.unmatched or [])[:40]:
            text = (line.get("text") or "").strip()
            if len(text) < 2:
                continue
            self._unmatched_texts.append(text)
            self.unmatched_list.insert("end", text)

    def _bind_unmatched(self):
        sel = self.unmatched_list.curselection()
        if not sel:
            self.status_var.set("请先在“未识别文本”里选中一行")
            return
        text = self._unmatched_texts[sel[0]]
        BindDialog(self.root, self.catalog, text, self._on_bound)

    def _on_bound(self, cn_text, item_id):
        self.engine.matcher.localizer.save_user_alias(cn_text, item_id)
        item = self.catalog.get(item_id)
        self.status_var.set(f"已绑定「{cn_text}」→「{item.get('zh') if item else item_id}」，下次识别生效")

    def _on_recog_select(self, _event=None):
        sel = self.recog_tree.selection()
        if sel:
            item = self.catalog.get(sel[0])
            if item:
                self._show_detail(item)

    def _mark_recog(self, status):
        ids = [iid for iid in self.recog_tree.selection() if iid in self.catalog.by_id]
        if not ids:
            self.status_var.set("请先在识别结果里选择条目")
            return
        self.state.bulk_set(ids, status)
        self._refresh_counts()
        if self._last_result:
            self._update_recog_list(self._last_result)
        self.status_var.set(f"已标记 {len(ids)} 项为「{STATUS_LABEL.get(status)}」")

    # ---------- 设置与数据 ----------
    def _save_settings(self):
        try:
            self.settings["hotkey_toggle"] = self.var_toggle.get().strip().lower() or "f8"
            self.settings["hotkey_calibrate"] = self.var_calib.get().strip().lower() or "f9"
            self.settings["scan_interval_ms"] = max(300, int(self.var_interval.get()))
            self.settings["warn_no_detect_sec"] = max(3, int(self.var_warn.get()))
            self.settings["ocr_scale"] = max(0.5, min(2.0, float(self.var_scale.get())))
            self.settings["overlay_font_size"] = max(9, min(28, int(self.var_font.get())))
            self.settings["icon_match_enabled"] = bool(self.var_icon.get())
            self.settings["icon_auto_mark"] = bool(self.var_automark.get())
            self.settings["icon_threshold"] = max(0.5, min(0.95, float(self.var_threshold.get())))
            if self.var_full_window.get():
                self.settings["scan_region_ratio"] = None
            else:
                raw = self.var_ratio.get().strip()
                if raw:
                    parts = [float(x) for x in raw.replace("，", ",").split(",")]
                    if len(parts) != 4:
                        raise ValueError("识别区域需要 4 个数字")
                    self.settings["scan_region_ratio"] = parts
        except Exception as exc:
            messagebox.showerror("设置无效", f"请检查输入：{exc}")
            return
        config.save_settings(self.settings)
        capture.set_hide_from_capture(bool(self.settings.get("window_hide_from_capture", False)))
        self.engine.reload_matcher()
        self._bind_hotkeys()
        self.status_var.set("设置已保存")

    def _open_cloud_dialog(self):
        CloudModelDialog(self.root, self.settings, on_saved=self._on_cloud_saved)

    def _on_cloud_saved(self):
        if self.settings.get("cloud_enabled"):
            self.status_var.set("在线模型已启用：「滚动截屏识别」将整屏交给在线模型")
        else:
            self.status_var.set("在线模型已关闭：「滚动截屏识别」只保存截图，可手动发给千问后导入")
        try:
            self.collect.var_cloud_on.set(bool(self.settings.get("cloud_enabled")))
            self.collect._refresh_cloud_row()
        except Exception:
            pass

    def _on_account_change(self, _event=None):
        self.state.switch_account(self.account_var.get())
        self._refresh_tree()
        self._refresh_counts()

    def _new_account(self):
        name = simpledialog.askstring("新建账号", "给这个本地图鉴档案起个名字：", parent=self.root)
        if not name:
            return
        if self.state.create_account(name.strip()):
            self.account_box.configure(values=self.state.accounts())
            self.account_var.set(self.state.current)
            self._refresh_tree()
            self._refresh_counts()
            self.status_var.set(f"已创建本地档案「{name}」")
        else:
            messagebox.showinfo("已存在", "同名档案已存在")

    def _export_state(self):
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")],
                                            initialfile=f"warframe-atlas-{self.state.current}.json")
        if not path:
            return
        self.state.export_to(path)
        self.status_var.set(f"已导出到 {path}")

    def _import_state(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            n = self.state.import_from(path)
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc))
            return
        self._refresh_tree()
        self._refresh_counts()
        self.account_var.set(self.state.current)
        self.status_var.set(f"已导入 {n} 个档案")

    def _update_catalog(self):
        if self._updating:
            return
        self._updating = True
        self.status_var.set("正在检查公开数据源…")

        def worker():
            try:
                info = updater.check()
                if not info["newer"]:
                    self.root.after(0, lambda: self._finish_update(f"已是最新数据（{info['local']}）"))
                    return
                self.root.after(0, lambda: self.status_var.set(
                    f"发现新数据 {info['latest']}，开始下载…"))
                updater.download_and_rebuild(
                    info["tarball"],
                    progress=lambda p, msg: self.root.after(0, lambda: self.status_var.set(msg)))
                self.root.after(0, lambda: self._finish_update(
                    f"图鉴已更新到 {updater.local_version()}，请重启程序以载入新数据"))
            except Exception as exc:
                self.root.after(0, lambda: self._finish_update(f"更新失败：{exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_update(self, message):
        self._updating = False
        self.status_var.set(message)

    # ---------- 关闭 ----------
    def _on_close(self):
        try:
            self.engine.shutdown()
            if self.hotkeys:
                self.hotkeys.stop()
            self.overlay.destroy()
        finally:
            self.root.destroy()


class BindDialog:
    """把一行识别不出来的文本，手动绑定到图鉴条目。"""

    def __init__(self, root, catalog, cn_text, on_bound):
        self.catalog = catalog
        self.cn_text = cn_text
        self.on_bound = on_bound
        self.win = tk.Toplevel(root)
        capture.exclude_from_capture(self.win)
        self.win.title("绑定识别文本")
        self.win.configure(bg=BG)
        self.win.geometry("520x520")
        self.win.transient(root)

        tk.Label(self.win, text=f"截图里的文字：{cn_text}", bg=BG, fg=FG,
                 font=FONT_BOLD, wraplength=480, justify="left").pack(anchor="w", padx=16, pady=(16, 8))
        tk.Label(self.win, text="选择它对应的图鉴条目（可搜索）：", bg=BG, fg=SUB,
                 font=FONT_SMALL).pack(anchor="w", padx=16)

        self.var = tk.StringVar()
        entry = ttk.Entry(self.win, textvariable=self.var, font=FONT)
        entry.pack(fill="x", padx=16, pady=6)
        self.var.trace_add("write", lambda *_: self.refresh())

        self.listbox = tk.Listbox(self.win, bg=PANEL_2, fg=FG, bd=0, highlightthickness=0,
                                  font=FONT, selectbackground=SELECT_BG)
        self.listbox.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.listbox.bind("<Double-1>", lambda e: self.confirm())

        bar = tk.Frame(self.win, bg=BG)
        bar.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(bar, text="确定绑定", style="Accent.TButton", command=self.confirm).pack(side="left")
        ttk.Button(bar, text="取消", command=self.win.destroy).pack(side="left", padx=8)
        self.refresh()

    def refresh(self):
        keyword = self.var.get().strip()
        items = self.catalog.search(keyword)[:120]
        self.items = items
        self.listbox.delete(0, "end")
        for it in items:
            self.listbox.insert("end", f"{it.get('zh')}　[{it.get('cat')}]")

    def confirm(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        item = self.items[sel[0]]
        self.on_bound(self.cn_text, item["id"])
        self.win.destroy()


class CloudModelDialog:
    """在线模型设置：用户自带 Key，直连厂商，Key 只保存在本机。"""

    PRESETS = (
        ("DeepSeek 官方（deepseek-flash，支持图片）", "https://api.deepseek.com", "deepseek-flash"),
        ("智谱 GLM-4V（有免费档）", "https://open.bigmodel.cn/api/paas/v4", "glm-4v-flash"),
        ("阿里云百炼 通义（qwen-vl-ocr）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-vl-ocr"),
        ("火山方舟 豆包（模型填接入点 ID）", "https://ark.cn-beijing.volces.com/api/v3", ""),
        ("自定义", "", ""),
    )

    def __init__(self, root, settings, on_saved=None):
        self.settings = settings
        self.on_saved = on_saved
        self.win = tk.Toplevel(root)
        capture.exclude_from_capture(self.win)
        self.win.title("在线模型设置")
        self.win.configure(bg=BG)
        self.win.geometry("640x600")
        self.win.transient(root)

        tk.Label(self.win, text="在线模型（可选）", bg=BG, fg=FG,
                 font=FONT_BOLD).pack(anchor="w", padx=20, pady=(18, 4))
        tk.Label(self.win,
                 text="只用于「滚动截屏识别」的后台识别：勾选启用后，每屏截图整张发给这家服务商认字，"
                      "本地模型不再参与认字。Key 只保存在本机 userdata/settings.json，"
                      "不经过任何中转服务器；免费额度以厂商控制台为准。",
                 bg=BG, fg=SUB, font=FONT_SMALL, wraplength=590,
                 justify="left").pack(anchor="w", padx=20)

        preset_row = tk.Frame(self.win, bg=BG)
        preset_row.pack(fill="x", padx=20, pady=(12, 0))
        tk.Label(preset_row, text="快速填入", bg=BG, fg=FG, font=FONT,
                 width=12, anchor="w").pack(side="left")
        self.var_preset = tk.StringVar(value=self.PRESETS[0][0])
        box = ttk.Combobox(preset_row, textvariable=self.var_preset, state="readonly",
                           values=[item[0] for item in self.PRESETS], width=34)
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda _e: self._apply_preset())

        form = tk.Frame(self.win, bg=BG)
        form.pack(fill="x", padx=20, pady=(10, 0))

        def add_entry(label, var, show=None):
            line = tk.Frame(form, bg=BG)
            line.pack(fill="x", pady=4)
            tk.Label(line, text=label, bg=BG, fg=FG, font=FONT,
                     width=12, anchor="w").pack(side="left")
            entry = ttk.Entry(line, textvariable=var, width=52, show=show)
            entry.pack(side="left")
            return entry

        self.var_base = tk.StringVar(value=settings.get("cloud_base_url", ""))
        self.var_model = tk.StringVar(value=settings.get("cloud_model", ""))
        self.var_key = tk.StringVar(value=settings.get("cloud_api_key", ""))
        add_entry("服务地址", self.var_base)
        add_entry("模型名", self.var_model)
        self.key_entry = add_entry("API Key", self.var_key, show="*")

        self.var_show_key = tk.BooleanVar(value=False)
        ttk.Checkbutton(form, text="显示 Key", variable=self.var_show_key,
                        command=self._toggle_key).pack(anchor="w", padx=(96, 0))

        self.var_enabled = tk.BooleanVar(value=bool(settings.get("cloud_enabled", False)))
        ttk.Checkbutton(self.win, text="启用在线模型（用于「滚动截屏识别」的后台识别）",
                        variable=self.var_enabled).pack(anchor="w", padx=20, pady=(12, 0))
        tk.Label(self.win, text="前端实时识别 / 自动滚动识别仍然用本地模型，不受这里影响。",
                 bg=BG, fg=SUB, font=FONT_SMALL).pack(anchor="w", padx=20, pady=(2, 0))

        self.status = tk.Label(self.win, text="", bg=BG, fg=SUB, font=FONT_SMALL,
                               wraplength=590, justify="left")
        self.status.pack(anchor="w", padx=20, pady=(10, 0))

        bar = tk.Frame(self.win, bg=BG)
        bar.pack(fill="x", padx=20, pady=(14, 16))
        ttk.Button(bar, text="测试连接", command=self._test).pack(side="left")
        ttk.Button(bar, text="保存", style="Accent.TButton",
                   command=self._save).pack(side="left", padx=8)
        ttk.Button(bar, text="取消", command=self.win.destroy).pack(side="left")

    # ---------- 交互 ----------
    def _toggle_key(self):
        self.key_entry.configure(show="" if self.var_show_key.get() else "*")

    def _apply_preset(self):
        for name, url, model in self.PRESETS:
            if name == self.var_preset.get():
                if url:
                    self.var_base.set(url)
                if model:
                    self.var_model.set(model)
                return

    def _collect(self):
        payload = dict(self.settings)
        payload.update({
            "cloud_enabled": bool(self.var_enabled.get()),
            "cloud_base_url": self.var_base.get().strip(),
            "cloud_model": self.var_model.get().strip(),
            "cloud_api_key": self.var_key.get().strip(),
        })
        return payload

    def _test(self):
        payload = self._collect()
        self.status.configure(text="正在测试…", fg=SUB)

        def worker():
            from .ocr_cloud import CloudOcr
            ok, message = CloudOcr(payload).probe()
            try:
                self.win.after(0, lambda: self.status.configure(
                    text=message, fg=ACCENT if ok else "#c0392b"))
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _save(self):
        payload = self._collect()
        if payload["cloud_enabled"] and not (
                payload["cloud_base_url"] and payload["cloud_model"] and payload["cloud_api_key"]):
            messagebox.showwarning("还没填完", "启用在线模型前，请先填好服务地址、模型名和 API Key。",
                                   parent=self.win)
            return
        self.settings.update(payload)
        config.save_settings(self.settings)
        if self.on_saved:
            self.on_saved()
        self.win.destroy()
