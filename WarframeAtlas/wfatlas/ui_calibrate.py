"""精通图标模板校准窗口：在截图上框选一次图标即可，之后自动匹配。"""

import tkinter as tk
from tkinter import messagebox
from PIL import ImageTk

from . import capture


class CalibrationWindow:
    def __init__(self, root, settings, templates, on_saved=None):
        self.root = root
        self.settings = settings
        self.templates = templates
        self.on_saved = on_saved
        self.region = None
        self.image = None
        self.scale = 1.0
        self.start = None
        self.rect_id = None
        self._open()

    def _open(self):
        region, _hwnd = capture.target_region(self.settings)
        if not region:
            messagebox.showerror("校准失败", "未找到游戏窗口。请先把游戏切到窗口化全屏，并停留在能看到“已精通”图标的界面。")
            return
        self.region = region
        self.image = capture.grab(region)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        max_w, max_h = int(screen_w * 0.86), int(screen_h * 0.82)
        self.scale = min(max_w / self.image.width, max_h / self.image.height, 1.0)

        win = tk.Toplevel(self.root)
        win.title("框选“已精通”图标")
        win.configure(bg="#0f131b")
        win.attributes("-topmost", True)
        win.geometry(f"+{int((screen_w - self.image.width * self.scale) / 2)}+30")
        self.win = win

        tk.Label(win, text="用鼠标拖拽框住一个“已精通”图标（尽量只框图标本身），然后点击保存。",
                 bg="#0f131b", fg="#dfe6f2", font=("Microsoft YaHei UI", 11)).pack(pady=8)

        w = int(self.image.width * self.scale)
        h = int(self.image.height * self.scale)
        self.canvas = tk.Canvas(win, width=w, height=h, bg="#000000", highlightthickness=0, cursor="crosshair")
        self.canvas.pack()
        photo = ImageTk.PhotoImage(self.image.resize((w, h)))
        self.photo = photo
        self.canvas.create_image(0, 0, anchor="nw", image=photo)

        bar = tk.Frame(win, bg="#0f131b")
        bar.pack(fill="x", pady=8)
        tk.Button(bar, text="保存为模板", command=self._save, bg="#1f6feb", fg="white",
                  relief="flat", padx=18, pady=6).pack(side="left", padx=16)
        tk.Button(bar, text="取消", command=win.destroy, bg="#2a3444", fg="#dfe6f2",
                  relief="flat", padx=18, pady=6).pack(side="left")

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

    def _on_press(self, event):
        self.start = (event.x, event.y)
        if self.rect_id:
            self.canvas.delete(self.rect_id)
        self.rect_id = self.canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                    outline="#4aa3ff", width=3)

    def _on_drag(self, event):
        if not self.start or not self.rect_id:
            return
        self.canvas.coords(self.rect_id, self.start[0], self.start[1], event.x, event.y)

    def _on_release(self, event):
        if self.start:
            self.end = (event.x, event.y)

    def _save(self):
        if not self.start or not getattr(self, "end", None):
            messagebox.showwarning("未选择区域", "请先在截图上拖拽框选图标。")
            return
        x0, y0 = self.start
        x1, y1 = self.end
        scale = self.scale or 1.0
        bbox = (x0 / scale, y0 / scale, x1 / scale, y1 / scale)
        try:
            path = self.templates.save(self.image, bbox)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self.win.destroy()
        if self.on_saved:
            self.on_saved(path)
