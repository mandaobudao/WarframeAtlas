"""截图巡检用的滚轮模拟：只向游戏窗口发送滚轮与定位光标，不读取、不修改游戏数据。

仅在本工具“自动巡检”按钮开启期间使用，玩家可以随时停止。
"""

import ctypes
import time
from ctypes import wintypes

MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_NEXT = 0x22  # PageDown


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("mi", _MOUSEINPUT)]


def _scroll_point(hwnd):
    """取窗口左侧列表区域的一个稳定落点，避免落在右侧详情立绘上。"""
    user32 = ctypes.windll.user32
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    point = wintypes.POINT(int(rect.right * 0.3), int(rect.bottom * 0.5))
    if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return None
    return point.x, point.y


def wheel(notches):
    """发送一次滚轮事件，notches 为负表示向下。"""
    user32 = ctypes.windll.user32
    data = int(notches * WHEEL_DELTA) & 0xFFFFFFFF
    event = _INPUT()
    event.type = INPUT_MOUSE
    event.mi = _MOUSEINPUT(0, 0, data, MOUSEEVENTF_WHEEL, 0, None)
    return user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_INPUT)) == 1


def scroll(hwnd, notches=-5, settle=0.5):
    """后台滚轮：直接向游戏窗口投递 WM_MOUSEWHEEL，不移动光标，避免悬停弹出说明文字。"""
    if not hwnd:
        return False
    point = _scroll_point(hwnd)
    if not point:
        return False
    user32 = ctypes.windll.user32
    WM_MOUSEWHEEL = 0x020A
    wparam = (int(notches * WHEEL_DELTA) & 0xFFFF) << 16
    lparam = ((point[1] & 0xFFFF) << 16) | (point[0] & 0xFFFF)
    user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)
    time.sleep(settle)
    return True


def page_down(hwnd, settle=0.5):
    """后台 PageDown：投递键盘消息，同样不移动光标。"""
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    user32.PostMessageW(hwnd, 0x0100, VK_NEXT, 0)  # WM_KEYDOWN
    time.sleep(0.06)
    user32.PostMessageW(hwnd, 0x0101, VK_NEXT, 0)  # WM_KEYUP
    time.sleep(settle)
    return True


def wheel_cursor(hwnd, notches=-5, settle=0.5):
    """前台真实滚轮：鼠标临时移到列表区发送滚轮后立刻还原，避免悬停弹出说明文字。"""
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    point = _scroll_point(hwnd)
    if not point:
        return False
    old = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(point[0], point[1])
    time.sleep(0.04)
    ok = wheel(notches)
    user32.SetCursorPos(old.x, old.y)
    time.sleep(settle)
    return ok


def advance(hwnd, method="wheel", notches=-5):
    """按指定方式滚动一屏。"""
    if method == "pagedown":
        return page_down(hwnd)
    if method == "wheel_cursor":
        return wheel_cursor(hwnd, notches)
    return scroll(hwnd, notches)
