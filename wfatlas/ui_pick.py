"""整屏冻结框选：像微信截图一样把当前屏幕定住。

操作方式与微信一致：
- 拖拽框选区域，选区保持原亮度，其余部分压暗；
- 在选区内双击左键 = 确认（等同回车）；
- 右键 = 取消当前选框，重新选择；
- Esc = 退出。
"""

import tkinter as tk
from tkinter import messagebox

from PIL import ImageGrab, ImageTk

MASK = "#000000"


class ScreenSnip(tk.Toplevel):
    def __init__(self, app, on_done):
        super().__init__(app.root)
        self.app = app
        self.on_done = on_done
        self.overrideredirect(True)
        try:
            self.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.width = self.winfo_screenwidth()
        self.height = self.winfo_screenheight()
        self.geometry(f"{self.width}x{self.height}+0+0")
        try:
            self.screen = ImageGrab.grab()
        except Exception as exc:
            messagebox.showerror("识别屏幕", f"截取屏幕失败：{exc}")
            self.destroy()
            return

        self.photo = ImageTk.PhotoImage(self._display_image())
        self.canvas = tk.Canvas(self, width=self.width, height=self.height,
                                highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self.canvas.create_text(self.width // 2, 30, fill="#ffffff",
                                font=("Microsoft YaHei UI", 14, "bold"),
                                text="拖拽框选　·　框内双击左键确认　·　右键重选　·　Esc 退出")

        self.start = None
        self.end = None
        self.rect = None
        self.masks = []
        self.size_text = None
        self.full_mask = self._mask_rect(0, 0, self.width, self.height)
        self.dragging_inside = False

        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Double-Button-1>", self._double_click)
        self.canvas.bind("<Button-3>", self._right_click)
        self.bind("<Return>", lambda _e: self._done())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.focus_force()

    def _display_image(self):
        """Tk 的屏幕尺寸与截图尺寸可能因 DPI 缩放不同，显示前统一缩放。"""
        if (self.screen.width, self.screen.height) == (self.width, self.height):
            return self.screen
        return self.screen.resize((self.width, self.height))

    def _mask_rect(self, x0, y0, x1, y1):
        return self.canvas.create_rectangle(x0, y0, x1, y1, fill=MASK,
                                            stipple="gray50", outline="")

    def _inside(self, x, y):
        if not self.start or not self.end:
            return False
        x0, x1 = sorted((self.start[0], self.end[0]))
        y0, y1 = sorted((self.start[1], self.end[1]))
        return x0 <= x <= x1 and y0 <= y <= y1

    def _clear_selection(self):
        for item in self.masks:
            self.canvas.delete(item)
        self.masks = []
        if self.rect:
            self.canvas.delete(self.rect)
            self.rect = None
        if self.size_text:
            self.canvas.delete(self.size_text)
            self.size_text = None
        self.start = None
        self.end = None
        if self.full_mask is None:
            self.full_mask = self._mask_rect(0, 0, self.width, self.height)

    def _press(self, event):
        if self._inside(event.x, event.y):
            # 在已有选框内按下：保留选框，等待双击确认
            self.dragging_inside = True
            return
        self.dragging_inside = False
        self._clear_selection()
        self.start = (event.x, event.y)
        self.end = None
        if self.full_mask is not None:
            self.canvas.delete(self.full_mask)
            self.full_mask = None
        self.masks = [self._mask_rect(0, 0, self.width, self.height) for _ in range(4)]
        self.rect = self.canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                 outline="#4aa3ff", width=2)

    def _drag(self, event):
        if self.dragging_inside or not self.start or not self.rect:
            return
        x0, x1 = sorted((self.start[0], event.x))
        y0, y1 = sorted((self.start[1], event.y))
        # 选区不压暗，四周压暗，效果与微信截图一致
        self.canvas.coords(self.masks[0], 0, 0, self.width, y0)
        self.canvas.coords(self.masks[1], 0, y1, self.width, self.height)
        self.canvas.coords(self.masks[2], 0, y0, x0, y1)
        self.canvas.coords(self.masks[3], x1, y0, self.width, y1)
        for item in self.masks:
            self.canvas.tag_raise(item)
        self.canvas.coords(self.rect, self.start[0], self.start[1], event.x, event.y)
        self.canvas.tag_raise(self.rect)
        if self.size_text:
            self.canvas.delete(self.size_text)
        self.size_text = self.canvas.create_text(
            event.x + 12, event.y + 16, anchor="nw", fill="#ffffff",
            font=("Microsoft YaHei UI", 10), text=f"{x1 - x0} × {y1 - y0}")
        self.canvas.tag_raise(self.size_text)

    def _release(self, event):
        if self.dragging_inside:
            self.dragging_inside = False
            return
        if self.start:
            self.end = (event.x, event.y)

    def _double_click(self, _event):
        if self.start and self.end:
            self._done()

    def _right_click(self, _event):
        self._clear_selection()

    def _done(self):
        if not self.start or not self.end:
            return
        x0, x1 = sorted((self.start[0], self.end[0]))
        y0, y1 = sorted((self.start[1], self.end[1]))
        if x1 - x0 < 20 or y1 - y0 < 16:
            return
        try:
            # 选框坐标是屏幕显示坐标，截图可能是物理像素，按比例换算后再裁剪
            scale_x = self.screen.width / float(self.width or 1)
            scale_y = self.screen.height / float(self.height or 1)
            left, top = int(x0 * scale_x), int(y0 * scale_y)
            right, bottom = int(x1 * scale_x), int(y1 * scale_y)
            crop = self.screen.crop((left, top, right, bottom))
        except Exception:
            self.destroy()
            return
        from . import logutil
        logutil.log(f"框选识别：显示 {self.width}x{self.height} 实际 {self.screen.width}x{self.screen.height} "
                    f"选区 {left},{top}-{right},{bottom}")
        self.destroy()
        self.on_done(crop, (left, top), self.screen)
