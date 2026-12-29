"""精通采集面板：扫描配备界面 → 列出建议状态 → 用户确认后写入本地。

只有用户点击“确认写入图鉴”才会修改状态，扫描本身不写任何数据。
"""

import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import capture, config
from .mastery_scan import (MASTERABLE_CATS, dedupe_card_grid, parse, parse_inventory,
                           sort_screen_rows, split_card_grid, split_uncertain)
from .state import STATUS_LABEL, STATUS_MASTERED, STATUS_OWNED, STATUS_UNKNOWN

BG = "#f4f0e8"
PANEL = "#fffdf8"
PANEL_2 = "#efe7d8"
BORDER = "#e3d9c6"
FG = "#2b2b33"
SUB = "#8a8272"
FONT = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)

STATUS_CYCLE = [STATUS_MASTERED, STATUS_OWNED, STATUS_UNKNOWN]
PART_STATUS_CYCLE = [STATUS_MASTERED, STATUS_OWNED, STATUS_UNKNOWN]


def ask_conflict_choices(app, conflicts):
    """同一卡片位置识别出多个不同物品时，弹窗让用户逐个选择正确的那一个。

    仓库 / 精通模式同格出现多个识别结果时调用；等待用户确认（或关闭按默认）
    后返回每个冲突选中的 row 列表。自动滚动 / 识别会在此之前暂停。
    """
    if not conflicts:
        return []
    defaults = [c.get("default") or (c.get("candidates") or [None])[0] for c in conflicts]
    parent = getattr(app, "root", None) or app
    try:
        win = tk.Toplevel(parent)
    except Exception:
        return [d for d in defaults if d is not None]
    win.title("同一卡片位置识别出多个结果，请确认")
    win.configure(bg=BG)
    try:
        win.attributes("-topmost", True)
    except tk.TclError:
        pass
    try:
        capture.exclude_from_capture(win)
    except Exception:
        pass
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()
    width = max(480, min(780, int(screen_w * 0.42)))
    height = max(260, min(int(screen_h * 0.7), 150 + 96 * len(conflicts)))
    win.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(30, (screen_h - height) // 3)}")
    win.minsize(440, 230)
    tk.Label(win, text="同一张卡片位置识别出了多个物品，请选择正确的那一个：\n"
                       "（自动滚动和识别已暂停，确认后继续）",
             bg=BG, fg=FG, font=FONT_SMALL, justify="left").pack(anchor="w", padx=14, pady=(12, 6))
    body = tk.Frame(win, bg=BG)
    body.pack(fill="both", expand=True, padx=14, pady=(0, 6))
    states = []
    for i, conflict in enumerate(conflicts):
        box = tk.LabelFrame(body, text=f"卡片 {i + 1}（同一格多个结果）", bg=BG, fg=SUB,
                            font=FONT_SMALL, bd=1, relief="groove")
        box.pack(fill="x", pady=4)
        cands = list(conflict.get("candidates") or [])
        default = conflict.get("default") or (cands[0] if cands else None)
        var = tk.StringVar(value=str(id(default)) if default is not None else "")
        states.append((conflict, var))
        for cand in cands:
            item = cand.get("item") or {}
            name = item.get("zh") or item.get("en") or "未知"
            cat = item.get("cat") or ""
            is_bp = ("设计图" in name) or ("Blueprint" in (item.get("uid") or ""))
            label = f"{name}（{cat}{' · 设计图' if is_bp else ''}）"
            tk.Radiobutton(box, text=label, value=str(id(cand)), variable=var, bg=BG, fg=FG,
                           selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                           font=FONT_SMALL, anchor="w").pack(fill="x", padx=8, pady=2)
    picked = []

    def finish(use_default=False):
        picked.clear()
        for conflict, var in states:
            cands = list(conflict.get("candidates") or [])
            chosen = conflict.get("default") or (cands[0] if cands else None)
            if not use_default and var.get():
                for cand in cands:
                    if str(id(cand)) == var.get():
                        chosen = cand
                        break
            if chosen is not None:
                picked.append(chosen)
        try:
            win.destroy()
        except tk.TclError:
            pass

    footer = tk.Frame(win, bg=BG)
    footer.pack(fill="x", padx=14, pady=(0, 10))
    ttk.Button(footer, text="确认选择，继续", style="Accent.TButton",
               command=lambda: finish(False)).pack(side="right")
    tk.Label(footer, text="直接关闭窗口则按默认选择（设计图优先）继续", bg=BG, fg=SUB,
             font=FONT_SMALL).pack(side="left")
    win.protocol("WM_DELETE_WINDOW", lambda: finish(True))
    try:
        win.lift()
        win.focus_force()
    except tk.TclError:
        pass
    win.wait_window()
    if len(picked) != len(conflicts):
        return [d for d in defaults if d is not None]
    return picked


def ask_uncertain_choices(app, uncertain):
    """不确定的识别结果（模糊匹配 / 低置信度）弹窗让用户确认、改选或跳过，不擅自发配。"""
    if not uncertain:
        return []
    parent = getattr(app, "root", None) or app
    matcher = getattr(getattr(app, "engine", None), "matcher", None)
    try:
        win = tk.Toplevel(parent)
    except Exception:
        return []
    win.title("有不确定的识别结果，请确认")
    win.configure(bg=BG)
    try:
        win.attributes("-topmost", True)
    except tk.TclError:
        pass
    try:
        capture.exclude_from_capture(win)
    except Exception:
        pass
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()
    width = max(520, min(840, int(screen_w * 0.46)))
    height = max(300, min(int(screen_h * 0.74), 170 + 120 * len(uncertain)))
    win.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(30, (screen_h - height) // 3)}")
    win.minsize(480, 250)
    tk.Label(win, text="以下结果识别把握不大（模糊匹配 / 低置信度），请确认或改选：\n"
                       "（自动滚动和识别已暂停，确认后继续；选「跳过」则本次不记录）",
             bg=BG, fg=FG, font=FONT_SMALL, justify="left").pack(anchor="w", padx=14, pady=(12, 6))
    body_wrap = tk.Frame(win, bg=BG)
    body_wrap.pack(fill="both", expand=True, padx=14, pady=(0, 6))
    canvas = tk.Canvas(body_wrap, bg=BG, highlightthickness=0)
    sb = ttk.Scrollbar(body_wrap, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, bg=BG)
    inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=inner, anchor="nw")
    canvas.configure(yscrollcommand=sb.set)
    canvas.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    canvas.bind("<MouseWheel>",
                lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
    states = []
    for i, row in enumerate(uncertain):
        card = tk.LabelFrame(inner, text=f"第 {i + 1} 条", bg=BG, fg=SUB, font=FONT_SMALL,
                             bd=1, relief="groove")
        card.pack(fill="x", pady=4)
        raw_text = (row.get("text") or (row.get("item") or {}).get("zh") or "").strip()
        tk.Label(card, text=f"OCR 原文：{raw_text}", bg=BG, fg=SUB, font=FONT_SMALL,
                 anchor="w").pack(fill="x", padx=8, pady=(2, 2))
        candidates = []
        seen = set()
        base_item = row.get("item")
        if base_item is not None:
            candidates.append(base_item)
            seen.add(base_item.get("id"))
        if matcher is not None:
            try:
                for it, _ratio in matcher.candidates(raw_text, accept=None, limit=6):
                    if it.get("id") in seen:
                        continue
                    seen.add(it.get("id"))
                    candidates.append(it)
            except Exception:
                pass
        for it in (row.get("extra_candidates") or []):
            if it.get("id") in seen:
                continue
            seen.add(it.get("id"))
            candidates.append(it)
        var = tk.StringVar(value=str(id(candidates[0])) if candidates else "skip")
        states.append((row, var, candidates))
        for it in candidates[:6]:
            name = it.get("zh") or it.get("en") or "未知"
            cat = it.get("cat") or ""
            is_bp = ("设计图" in name) or ("Blueprint" in (it.get("uid") or ""))
            tk.Radiobutton(card, text=f"{name}（{cat}{' · 设计图' if is_bp else ''}）",
                           value=str(id(it)), variable=var, bg=BG, fg=FG, selectcolor=PANEL,
                           activebackground=BG, activeforeground=FG, font=FONT_SMALL,
                           anchor="w").pack(fill="x", padx=8, pady=1)
        tk.Radiobutton(card, text="跳过（本次不记录这条）", value="skip", variable=var,
                       bg=BG, fg=SUB, selectcolor=PANEL, activebackground=BG,
                       activeforeground=SUB, font=FONT_SMALL, anchor="w").pack(fill="x", padx=8, pady=1)
    picked = []

    def finish(skip_all=False):
        picked.clear()
        for row, var, candidates in states:
            if skip_all or var.get() == "skip":
                continue
            chosen = None
            for it in candidates:
                if str(id(it)) == var.get():
                    chosen = it
                    break
            if chosen is None:
                continue
            new_row = dict(row)
            new_row["item"] = chosen
            new_row["name"] = chosen.get("zh")
            new_row["match_method"] = "用户确认"
            new_row["match_score"] = 1.0
            picked.append(new_row)
        try:
            win.destroy()
        except tk.TclError:
            pass

    footer = tk.Frame(win, bg=BG)
    footer.pack(fill="x", padx=14, pady=(0, 10))
    ttk.Button(footer, text="确认并继续", style="Accent.TButton",
               command=lambda: finish(False)).pack(side="right")
    ttk.Button(footer, text="全部跳过", command=lambda: finish(True)).pack(side="right", padx=(0, 8))
    tk.Label(footer, text="直接关闭窗口 = 全部跳过（不记录）", bg=BG, fg=SUB,
             font=FONT_SMALL).pack(side="left")
    win.protocol("WM_DELETE_WINDOW", lambda: finish(True))
    try:
        win.lift()
        win.focus_force()
    except tk.TclError:
        pass
    win.wait_window()
    return picked


class CollectPanel:
    def __init__(self, parent, app):
        self.app = app
        self.frame = tk.Frame(parent, bg=BG)
        self.pending = {}
        self.scanning = False
        self.auto_running = False
        # 新功能「滚动截屏识别」是否进行中，以及当前后台会话（没有时为空）
        self.capture_running = False
        self.session = None
        self.lines = []
        self.line_index = 0
        self.line_only = None
        # 这一轮是不是“自动滚到底”的整轮扫描：只有整轮扫描才按仓库快照覆盖（没扫到就是没有了）
        self.full_scan = False
        # 本轮实际扫到过的物品 id / 分类，以及用户手动从清单删掉的 id（删掉的本轮不再动）
        self._scan_seen_ids = set()
        self._scan_seen_cats = set()
        self._deleted_ids = set()
        self._build()

    def _build(self):
        top = tk.Frame(self.frame, bg=BG)
        top.pack(fill="x", pady=(12, 6), padx=16)
        tk.Label(top, text="战甲 / 武器 / 部件采集", bg=BG, fg=FG,
                 font=("Microsoft YaHei UI", 13, "bold")).pack(side="left")
        tk.Label(top, text="配备页采集精通，仓库 / 出售页采集部件和数量；滚动界面自动累积，确认后才写入图鉴。",
                 bg=BG, fg=SUB, font=FONT_SMALL).pack(side="left", padx=16)

        bar = tk.Frame(self.frame, bg=BG)
        bar.pack(fill="x", padx=16, pady=(0, 8))
        self.scan_btn = ttk.Button(bar, text="手动补扫一屏", style="Accent.TButton",
                                   command=self.scan)
        self.scan_btn.pack(side="left")
        self.auto_btn = ttk.Button(bar, text=self._auto_text(False), command=self.toggle_auto)
        ttk.Button(bar, text="战甲/武器全设已精通", command=self._all_mastered).pack(side="left", padx=8)
        ttk.Button(bar, text="修改部件数量", command=self._edit_quantity).pack(side="left")
        ttk.Button(bar, text="移除选中", command=self._remove_selected).pack(side="left", padx=8)
        ttk.Button(bar, text="框选识别（手动）", style="Accent.TButton",
                   command=self.app.open_region_picker).pack(side="left", padx=8)
        ttk.Button(bar, text="逐行核对窗", command=self.app.toggle_float_bar).pack(side="left", padx=8)
        ttk.Button(bar, text="清空清单", command=self._clear).pack(side="left")
        self.confirm_btn = ttk.Button(bar, text="确认写入图鉴", style="Accent.TButton",
                                      command=self._confirm)
        self.confirm_btn.pack(side="right")

        line_bar = tk.Frame(self.frame, bg=BG)
        self.line_only = tk.BooleanVar(value=True)
        ttk.Checkbutton(line_bar, text="逐行核对", variable=self.line_only,
                        command=self._refresh).pack(side="left")
        ttk.Button(line_bar, text="◀ 上一行", command=self._prev_line).pack(side="left", padx=(12, 4))
        ttk.Button(line_bar, text="✓ 确认本行，下一行 ▶",
                   command=self._next_line).pack(side="left")
        self.line_label = tk.Label(line_bar, text="", bg=BG, fg=SUB, font=FONT_SMALL)
        self.line_label.pack(side="left", padx=12)

        cols = ("name", "cat", "quantity", "status")
        self.tree = ttk.Treeview(self.frame, columns=cols, show="headings", selectmode="extended")
        for key, text, width in (("name", "物品", 320), ("cat", "分类", 110),
                                 ("quantity", "数量", 90), ("status", "状态（双击可改）", 180)):
            self.tree.heading(key, text=text)
            self.tree.column(key, width=width, anchor="w" if key == "name" else "center")
        self.tree.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.tree.tag_configure("mastered", foreground="#3e8f5f")
        self.tree.tag_configure("owned", foreground="#b08a3c")
        self.tree.tag_configure("unknown", foreground="#9a9186")
        self.tree.bind("<Double-1>", self._cycle_status)
        self.tree.bind("<space>", self._cycle_status)

        self.status = tk.Label(self.frame, text="清单为空。扫描后请核对状态，再点右上角“确认写入图鉴”。",
                               bg=BG, fg=SUB, font=FONT_SMALL)
        self.status.pack(anchor="w", padx=16, pady=(0, 12))

    # ---------- 采集生命周期（由快捷键驱动） ----------
    def begin(self):
        self.status.configure(text="采集中…在游戏里滚动界面，被标出的物品会自动进入清单；再按一次快捷键结束采集")

    def add_results(self, results):
        """实时结果持续累积；精通不降级，部件数量保留本次采集中的较大读数。"""
        added = 0
        changed = False
        # 模式隔离：仓库模式只接收部件/遗物/赋能，精通模式只接收战甲/武器等装备
        mode = getattr(self.app.engine, "screen_mode", "mastery")
        allowed_cats = ({"部件", "遗物", "赋能"} if mode == "inventory"
                        else set(MASTERABLE_CATS))
        # 一个卡片区块只留一条结果（防 OCR 把同一张卡拆成两条）；再按截图顺序进入清单
        for r in sort_screen_rows(dedupe_card_grid(list(results or []))):
            if not isinstance(r, dict):
                continue
            item = r["item"]
            if (item.get("cat") or "") not in allowed_cats:
                continue
            self._scan_seen_ids.add(item["id"])
            self._scan_seen_cats.add(item.get("cat") or "")
            is_part = item.get("cat") == "部件"
            is_arcane = item.get("cat") == "赋能"
            is_relic = item.get("cat") == "遗物"
            status = STATUS_OWNED
            if r.get("status") == "hidden":
                # 暗卡确实识别到了，先记成“未获得”，由用户在核对时改，不直接丢弃
                status = STATUS_UNKNOWN
            elif r.get("status") == "mastered" and not is_part:
                # 部件本身不写“已精通”：只有母体精通后，界面才把圣装部件显示为已精通
                status = STATUS_MASTERED
            # 部件（普通 / 圣装）、遗物、赋能都要记数量：扫到一次至少是 1，绝不写 0
            item_cat = item.get("cat") or ""
            track_quantity = item_cat in ("部件", "遗物", "赋能")
            quantity = max(1, int(r.get("quantity") or 1)) if track_quantity else 0
            arcane_stacks = {}
            arcane_rank = None
            if is_arcane:
                rank = r.get("arcane_rank")
                if isinstance(rank, int) or (isinstance(rank, str) and rank.isdigit()):
                    arcane_rank = max(0, min(5, int(rank)))
                    arcane_stacks = {arcane_rank: quantity}
            relic_state = (r.get("relic_state") or "完整") if is_relic else ""
            relic_stacks = {relic_state: quantity} if is_relic else {}
            old = self.pending.get(item["id"])
            if old:
                if is_arcane or is_relic:
                    key = "arcane_stacks" if is_arcane else "relic_stacks"
                    old_stacks = dict(old.get(key) or {})
                    old_quantity = old.get("quantity", 0)
                    if is_arcane:
                        if arcane_rank is not None:
                            if not old_stacks:
                                old_stacks = {arcane_rank: quantity}
                            else:
                                old_stacks[arcane_rank] = max(old_stacks.get(arcane_rank, 0), quantity)
                    else:
                        old_stacks[relic_state] = max(old_stacks.get(relic_state, 0), quantity)
                    new_quantity = max(old_quantity, quantity)
                    if old_stacks == (old.get(key) or {}) and new_quantity == old_quantity:
                        continue
                    old.update(status=max(old["status"], status), quantity=new_quantity,
                               via=r.get("via", ""))
                    old[key] = old_stacks
                    changed = True
                    continue
                if is_part and old.get("status") != STATUS_UNKNOWN and old.get("quantity", 1) >= quantity:
                    continue
                if not is_part and old["status"] == STATUS_MASTERED:
                    continue
            if old is None:
                added += 1
            else:
                # 同一物品多次扫到：数量只增不减，状态不倒退
                quantity = max(int(old.get("quantity") or 0), quantity)
                status = max(old["status"], status)
            row = {"item": item, "status": status, "quantity": quantity,
                   "via": r.get("via", "")}
            if is_arcane:
                row["arcane_stacks"] = arcane_stacks
            if is_relic:
                row["relic_stacks"] = relic_stacks
            self.pending[item["id"]] = row
            changed = True
        if changed:
            self._refresh()
        return added

    def finish(self):
        self._refresh()
        self.status.configure(
            text=f"采集结束，共 {len(self.pending)} 项。请核对（双击可改状态），确认无误后点“确认写入图鉴”。")

    def prune_inventory_snapshot(self):
        """仓库模式快照：整轮滚到底后，本次没扫到的部件 / 遗物 / 赋能一律清空。

        仓库里的东西可以变少（卖掉、用掉），所以整轮扫描里没再出现的条目
        就是没有了：状态回到未获得、数量清零。中途停止的扫描只做合并、不删除；
        只清空本轮确实扫到过的分类，避免只扫遗物时把部件 / 赋能误清。
        """
        if getattr(self.app.engine, "screen_mode", "mastery") != "inventory":
            return 0
        if not self.full_scan:
            return 0
        state = self.app.state
        keep = set(self._scan_seen_ids) | set(self._deleted_ids)
        quantities = state.account.setdefault("quantities", {})
        arcanes = state.account.setdefault("arcanes", {})
        dropped = 0
        for cat in ("部件", "遗物", "赋能"):
            if cat not in self._scan_seen_cats:
                continue
            for item in self.app.catalog.by_cat.get(cat, []):
                item_id = item["id"]
                if item_id in keep:
                    continue
                relic_keys = [k for k in quantities if k.startswith(item_id + "|")]
                if (state.get_status(item_id) != STATUS_UNKNOWN or item_id in quantities
                        or item_id in arcanes or relic_keys):
                    state.set_status(item_id, STATUS_UNKNOWN, save=False)
                    for key in relic_keys:
                        quantities.pop(key, None)
                    dropped += 1
        return dropped

    # ---------- 扫描 ----------
    def scan(self):
        if self.auto_running or self.capture_running or self.session is not None:
            self.status.configure(text="自动滚动 / 滚动截屏识别进行中，请先停止后再手动补扫")
            return
        if self.scanning:
            return
        self.scanning = True
        self.full_scan = False
        self._scan_seen_ids = set()
        self._scan_seen_cats = set()
        self._deleted_ids = set()
        self.scan_btn.configure(text="扫描中…")
        self.status.configure(text="正在截图识别…")

        def work():
            try:
                region, _ = capture.target_region(self.app.settings)
                if not region:
                    self.app.root.after(0, lambda: self._done([], "未找到游戏窗口，请先切到游戏"))
                    return
                image = capture.grab(region)
                ratio = self.app.settings.get("mastery_region_ratio")
                if ratio:
                    ratio = list(ratio)
                    ratio[1] = min(float(ratio[1]), 0.19)
                    image, _ = self.app.engine._crop_for_scan(image, ratio)
                lines = self.app.engine.ocr.recognize(image, include_quantities=True)
                from .mastery_scan import drop_overlay_labels
                lines = drop_overlay_labels(lines)
                try:
                    from .mastery_scan import _is_scan, strong_scan_unmatched_cells
                    lines = strong_scan_unmatched_cells(
                        image, lines, self.app.engine.matcher, _is_scan,
                        self.app.engine.ocr, max_cells=12)
                except Exception:
                    pass
                results = (parse(lines, self.app.engine.matcher) +
                           parse_inventory(lines, self.app.engine.matcher))
                results = dedupe_card_grid(results)
                results = sort_screen_rows(results)
                self.app.root.after(0, lambda: self._done(results, ""))
            except Exception as exc:
                self.app.root.after(0, lambda: self._done([], f"扫描失败：{exc}"))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, results, error):
        self.scanning = False
        self.scan_btn.configure(text="手动补扫一屏")
        if error:
            self.status.configure(text=error)
            return
        results, conflicts = split_card_grid(results)
        chosen = ask_conflict_choices(self.app, conflicts) if conflicts else []
        results, uncertain = split_uncertain(results)
        picked = ask_uncertain_choices(self.app, uncertain) if uncertain else []
        if chosen or picked:
            results = sort_screen_rows(list(results) + list(chosen) + list(picked))
        added = self.add_results(results)
        self.status.configure(
            text=f"本次识别 {len(results)} 项，新增 {added} 项；清单共 {len(self.pending)} 项。请核对后点“确认写入图鉴”。")

    # ---------- 自动滚动：引擎识别完一屏后自己滚动一屏 ----------
    def _auto_text(self, running):
        return "停止自动滚动" if running else "开始自动滚动"

    def toggle_auto(self):
        """旧功能：实时自动滚动（每识别完一屏、结果显示后才滚一屏）。"""
        if self.auto_running or self.app.engine.auto_scrolling:
            self.stop_auto()
            self.app.status_var.set("自动滚动已停止")
            return
        self.start_auto()

    def start_auto(self):
        if self.auto_running:
            return
        if self.capture_running or self.session is not None:
            self.app.status_var.set("滚动截屏识别进行中，请先等它完成或停止")
            return
        self.auto_running = True
        self._scan_seen_ids = set()
        self._scan_seen_cats = set()
        self._deleted_ids = set()
        self._auto_screens = 0
        self.auto_btn.configure(text=self._auto_text(True))
        if not self.app.engine.is_enabled:
            self.app.engine.enable()
        # 仓库模式一开启自动滚动就按“整轮快照”处理：无论自动到底还是手动停止，
        # 写入时本次没扫到的都按 0 覆盖图鉴
        inventory = getattr(self.app.engine, "screen_mode", "mastery") == "inventory"
        self.full_scan = inventory
        self.status.configure(text="自动滚动中…每识别完一屏才向下滚动一次（普通模型 + PP-OCRv5 server 精修），请勿操作鼠标键盘")
        self.app.engine.start_auto_scroll()
        self._update_review_hint(True, inventory)

    def _update_review_hint(self, running, inventory=None):
        """仓库模式提示只写在核对窗滚动按钮下一行（进度条上一行），不弹窗。"""
        review = getattr(self.app, "review", None)
        if review is None:
            return
        try:
            review.update_auto_hint(running, inventory)
        except tk.TclError:
            pass

    def stop_auto(self):
        """无条件停止旧实时自动滚动：引擎自动停止后也要能真正收尾，避免按钮状态卡死。"""
        self.auto_running = False
        # full_scan 由开启自动滚动时的模式决定：仓库模式手动停止同样算整轮结束，
        # 写入时没扫到的会按 0 清空；精通模式与手动补扫不删除任何条目
        self.app.engine.stop_auto_scroll()
        self.app.engine.disable()
        self.auto_btn.configure(text=self._auto_text(False))
        # 停止后立刻收起屏幕识别浮层，避免还残留“识别中 · 命中 N 项”
        try:
            self.app.overlay.hide()
        except Exception:
            pass
        self.status.configure(
            text=f"识别已停止，清单共 {len(self.pending)} 项。核对无误后点“确认写入图鉴”。")
        review = getattr(self.app, "review", None)
        if review is not None:
            try:
                review.auto_btn.configure(text="▶ 自动滚动识别")
                review.set_progress(0, f"识别已停止，清单共 {len(self.pending)} 项")
            except tk.TclError:
                pass

    # ---------- 新功能：滚动截屏识别（先滚到底截屏，后台混合识别后填入核对窗） ----------
    def _capture_text(self, running):
        return "停止截屏识别" if running else "滚动截屏识别"

    def _set_capture_button(self, text=None):
        if text is None:
            text = self._capture_text(False)
        review = getattr(self.app, "review", None)
        if review is not None and hasattr(review, "capture_btn"):
            try:
                review.capture_btn.configure(text=text)
            except tk.TclError:
                pass

    def toggle_capture(self):
        """新功能启停：运行中再点一次 = 停止滚动（已截屏幕继续后台识别并填入核对窗）。"""
        if self.capture_running or self.session is not None:
            self.stop_capture()
            self.app.status_var.set("已请求停止滚动截屏识别，已截取的屏幕会继续后台识别并填入核对窗")
            return
        self.start_capture()

    def start_capture(self):
        if self.capture_running or self.session is not None:
            return
        # 新功能自己截图并后台识别，先停掉旧实时自动滚动/实时识别，避免抢 OCR
        if self.auto_running or self.app.engine.auto_scrolling:
            self.stop_auto()
        if self.app.review is None:
            self.app.review = ReviewWindow(self.app)
        self.app.review_visible = True
        self.app.review.show()
        self.app.engine.disable()
        self.app.engine.stop_auto_scroll()
        try:
            self.app.overlay.hide()
        except Exception:
            pass
        self.capture_running = True
        self._scan_seen_ids = set()
        self._scan_seen_cats = set()
        self._deleted_ids = set()
        self._set_capture_button("■ 停止截屏识别")
        # 仓库模式一开启就按“整轮快照”处理：无论滚到底还是手动停止，写入时没扫到的按 0 覆盖图鉴
        inventory = getattr(self.app.engine, "screen_mode", "mastery") == "inventory"
        self.full_scan = inventory
        self.status.configure(
            text="滚动截屏识别中…先逐屏滚动截屏，滚到底后后台识别（整屏使用 PP-OCRv5 server 模型），请勿操作鼠标键盘")
        from .auto_session import AutoScrollSession
        self.session = AutoScrollSession(self.app, self)
        self.session.start()

    def stop_capture(self):
        """停止滚动截屏识别：截屏阶段停止滚动并继续识别已截屏幕；识别阶段提前整理已有结果。"""
        session = self.session
        if session is not None:
            phase = session.request_stop()
            if phase == "capturing":
                self.status.configure(text="已停止滚动，正在后台识别已截取的屏幕…")
                self._set_capture_button("■ 停止后台识别")
            elif phase == "recognizing":
                self.status.configure(text="正在结束当前屏的后台识别并整理结果…")
            return
        self.capture_running = False
        self._set_capture_button()

    def abort_capture(self):
        """彻底取消扫描截屏识别会话（例如改用框选识别）：丢弃本次截屏，不往清单填任何东西。"""
        session = self.session
        if session is not None:
            try:
                session.abort()
            except Exception:
                pass
        self.session = None
        self.capture_running = False
        self.full_scan = False
        self.app.engine.stop_auto_scroll()
        self.app.engine.disable()
        self._set_capture_button()
        try:
            self.app.overlay.hide()
        except Exception:
            pass

    def note_auto(self, result):
        """由识别结果驱动进度显示：滚动状态与已识别屏数都来自引擎。"""
        if not result.auto_scroll_enabled:
            if self.auto_running or self.app.engine.auto_scrolling:
                self.stop_auto()
            end_text = (f"{result.scroll_note or '自动滚动已关闭'}　清单共 {len(self.pending)} 项，可核对后写入。")
            self.status.configure(text=end_text)
            if self.app.review:
                self.app.review.auto_btn.configure(text="▶ 自动滚动识别")
            return
        self._auto_screens = getattr(self, "_auto_screens", 0) + 1
        text = (f"自动滚动中…已识别 {self._auto_screens} 屏，清单 {len(self.pending)} 项"
                f"（识别完才滚动，到底会自动关闭）")
        if result.scroll_note:
            text += "　·　" + result.scroll_note
        self.status.configure(text=text)

    # ---------- 清单操作 ----------
    # ---------- 逐行核对 ----------
    def set_lines(self, groups):
        """接收当前屏幕按行分组的结果，切到第一行。"""
        lines = []
        for group in groups or []:
            ids = [r["item"]["id"] for r in group if isinstance(r, dict) and r.get("item")]
            if ids:
                lines.append(ids)
        if not lines or lines == self.lines:
            return
        self.lines = lines
        self.line_index = 0
        self._refresh()

    def _next_line(self):
        if not self.lines:
            return
        if self.line_index < len(self.lines) - 1:
            self.line_index += 1
            self._refresh()
        else:
            self.status.configure(
                text=f"已经是第 {len(self.lines)} 行，也是最后一屏。确认无误后点“确认写入图鉴”。")

    def _prev_line(self):
        if not self.lines:
            return
        if self.line_index > 0:
            self.line_index -= 1
            self._refresh()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        ids = None
        if self.line_only is not None and self.line_only.get() and self.lines:
            self.line_index = max(0, min(self.line_index, len(self.lines) - 1))
            ids = self.lines[self.line_index]
        for item_id, row in self.pending.items():
            if ids is not None and item_id not in ids:
                continue
            status = row["status"]
            tag = {STATUS_MASTERED: "mastered", STATUS_OWNED: "owned"}.get(status, "unknown")
            is_part = row["item"].get("cat") == "部件"
            is_arcane = row["item"].get("cat") == "赋能"
            is_relic = row["item"].get("cat") == "遗物"
            if is_arcane and status != STATUS_UNKNOWN:
                stacks = row.get("arcane_stacks") or {}
                total = sum(stacks.values()) or row.get("quantity", 1)
                rank = max(stacks) if stacks else 0
                quantity = f"{rank}级 × {total}" if rank else f"× {total}"
            elif is_relic and status != STATUS_UNKNOWN:
                stacks = row.get("relic_stacks") or {}
                total = sum(stacks.values()) or row.get("quantity", 1)
                quantity = f"× {total}"
            elif is_part and status != STATUS_UNKNOWN:
                quantity = f"× {row.get('quantity', 1)}"
            else:
                quantity = "—"
            self.tree.insert("", "end", iid=item_id, tags=(tag,),
                             values=(row["item"].get("zh"), row["item"].get("cat"), quantity,
                                     STATUS_LABEL.get(status)))
        if self.line_label is not None:
            if ids is not None:
                text = f"第 {self.line_index + 1} / {len(self.lines)} 行（本行 {len(ids)} 项，累计 {len(self.pending)} 项）"
            else:
                text = f"显示全部 {len(self.pending)} 项（取消勾选“逐行核对”可按屏浏览）"
            self.line_label.configure(text=text)
        bar = getattr(self.app, "review", None)
        if bar is not None:
            try:
                bar.refresh()
            except tk.TclError:
                pass

    def _cycle_status(self, _event=None):
        for iid in self.tree.selection():
            if iid in self.pending:
                row = self.pending[iid]
                cycle = PART_STATUS_CYCLE if row["item"].get("cat") == "部件" else STATUS_CYCLE
                cur = row["status"]
                idx = (cycle.index(cur) + 1) % len(cycle) if cur in cycle else 0
                row["status"] = cycle[idx]
        self._refresh()

    def _all_mastered(self):
        for row in self.pending.values():
            if row["item"].get("cat") != "部件":
                row["status"] = STATUS_MASTERED
        self._refresh()

    def _edit_quantity(self):
        selected = [iid for iid in self.tree.selection()
                    if iid in self.pending and self.pending[iid]["item"].get("cat") == "部件"]
        if not selected:
            self.status.configure(text="请先选中要修改数量的部件")
            return
        first = self.pending[selected[0]]
        value = simpledialog.askinteger(
            "修改部件数量", f"请输入 {first['item'].get('zh')} 的实际数量（0 表示未获得）：",
            parent=self.app.root, initialvalue=first.get("quantity", 1), minvalue=0, maxvalue=9999999)
        if value is None:
            return
        for iid in selected:
            row = self.pending[iid]
            row["quantity"] = value
            row["status"] = STATUS_OWNED if value > 0 else STATUS_UNKNOWN
        self._refresh()
        self.status.configure(text=f"已修改 {len(selected)} 个部件的数量，确认写入后生效")

    def _remove_selected(self):
        for iid in self.tree.selection():
            self.pending.pop(iid, None)
            self._deleted_ids.add(iid)
        self._refresh()

    def _clear(self):
        self.pending.clear()
        self.lines = []
        self.line_index = 0
        self._scan_seen_ids = set()
        self._scan_seen_cats = set()
        self._deleted_ids = set()
        self.full_scan = False
        self._refresh()
        self.status.configure(text="清单已清空")

    # ---------- 供悬浮条调用 ----------
    def current_line_items(self):
        """返回清单里的全部物品：[(item_id, 名称, 状态)]，以及行数与总项数。

        框选一次可能包含好几行，全部显示出来，由用户逐项确认，
        不再只显示第一行。
        """
        items = [(item_id, row["item"].get("zh") or "", row["status"])
                 for item_id, row in self.pending.items()]
        return items, len(self.lines), len(items)

    def cycle_item(self, item_id):
        row = self.pending.get(item_id)
        if not row:
            return
        cycle = PART_STATUS_CYCLE if row["item"].get("cat") == "部件" else STATUS_CYCLE
        cur = row["status"]
        idx = (cycle.index(cur) + 1) % len(cycle) if cur in cycle else 0
        row["status"] = cycle[idx]
        self._refresh()

    def next_line(self):
        self._next_line()

    def _confirm(self):
        """写入图鉴。具体实现放在 FloatBar.apply_pending，避免类结构变动。"""
        FloatBar.apply_pending(self)


class FloatBar(tk.Toplevel):
    """悬浮核对条：置顶、无边框、只占屏幕上方一条，不挡物品列表。

    直接显示当前核对行的物品和状态，点一下物品就能切换状态，
    这样在游戏里不用切回主窗口也能改。
    """

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.overrideredirect(True)
        try:
            self.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.configure(bg=PANEL_2, highlightthickness=1, highlightbackground=BORDER)
        outer = tk.Frame(self, bg=PANEL_2)
        outer.pack(fill="both", expand=True, padx=8, pady=5)

        self.title_label = tk.Label(outer, text="", bg=PANEL_2, fg=FG, font=FONT_SMALL)
        self.title_label.pack(side="left")
        self.items_frame = tk.Frame(outer, bg=PANEL_2)
        self.items_frame.pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(outer, text="关闭", command=self.close).pack(side="right", padx=(6, 0))
        ttk.Button(outer, text="下一行 ▶", command=self.app.collect.next_line).pack(side="right")

        for widget in (self, outer, self.title_label):
            widget.bind("<Button-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._drag)
        self.geometry(self._default_geometry())
        capture.exclude_from_capture(self)
        self.refresh()

    def _default_geometry(self):
        width = int(self.winfo_screenwidth() * 0.86)
        height = 78
        x = (self.winfo_screenwidth() - width) // 2
        y = int(self.winfo_screenheight() * 0.09)
        return f"{width}x{height}+{x}+{y}"

    def _start_drag(self, event):
        self._drag_x, self._drag_y = event.x_root, event.y_root

    def _drag(self, event):
        dx = event.x_root - getattr(self, "_drag_x", event.x_root)
        dy = event.y_root - getattr(self, "_drag_y", event.y_root)
        self._drag_x, self._drag_y = event.x_root, event.y_root
        self.geometry(f"+{self.winfo_x() + dx}+{self.winfo_y() + dy}")

    def close(self):
        self.app.float_bar = None
        self.destroy()

    def refresh(self):
        items, index, total = self.app.collect.current_line_items()
        self.title_label.configure(text=f"第 {index}/{total} 行" if total else "未识别到行")
        for child in self.items_frame.winfo_children():
            child.destroy()
        colors = {STATUS_MASTERED: "#1d6b45", STATUS_OWNED: "#7a5a1c"}
        for item_id, name, status in items:
            bg = colors.get(status, "#3a3f4a")
            button = tk.Button(
                self.items_frame, text=f"{name}\n{STATUS_LABEL.get(status)}",
                bg=bg, fg="#ffffff", relief="flat", font=FONT_SMALL, padx=6,
                activebackground="#4a5568", activeforeground="#ffffff",
                command=lambda i=item_id: self.app.collect.cycle_item(i))
            button.pack(side="left", padx=3, pady=2)

    def apply_pending(self):
        """把清单写入本地图鉴；self 可以是 CollectPanel 实例。"""
        if getattr(self, "capture_running", False) or getattr(self, "session", None) is not None:
            self.status.configure(text="后台识别还没结束，完成后会自动填入清单，请稍候再确认写入")
            return
        if not self.pending:
            self.status.configure(text="清单为空，没有可写入的内容")
            return
        count = len(self.pending)
        part_count = sum(row["item"].get("cat") == "部件" for row in self.pending.values())
        if not messagebox.askyesno(
                "确认写入", f"将写入 {count - part_count} 个战甲/武器状态，以及 {part_count} 个部件的状态和数量，确定吗？"):
            return
        for iid, row in self.pending.items():
            write_status = row["status"]
            if row["item"].get("cat") == "部件" and write_status >= STATUS_MASTERED:
                # 部件自身不写已精通，只记录数量；母体精通后由界面推导显示
                write_status = STATUS_OWNED
            if row["item"].get("cat") == "赋能" and row["status"] != STATUS_UNKNOWN:
                self.app.state.set_arcane_stacks(iid, row.get("arcane_stacks")
                                                 or {0: row.get("quantity", 1)}, save=False)
                self.app.state.set_status(iid, STATUS_OWNED, save=False)
            else:
                self.app.state.set_status(iid, write_status, save=False)
            if row["item"].get("cat") == "部件" and row["status"] != STATUS_UNKNOWN:
                self.app.state.set_quantity(iid, max(1, int(row.get("quantity") or 1)), save=False)
            if row["item"].get("cat") == "遗物" and row["status"] != STATUS_UNKNOWN:
                stacks = row.get("relic_stacks") or {
                    row.get("relic_state") or "完整": row.get("quantity", 1)}
                for state_name, count in stacks.items():
                    self.app.state.set_relic_count(iid, state_name, int(count), save=False)
        # 部件精通不落盘：只有母体（战甲/武器等）自己记录已精通，圣装部件由母体状态动态推导显示
        dropped = self.prune_inventory_snapshot()
        self.app.state.save()
        self.pending.clear()
        self._scan_seen_ids = set()
        self._scan_seen_cats = set()
        self._deleted_ids = set()
        self.full_scan = False
        if hasattr(self, "lines"):
            self.lines = []
            self.line_index = 0
        self._refresh()
        self.app._refresh_tree()
        self.app._refresh_counts()
        if self.app.detail_item:
            self.app._show_detail(self.app.detail_item)
        text = f"已写入 {count} 项，本地图鉴与部件数量已更新"
        if dropped:
            text += f"；本次没扫到的 {dropped} 项仓库条目已清空"
        self.status.configure(text=text)


class ReviewWindow(tk.Toplevel):
    """识别核对小窗：默认置顶，可用右上角“核对窗置顶”开关取消，平时隐藏。

    框选识别只把结果填进这里，点“确认并写入全部”才写进本地图鉴。
    """

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("识别核对 · 确认后写入")
        self.configure(bg=BG)
        self.geometry("760x420")
        self.minsize(560, 260)
        self.withdraw()
        self.topmost_var = tk.BooleanVar(value=bool(app.settings.get("review_topmost", True)))
        self._apply_topmost()

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=10, pady=(8, 4))
        self.title_label = tk.Label(head, text="", bg=BG, fg=FG,
                                    font=("Microsoft YaHei UI", 11, "bold"))
        self.title_label.pack(side="left")
        ttk.Button(head, text="关闭", command=self.app._hide_review).pack(side="right")
        # 核对窗置顶开关：取消勾选后核对窗可以被其他窗口盖住（后置）
        tk.Checkbutton(head, text="核对窗置顶", variable=self.topmost_var,
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG, font=FONT_SMALL,
                       command=self._toggle_topmost).pack(side="right", padx=(0, 10))
        # 右上角：手动选择识别模式（精通模式 = 配备页，仓库模式 = 仓库页数量/赋能）
        mode_box = tk.Frame(head, bg=BG)
        mode_box.pack(side="right", padx=(0, 10))
        tk.Label(mode_box, text="模式", bg=BG, fg=SUB, font=FONT_SMALL).pack(side="left", padx=(0, 4))
        current = "inventory" if self.app.engine.screen_mode == "inventory" else "mastery"
        self.mode_var = tk.StringVar(value=current)
        tk.Radiobutton(mode_box, text="精通模式", value="mastery", variable=self.mode_var,
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG, font=FONT_SMALL,
                       command=self._on_mode).pack(side="left")
        tk.Radiobutton(mode_box, text="仓库模式", value="inventory", variable=self.mode_var,
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG, font=FONT_SMALL,
                       command=self._on_mode).pack(side="left", padx=(6, 0))

        self.tree = ttk.Treeview(self, columns=("name", "status"), show="headings", height=7)
        self.tree.heading("name", text="物品")
        self.tree.heading("status", text="状态（双击可改）")
        self.tree.column("name", width=360, anchor="w")
        self.tree.column("status", width=150, anchor="center")
        self.tree.pack(fill="both", expand=True, padx=10)
        self.tree.tag_configure("mastered", foreground="#3e8f5f")
        self.tree.tag_configure("owned", foreground="#b08a3c")
        self.tree.tag_configure("unknown", foreground="#9a9186")
        self.tree.bind("<Double-1>", self._cycle)
        self.tree.bind("<space>", self._cycle)
        self.tree.bind("<Delete>", self._delete)

        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=10, pady=6)
        ttk.Button(bar, text="识别屏幕", style="Accent.TButton",
                   command=self.app.open_region_picker).pack(side="left")
        self.auto_btn = ttk.Button(bar, text="▶ 自动滚动识别", command=self._toggle_auto)
        self.auto_btn.pack(side="left", padx=8)
        # 新功能按钮：先滚动截屏到底，再后台逐屏识别（整屏全部使用 PP-OCRv5 server 模型）
        self.capture_btn = ttk.Button(bar, text="▶ 滚动截屏识别", command=self._toggle_capture)
        self.capture_btn.pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="✓ 确认并写入全部",
                   command=self.confirm_line).pack(side="left", padx=8)
        ttk.Button(bar, text="删除选中", command=self._delete).pack(side="left")
        self.var_icon = tk.BooleanVar(value=bool(self.app.settings.get("icon_augment", True)))
        tk.Checkbutton(bar, text="暗卡强化（图标+强识别）", variable=self.var_icon,
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG, font=FONT_SMALL,
                       command=self._toggle_icon).pack(side="left", padx=10)

        self.status = tk.Label(self, text="点“确认并写入全部”会立刻保存到本地图鉴。",
                               bg=BG, fg=SUB, font=("Microsoft YaHei UI", 9))
        self.status.pack(anchor="w", padx=12, pady=(0, 2))
        self.progress = ttk.Progressbar(self, orient="horizontal", mode="determinate",
                                        maximum=100, value=0)
        self.progress.pack(fill="x", padx=12, pady=(0, 8))
        self.protocol("WM_DELETE_WINDOW", self.app._hide_review)
        # 核对窗本身也不进入截图，防止识别时扫到自己的物品名和状态文字
        capture.exclude_from_capture(self)

    def _on_mode(self):
        mode = self.mode_var.get()
        self.app.set_recognition_mode(mode)

    def _apply_topmost(self):
        """按“核对窗置顶”开关应用窗口层级；关闭后不再强制浮在最前。"""
        enabled = True
        try:
            enabled = bool(self.topmost_var.get())
        except Exception:
            enabled = bool(self.app.settings.get("review_topmost", True))
        try:
            self.attributes("-topmost", enabled)
        except tk.TclError:
            pass
        if enabled:
            try:
                self.lift()
            except tk.TclError:
                pass

    def _toggle_topmost(self):
        enabled = bool(self.topmost_var.get())
        self.app.settings["review_topmost"] = enabled
        try:
            config.save_settings(self.app.settings)
        except Exception:
            pass
        self._apply_topmost()
        self.status.configure(
            text="核对窗已取消置顶：可以被其他窗口盖住（后置），按 F8 仍可重新调出" if not enabled
            else "核对窗已置顶：会一直浮在最前")

    def update_auto_hint(self, running, inventory=None):
        """滚动按钮下一行（进度条上一行）的提示，不弹窗。"""
        if inventory is None:
            inventory = bool(self.app.collect.full_scan)
        if running and inventory:
            text = "仓库模式：识别完整个仓库再停；未识别到的显示 0，写入时覆盖图鉴"
        elif running:
            text = "自动滚动中：每屏识别完自动滚轮向下；请把本窗拖离列表，勿动鼠标键盘"
        else:
            text = f"自动滚动已停止，清单共 {len(self.app.collect.pending)} 项"
        self.status.configure(text=text)

    def _toggle_auto(self):
        """旧功能：实时自动滚动识别（每识别完一屏、界面显示结果后才自动向下滚动一屏）。"""
        self.app.collect.toggle_auto()
        running = self.app.collect.auto_running and self.app.engine.auto_scrolling
        self.auto_btn.configure(text="■ 停止滚动" if running else "▶ 自动滚动识别")
        self.update_auto_hint(running)

    def _toggle_capture(self):
        """新功能：滚动截屏识别（先逐屏滚动截屏，再后台用 server 模型逐屏识别并填入本窗，确认后才写入）。"""
        self.app.collect.toggle_capture()
        running = bool(getattr(self.app.collect, "capture_running", False))
        session = getattr(self.app.collect, "session", None)
        phase = getattr(session, "phase", "") if session is not None else ""
        if running and phase == "recognizing":
            self.capture_btn.configure(text="■ 停止后台识别")
        else:
            self.capture_btn.configure(text="■ 停止截屏识别" if running else "▶ 滚动截屏识别")
        if running:
            inventory = bool(self.app.collect.full_scan)
            if inventory:
                text = "仓库模式：滚动截屏 → 后台识别 → 填入本窗；未识别到的写入时按 0 覆盖图鉴"
            else:
                text = ("滚动截屏中：滚到底（卡片名称不变）后转后台识别"
                        "（整屏 PP-OCRv5 server 模型），请勿动鼠标键盘")
            self.status.configure(text=text)

    def set_progress(self, percent, text=None):
        """更新识别进度条（0~100），可选同步状态文字。"""
        try:
            self.progress.configure(value=max(0, min(100, int(percent))))
        except tk.TclError:
            return
        if text:
            self.status.configure(text=text)

    # ---------- 显示控制 ----------
    def show(self):
        self.deiconify()
        self.lift()
        self._apply_topmost()
        self.refresh()

    def hide(self):
        self.withdraw()

    # ---------- 数据 ----------
    def refresh(self):
        panel = self.app.collect
        items, rows, total = panel.current_line_items()
        self.title_label.configure(text=f"共 {rows} 行 · {total} 项" if total else "等待识别…")
        self.tree.delete(*self.tree.get_children())
        for item_id, name, status in items:
            tag = {STATUS_MASTERED: "mastered", STATUS_OWNED: "owned"}.get(status, "unknown")
            self.tree.insert("", "end", iid=item_id, tags=(tag,),
                             values=(name, STATUS_LABEL.get(status)))

    def _cycle(self, _event=None):
        for iid in self.tree.selection():
            self.app.collect.cycle_item(iid)
        self.refresh()

    def _toggle_icon(self):
        """切换图标匹配开关：开启后会用图标特征补上 OCR 漏掉的暗卡。"""
        enabled = bool(self.var_icon.get())
        self.app.settings["icon_augment"] = enabled
        try:
            config.save_settings(self.app.settings)
        except Exception:
            pass
        self.status.configure(
            text="暗卡强化已开启：暗卡会用强识别模型 + 图标特征补充识别" if enabled
            else "暗卡强化已关闭：只使用基础文字识别，速度最快")

    def _delete(self, _event=None):
        """从本次清单里删除误匹配的条目，避免覆盖图鉴里的真实状态。"""
        panel = self.app.collect
        ids = [iid for iid in self.tree.selection() if iid in panel.pending]
        if not ids:
            self.status.configure(text="请先选中要删除的条目")
            return None
        drop = set(ids)
        for iid in ids:
            panel.pending.pop(iid, None)
            panel._deleted_ids.add(iid)
        panel.lines = [[i for i in line if i not in drop] for line in panel.lines]
        self.refresh()
        self.status.configure(text=f"已从本次清单删除 {len(ids)} 项，这些物品不会被写入图鉴")
        return "break"

    def _reset_pending(self):
        """写入完成后清空本次识别清单，避免关闭再打开时又出现上次的数据。"""
        panel = self.app.collect
        panel.pending.clear()
        panel.lines = []
        panel.line_index = 0
        panel._scan_seen_ids = set()
        panel._scan_seen_cats = set()
        panel._deleted_ids = set()
        panel.full_scan = False
        panel._refresh()
        try:
            self.set_progress(0)
        except tk.TclError:
            pass

    def confirm_line(self):
        """写入图鉴：正序的新增 / 升级以及仓库数量直接写入；只有状态倒退才弹窗逐项确认。"""
        panel = self.app.collect
        if getattr(panel, "capture_running", False) or getattr(panel, "session", None) is not None:
            self.status.configure(text="后台识别还没结束，完成后会自动填入清单，请稍候再确认写入")
            return
        items, _rows, _total = panel.current_line_items()
        if not items:
            self.status.configure(text="当前没有可写入的物品")
            return
        direct, down = [], []
        for item_id, name, status in items:
            row = panel.pending.get(item_id)
            cat = row["item"].get("cat") if row else ""
            old = self.app.state.get_status(item_id)
            if cat in ("部件", "遗物", "赋能"):
                # 仓库界面的数量 / 等级直接覆盖，不弹窗
                direct.append((item_id, name, status))
            elif old != STATUS_UNKNOWN and status < old:
                # 只把逆序变化（已获得/已精通 变回 未获得/已获得）提取出来提示
                down.append((item_id, name, old, status))
            else:
                # 未获得→已获得、已获得→已精通等正序变化直接写入，不弹窗
                direct.append((item_id, name, status))
        self._write_items(direct)
        if down:
            self._confirm_downgrades(down)
            return
        self._reset_pending()
        self.status.configure(text=f"已写入 {len(direct)} 项，清单已清空")
        self.refresh()

    def _write_items(self, items):
        panel = self.app.collect
        for item_id, _name, status in items:
            row = panel.pending.get(item_id)
            if row and row["item"].get("cat") == "部件" and status >= STATUS_MASTERED:
                # 部件不写“已精通”，只记录持有数量；精通由母体状态推导
                status = STATUS_OWNED
            if row and row["item"].get("cat") == "赋能" and status != STATUS_UNKNOWN:
                self.app.state.set_arcane_stacks(item_id, row.get("arcane_stacks")
                                                 or {0: row.get("quantity", 1)}, save=False)
                if status < STATUS_OWNED:
                    self.app.state.set_status(item_id, STATUS_OWNED, save=False)
            else:
                self.app.state.set_status(item_id, status, save=False)
            if not row:
                continue
            if row["item"].get("cat") == "部件" and status != STATUS_UNKNOWN:
                self.app.state.set_quantity(item_id, max(1, int(row.get("quantity") or 1)), save=False)
            if row["item"].get("cat") == "遗物" and status != STATUS_UNKNOWN:
                stacks = row.get("relic_stacks") or {
                    row.get("relic_state") or "完整": row.get("quantity", 1)}
                for state_name, count in stacks.items():
                    self.app.state.set_relic_count(item_id, state_name, int(count), save=False)
        panel.prune_inventory_snapshot()
        self.app.state.save()
        self.app._refresh_tree()
        self.app._refresh_counts()

    def _confirm_downgrades(self, down):
        """状态倒退项：分页列出，默认保留原状态，可逐项改成识别结果或指定状态，再统一确认写入。"""
        win = tk.Toplevel(self)
        capture.exclude_from_capture(win)
        win.title("检测到状态倒退，请逐项确认")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        screen_w = win.winfo_screenwidth()
        screen_h = win.winfo_screenheight()
        width = max(600, min(920, int(screen_w * 0.5)))
        height = max(360, screen_h // 2)  # 约占屏幕一半高度
        x = max(0, (screen_w - width) // 2)
        y = max(30, (screen_h - height) // 3)
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.minsize(520, 320)
        win.resizable(True, True)  # 允许自由拉宽、拉高

        tk.Label(win, text="这些物品的识别结果低于图鉴现有状态。默认保留原状态；\n"
                           "确实要改，就在右侧选择“按识别结果写入”或指定状态，最后点“确认写入”。",
                 bg=BG, fg=FG, font=FONT_SMALL, justify="left").pack(padx=14, pady=(12, 6), anchor="w")
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=14)
        footer = tk.Frame(win, bg=BG)
        footer.pack(fill="x", padx=14, pady=(6, 10))
        options = ["保留原状态", "按识别结果写入", STATUS_LABEL[STATUS_MASTERED],
                   STATUS_LABEL[STATUS_OWNED], STATUS_LABEL[STATUS_UNKNOWN]]
        rows = []
        for item_id, name, old, new in down:
            rows.append((item_id, name, old, new, tk.StringVar(value=options[0])))
        page_size = max(6, min(18, (height - 200) // 34))
        pages = max(1, (len(rows) + page_size - 1) // page_size)
        page_state = {"page": 0}

        def render_page():
            for child in body.winfo_children():
                child.destroy()
            start = page_state["page"] * page_size
            for index, (item_id, name, old, new, var) in enumerate(
                    rows[start:start + page_size], start=start + 1):
                line = tk.Frame(body, bg=BG)
                line.pack(fill="x", pady=3)
                tk.Label(line, text=f"{index}. {name}", bg=BG, fg=FG, font=FONT,
                         anchor="w").pack(side="left", fill="x", expand=True)
                tk.Label(line, text=f"{STATUS_LABEL.get(old, old)} → {STATUS_LABEL.get(new, new)}",
                         bg=BG, fg=SUB, font=FONT_SMALL).pack(side="left", padx=8)
                ttk.Combobox(line, textvariable=var, values=options, state="readonly",
                             width=14).pack(side="right")
            page_label.configure(text=f"第 {page_state['page'] + 1} / {pages} 页　共 {len(rows)} 项")
            prev_btn.configure(state="normal" if page_state["page"] > 0 else "disabled")
            next_btn.configure(state="normal" if page_state["page"] < pages - 1 else "disabled")

        def turn(delta):
            page_state["page"] = max(0, min(pages - 1, page_state["page"] + delta))
            render_page()

        def apply():
            label_to_status = {v: k for k, v in STATUS_LABEL.items()}
            final = []
            for item_id, _name, old, new, var in rows:
                choice = var.get()
                if choice == options[0]:
                    continue
                status = new if choice == options[1] else label_to_status.get(choice, old)
                final.append((item_id, "", status))
            if final:
                self._write_items(final)
            self._reset_pending()
            self.status.configure(text=f"倒退项已处理：写入 {len(final)} 项，其余保留原状态，清单已清空")
            win.destroy()
            self.refresh()

        prev_btn = ttk.Button(footer, text="◀ 上一页", command=lambda: turn(-1))
        prev_btn.pack(side="left")
        next_btn = ttk.Button(footer, text="下一页 ▶", command=lambda: turn(1))
        next_btn.pack(side="left", padx=(6, 10))
        page_label = tk.Label(footer, text="", bg=BG, fg=SUB, font=FONT_SMALL)
        page_label.pack(side="left")
        ttk.Button(footer, text="确认写入", style="Accent.TButton", command=apply).pack(side="right")
        render_page()
