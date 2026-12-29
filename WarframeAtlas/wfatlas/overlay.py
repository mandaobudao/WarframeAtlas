"""游戏画面上的透明标注层（外部独立窗口，点击穿透，不注入游戏进程）。"""

import ctypes
import math
import tkinter as tk
from ctypes import wintypes

from .state import STATUS_COLOR

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

CHROMA = "#010203"
BG_CHIP = "#0d1119"
FONT_NAME = "Microsoft YaHei UI"


class Overlay:
    def __init__(self, root, settings):
        self.root = root
        self.settings = settings
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-transparentcolor", CHROMA)
        except tk.TclError:
            pass
        self.win.attributes("-alpha", float(settings.get("overlay_alpha", 0.94)))
        self.win.configure(bg=CHROMA)
        self.canvas = tk.Canvas(self.win, bg=CHROMA, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.font_size = int(settings.get("overlay_font_size", 13))
        self.label_font = (FONT_NAME, self.font_size, "bold")
        self.status_font = (FONT_NAME, self.font_size, "bold")
        self.rect = None
        self._clickthrough_done = False

    def _apply_clickthrough(self):
        if self._clickthrough_done:
            return
        try:
            self.win.update_idletasks()
            hwnd = int(self.win.wm_frame(), 16)
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            # 让标注层不出现在屏幕截图里，避免下一次识别读到自己的标签
            try:
                user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass
            self._clickthrough_done = True
        except Exception:
            pass

    def attach(self, rect):
        """rect 为游戏窗口客户区屏幕坐标 (l, t, r, b)。"""
        if not rect:
            return
        l, t, r, b = (int(v) for v in rect)
        self.rect = (l, t, r, b)
        self.win.geometry(f"{r - l}x{b - t}+{l}+{t}")
        self.canvas.configure(width=r - l, height=b - t)
        self._apply_clickthrough()

    def _rounded(self, x, y, w, h, radius, fill, outline, width=2):
        pts = []
        r = min(radius, w / 2, h / 2)
        for cx, cy, start in ((x + r, y + r, 180), (x + w - r, y + r, 270),
                              (x + w - r, y + h - r, 0), (x + r, y + h - r, 90)):
            steps = 6
            for i in range(steps + 1):
                ang = (start + 90 * i / steps) * math.pi / 180
                pts.extend([cx + r * math.cos(ang), cy + r * math.sin(ang)])
        return self.canvas.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=width)

    def render(self, labels, status_text=None, warning=None, visible=True):
        """labels: [(x, y, text, status)]，坐标为相对游戏窗口客户区的像素。"""
        self.canvas.delete("all")
        if not visible or not self.rect:
            self.win.withdraw()
            return
        self.win.deiconify()
        self.win.attributes("-topmost", True)
        l, t, r, b = self.rect
        user32.SetWindowPos(int(self.win.wm_frame(), 16), HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

        width, height = r - l, b - t
        for lab in labels:
            x, y, text, status = lab[0], lab[1], lab[2], lab[3]
            color = STATUS_COLOR.get(status, STATUS_COLOR[0])
            text_id = self.canvas.create_text(x, y, text=text, anchor="nw", fill="#ffffff",
                                              font=self.label_font)
            bbox = self.canvas.bbox(text_id)
            if not bbox:
                continue
            pad_x, pad_y = 9, 5
            bx0, by0 = bbox[0] - pad_x, bbox[1] - pad_y
            bx1, by1 = bbox[2] + pad_x, bbox[3] + pad_y
            # 防止超出屏幕
            if bx0 < 0:
                shift = -bx0 + 4
                bx0 += shift; bx1 += shift
                self.canvas.move(text_id, shift, 0)
            if bx1 > width:
                shift = bx1 - width + 4
                bx0 -= shift; bx1 -= shift
                self.canvas.move(text_id, -shift, 0)
            if by0 < 0:
                shift = -by0 + 4
                by0 += shift; by1 += shift
                self.canvas.move(text_id, 0, shift)
            if by1 > height:
                shift = by1 - height + 4
                by0 -= shift; by1 -= shift
                self.canvas.move(text_id, 0, -shift)
            chip = self._rounded(bx0, by0, bx1 - bx0, by1 - by0, 8, BG_CHIP, color, 2)
            self.canvas.tag_lower(chip, text_id)

        if status_text:
            self._draw_status(status_text, width, height, "#8fd3ff")
        if warning:
            self._draw_warning(warning, width, height)

    def _draw_status(self, text, width, height, color):
        tid = self.canvas.create_text(width / 2, 18, text=text, anchor="n", fill=color,
                                      font=self.status_font)
        bbox = self.canvas.bbox(tid)
        if bbox:
            chip = self._rounded(bbox[0] - 12, bbox[1] - 6, bbox[2] - bbox[0] + 24,
                                 bbox[3] - bbox[1] + 12, 8, BG_CHIP, "#2b3a52", 1)
            self.canvas.tag_lower(chip, tid)

    def _draw_warning(self, text, width, height):
        tid = self.canvas.create_text(width / 2, height - 60, text=text, anchor="n",
                                      fill="#ffd7d7", font=self.status_font)
        bbox = self.canvas.bbox(tid)
        if bbox:
            chip = self._rounded(bbox[0] - 16, bbox[1] - 8, bbox[2] - bbox[0] + 32,
                                 bbox[3] - bbox[1] + 16, 10, "#2a1216", "#ff5d5d", 2)
            self.canvas.tag_lower(chip, tid)

    def hide(self):
        self.win.withdraw()

    def destroy(self):
        try:
            self.win.destroy()
        except Exception:
            pass
