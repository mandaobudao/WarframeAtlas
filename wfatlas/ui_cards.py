"""Alecaframe 风格的物品卡片网格：深色卡片 + 物品图 + 精通状态标识。"""

import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk

from . import capture
from .catalog import display_cat, is_prime_part
from .image_cache import ImageCache
from .state import STATUS_LABEL, STATUS_MASTERED, STATUS_OWNED, STATUS_UNKNOWN

BG = "#f4f0e8"
CARD = "#fffdf8"
CARD_ACTIVE = "#efe7d8"
FG = "#2b2b33"
SUB = "#8a8272"
STATUS_FG = {STATUS_MASTERED: "#146b3a", STATUS_OWNED: "#b08a3c", STATUS_UNKNOWN: "#9a9186"}
# 圣装部件已精通：深紫底 + 亮紫描边 + 金色细边的高级质感
MASTERED_PART_BG = "#2a1546"
MASTERED_PART_BORDER = "#b07cff"
MASTERED_PART_GOLD = "#e6c56b"
MASTERED_PART_TEXT = "#f5e9ff"

CARD_W = 196
CARD_H = 208
DEFAULT_COLS = 4
ROWS_PER_PAGE = 6
IMG_SIZE = 96


class CardGrid(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        self.app = app
        self.cache = ImageCache()
        self.items = []
        self.page = 0
        self.cols = DEFAULT_COLS
        self.per_page = self.cols * ROWS_PER_PAGE
        self.photos = {}
        self._generation = 0
        self._build()

    def _build(self):
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, bg=BG, highlightthickness=0)
        self.scroll = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.inner.bind("<Configure>",
                        lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas_window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.scroll.pack(side="right", fill="y")
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill="x", pady=6)
        ttk.Button(bottom, text="上一页", command=lambda: self.turn(-1)).pack(side="left", padx=10)
        self.page_label = tk.Label(bottom, text="", bg=BG, fg=SUB)
        self.page_label.pack(side="left")
        ttk.Button(bottom, text="下一页", command=lambda: self.turn(1)).pack(side="left", padx=10)

    def _on_resize(self, event):
        self.canvas.itemconfigure(self.canvas_window, width=event.width)
        cols = max(1, event.width // (CARD_W + 16))
        if cols != self.cols:
            self.cols = cols
            self.per_page = cols * ROWS_PER_PAGE
            self.render()

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def set_items(self, items):
        self.all_items = items
        self.items = list(items)
        self.page = 0
        self.render()

    def turn(self, delta):
        pages = max(1, (len(self.items) + self.per_page - 1) // self.per_page)
        self.page = max(0, min(pages - 1, self.page + delta))
        self.render()

    def render(self):
        self._generation += 1
        gen = self._generation
        for child in self.inner.winfo_children():
            child.destroy()
        self.photos.clear()
        start = self.page * self.per_page
        chunk = self.items[start:start + self.per_page]
        for index, item in enumerate(chunk):
            card = self._make_card(item, gen)
            card.grid(row=index // self.cols, column=index % self.cols, padx=8, pady=8)
        pages = max(1, (len(self.items) + self.per_page - 1) // self.per_page)
        self.page_label.configure(text=f"第 {self.page + 1}/{pages} 页，共 {len(self.items)} 件")
        self.canvas.yview_moveto(0)

    def _make_card(self, item, gen):
        status = self.app.effective_status(item)
        part_mastered = is_prime_part(item) and status >= STATUS_MASTERED
        bg = MASTERED_PART_BG if part_mastered else CARD
        border = MASTERED_PART_BORDER if part_mastered else "#2a3448"
        thickness = 3 if part_mastered else 1
        card = tk.Frame(self.inner, bg=bg, width=CARD_W, height=CARD_H,
                        highlightthickness=thickness, highlightbackground=border)
        card.pack_propagate(False)

        name = item.get("zh") or item.get("en") or "未知"
        star = "★" if item["id"] in self.app.state.favorites() else "☆"
        title = tk.Label(card, text=f"{star} {name}", bg=bg,
                         fg=MASTERED_PART_TEXT if part_mastered else FG,
                         font=("Microsoft YaHei UI", 10, "bold" if part_mastered else "normal"),
                         wraplength=CARD_W - 18)
        title.pack(pady=(8, 0))

        img_box = tk.Frame(card, bg=bg, width=IMG_SIZE, height=IMG_SIZE,
                           highlightthickness=2 if (part_mastered or item.get("cat") == "遗物") else 0,
                           highlightbackground=(MASTERED_PART_GOLD if part_mastered else bg))
        img_box.pack_propagate(False)
        img_box.pack(pady=2)
        img_label = tk.Label(img_box, bg=bg)
        img_label.place(relx=0.5, rely=0.5, anchor="center")

        # 右上角数量角标：赋能 / 部件数量大于 1 才显示数字，1 个不显示
        badge_text = ""
        if item.get("cat") == "赋能":
            total = self.app.state.get_arcane_total(item["id"])
            if total > 1:
                badge_text = str(total)
        elif item.get("cat") == "部件":
            qty = self.app.state.get_quantity(item["id"])
            if qty > 1:
                badge_text = str(qty)
        badge = None
        if badge_text:
            badge = tk.Label(card, text=badge_text,
                             bg=MASTERED_PART_GOLD if part_mastered else "#146b3a",
                             fg="#2a1546" if part_mastered else "#ffffff",
                             font=("Microsoft YaHei UI", 9, "bold"), padx=6, pady=1)
            badge.place(relx=1.0, x=-6, y=6, anchor="ne")

        cat_text = display_cat(item)
        if item.get("cat") == "赋能":
            rank = self.app.state.get_arcane_max_rank(item["id"])
            if rank:
                cat_text = f"赋能 · {rank}级"
        cat_label = tk.Label(card, text=cat_text, bg=bg,
                             fg="#c9b0ec" if part_mastered else SUB,
                             font=("Microsoft YaHei UI", 8))
        cat_label.pack()

        # 已精通圣装部件：紫底白字 + 金色细边，突出高级感
        if part_mastered:
            status_label = tk.Label(card, text="已精通", bg="#7b3fd6", fg="#fff8ff",
                                    font=("Microsoft YaHei UI", 10, "bold"), padx=12, pady=1,
                                    highlightthickness=1, highlightbackground=MASTERED_PART_GOLD)
        else:
            status_label = tk.Label(card, text=STATUS_LABEL.get(status), bg=bg,
                                    fg=STATUS_FG.get(status),
                                    font=("Microsoft YaHei UI", 10, "bold"))
        status_label.pack(pady=(0, 8))

        self._load_image(item, img_label, gen, bg=bg)

        def on_left(_event):
            self.app._show_detail(item)

        def on_right(event):
            self.app._show_detail(item)
            self._menu(event, item, status_label, title)

        widgets = [card, title, img_box, img_label, cat_label, status_label]
        if badge is not None:
            widgets.append(badge)
        for widget in widgets:
            widget.bind("<Button-1>", on_left)
            widget.bind("<Button-3>", on_right)
            widget.bind("<Enter>", lambda e, c=card, b=border: c.configure(
                highlightbackground="#4aa3ff" if b != MASTERED_PART_BORDER else "#d9bfff",
                highlightthickness=thickness))
            widget.bind("<Leave>", lambda e, c=card, b=border: c.configure(highlightbackground=b))
        return card

    def _load_image(self, item, label, gen, bg=CARD):
        label.configure(text=(item.get("zh") or "?")[:1], fg="#3a465e", bg=bg,
                        font=("Microsoft YaHei UI", 34, "bold"))
        url = item.get("img")
        if not url:
            return

        def done(path):
            if not path or gen != self._generation:
                return

            def apply():
                if gen != self._generation or not label.winfo_exists():
                    return
                try:
                    img = Image.open(path).convert("RGBA")
                    img.thumbnail((IMG_SIZE, IMG_SIZE))
                    photo = ImageTk.PhotoImage(img)
                    self.photos[item["id"]] = photo
                    label.configure(image=photo, text="")
                except Exception:
                    pass

            self.app.root.after(0, apply)

        self.cache.fetch(url, done)

    def _menu(self, event, item, status_label, title):
        menu = tk.Menu(self, tearoff=0, bg=CARD, fg=FG)
        for text, value in (("已精通", STATUS_MASTERED), ("未精通 / 已获得", STATUS_OWNED),
                            ("未获得", STATUS_UNKNOWN)):
            menu.add_command(label=text, command=lambda v=value: self._set_status(item, v, status_label))
        menu.add_separator()
        fav = item["id"] in self.app.state.favorites()
        menu.add_command(label="取消收藏" if fav else "收藏",
                         command=lambda: self._toggle_fav(item, title))
        menu.add_command(label="查看掉落", command=lambda: self._detail(item))
        menu.tk_popup(event.x_root, event.y_root)

    def _set_status(self, item, value, label):
        self.app.state.set_status(item["id"], value)
        label.configure(text=STATUS_LABEL.get(value), fg=STATUS_FG.get(value))
        self.app._refresh_counts()
        self.app._refresh_tree()
        self.app._show_detail(item)

    def _toggle_fav(self, item, title):
        self.app.state.toggle_favorite(item["id"])
        star = "★" if item["id"] in self.app.state.favorites() else "☆"
        title.configure(text=f"{star} {item.get('zh')}")

    def _detail(self, item):
        win = tk.Toplevel(self)
        capture.exclude_from_capture(win)
        win.title(item.get("zh"))
        win.configure(bg=BG)
        win.geometry("520x480")
        text = tk.Text(win, bg=CARD, fg=FG, bd=0, wrap="word", font=("Microsoft YaHei UI", 10))
        text.pack(fill="both", expand=True, padx=12, pady=12)
        lines = [f"{item.get('zh')}　[{item.get('cat')}]", ""]
        drops = item.get("drops") or []
        if drops:
            lines.append("掉落来源：")
            for d in drops[:30]:
                chance = d.get("chance")
                lines.append(f"  {d.get('loc')}" + (f"（{chance}%）" if chance is not None else ""))
        else:
            lines.append("暂无公开掉落数据")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")
