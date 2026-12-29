"""屏幕截图与游戏窗口定位（只读屏幕像素，不读取游戏内存、不注入进程）。"""

import ctypes
import os
from ctypes import wintypes

from PIL import ImageGrab

user32 = ctypes.WinDLL("user32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)

user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

# 是否让本程序窗口对截图/录屏隐形；默认 False，允许用户正常截屏与录屏。
# 打开后窗口只会从屏幕捕获里消失（防止识别时扫到自己的界面），不接触游戏进程或数据。
_hide_from_capture = False
_capture_windows = []
# 始终对截图/录屏隐形的窗口（程序自己的标注层：防止“已精通/已获得/未获得”等
# 标注文字被截进画面，挡住或干扰物品名称识别）
_always_hidden_windows = []


def _apply_capture_affinity(window):
    window.update_idletasks()
    hwnd = int(window.wm_frame(), 16)
    user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if _hide_from_capture else WDA_NONE)


def _apply_always_hidden(window):
    window.update_idletasks()
    hwnd = int(window.wm_frame(), 16)
    user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)


def hide_from_capture_always(window):
    """让该窗口始终不出现在截图/录屏里（标注层专用，不受顶部开关影响）。"""
    if window not in _always_hidden_windows:
        _always_hidden_windows.append(window)
    try:
        _apply_always_hidden(window)
    except Exception:
        pass


def set_hide_from_capture(enabled):
    """全局开关：窗口是否对截图/录屏隐形。切换后立刻应用到已登记的所有窗口。"""
    global _hide_from_capture
    _hide_from_capture = bool(enabled)
    for window in list(_capture_windows):
        if window in _always_hidden_windows:
            continue
        try:
            _apply_capture_affinity(window)
        except Exception:
            try:
                _capture_windows.remove(window)
            except ValueError:
                pass


def exclude_from_capture(window):
    """登记本程序窗口：开关打开时不出现在截图/录屏里，关闭时照常可截屏。

    只影响截图/录屏，窗口在屏幕上照常显示，不接触游戏进程或数据。
    标注层已在 always 列表里的，始终保持隐形。
    """
    if window in _always_hidden_windows:
        try:
            _apply_always_hidden(window)
        except Exception:
            pass
        return
    if window not in _capture_windows:
        _capture_windows.append(window)
    try:
        _apply_capture_affinity(window)
    except Exception:
        pass


def set_dpi_aware():
    """声明 DPI 感知，保证截图坐标与叠加层坐标一致。"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        return
    except Exception:
        pass
    try:
        shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def _window_title(hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


_cached_hwnd = None
_NON_GAME_CLASS = ("chrome_widgetwin", "mozillawindowclass", "applicationframe",
                   "notepad", "cabinetwclass", "workerw")


def find_game_window(title_sub="Warframe"):
    """按标题/窗口类查找游戏窗口，返回句柄。

    优先精确匹配标题；模糊匹配时排除浏览器等窗口并选面积最大的候选。
    找到后缓存句柄，避免每次枚举因 Z 序变化而跳到副屏的其它窗口。
    """
    global _cached_hwnd
    needle = (title_sub or "Warframe").lower()
    if _cached_hwnd and user32.IsWindow(_cached_hwnd) and not user32.IsIconic(_cached_hwnd):
        cls = _window_class(_cached_hwnd).strip().lower()
        title = _window_title(_cached_hwnd).strip().lower()
        if (needle in title or needle in cls) and not cls.startswith(_NON_GAME_CLASS):
            return _cached_hwnd
    exact = []
    fuzzy = []
    my_pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == my_pid:
            return True
        title = _window_title(hwnd).strip().lower()
        cls = _window_class(hwnd).strip().lower()
        if cls.startswith(_NON_GAME_CLASS):
            return True
        if title == needle or cls == needle:
            exact.append(hwnd)
            return False
        if needle in title or needle in cls:
            fuzzy.append(hwnd)
        return True

    user32.EnumWindows(enum_proc, 0)

    def area(h):
        rect = wintypes.RECT()
        if not user32.GetWindowRect(h, ctypes.byref(rect)):
            return 0
        return max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)

    chosen = exact[0] if exact else (max(fuzzy, key=area) if fuzzy else None)
    _cached_hwnd = chosen
    return chosen


def client_rect_screen(hwnd):
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    pt = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return (pt.x, pt.y, pt.x + rect.right, pt.y + rect.bottom)


def grab(bbox):
    """截取屏幕指定区域（物理像素），返回 PIL 图像。"""
    return ImageGrab.grab(bbox=tuple(int(v) for v in bbox), all_screens=True)


def target_region(settings):
    """返回当前应截图的区域：优先使用用户手动指定的区域，否则取游戏窗口客户区。"""
    region = settings.get("capture_region")
    if region and len(region) == 4:
        return tuple(region), None
    hwnd = find_game_window(settings.get("capture_window_title") or "Warframe")
    if not hwnd:
        return None, None
    return client_rect_screen(hwnd), hwnd
