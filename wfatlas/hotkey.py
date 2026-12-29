"""全局快捷键：系统热键 + Raw Input 监听 + 只读按键轮询（三重，全部只读）。

三条路径都只是询问 Windows 的输入状态或接收系统广播的键盘事件，
不注入游戏进程、不读取游戏内存、不修改任何游戏数据。
游戏全屏独占、或以管理员权限运行时，系统热键常常送不到普通权限程序，
因此额外使用 Raw Input 与按键轮询保证快捷键可用。
"""

import ctypes
import os
import threading
import time
from ctypes import wintypes

from . import logutil

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_INPUT = 0x00FF
WM_QUIT = 0x0012
WM_DESTROY = 0x0002
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEKEYBOARD = 1
RI_KEY_BREAK = 0x01
HWND_MESSAGE = wintypes.HWND(-3)

VK_MAP = {
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "pause": 0x13, "scrolllock": 0x91, "space": 0x20, "tab": 0x09,
}

POLL_INTERVAL = 0.05
REPEAT_GUARD = 0.3
POLL_KEYS = list(range(8, 255))


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT),
                ("usUsage", wintypes.USHORT),
                ("dwFlags", wintypes.DWORD),
                ("hwndTarget", wintypes.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD),
                ("dwSize", wintypes.DWORD),
                ("hDevice", wintypes.HANDLE),
                ("wParam", wintypes.WPARAM)]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", wintypes.USHORT),
                ("Flags", wintypes.USHORT),
                ("Reserved", wintypes.USHORT),
                ("VKey", wintypes.USHORT),
                ("Message", wintypes.UINT),
                ("ExtraInformation", wintypes.ULONG)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_ushort
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
user32.GetRawInputData.restype = wintypes.UINT
user32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID,
                                   ctypes.POINTER(wintypes.UINT), wintypes.UINT]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def vk_name(vk):
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x41 <= vk <= 0x5A:
        return chr(vk).lower()
    special = {0x08: "back", 0x09: "tab", 0x0D: "enter", 0x1B: "esc", 0x20: "space",
               0x21: "pageup", 0x22: "pagedown", 0x23: "end", 0x24: "home",
               0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
               0x2D: "insert", 0x2E: "delete", 0x13: "pause", 0x91: "scrolllock",
               0x5B: "win", 0x5C: "win", 0xA0: "shift", 0xA1: "shift",
               0xA2: "ctrl", 0xA3: "ctrl", 0xA4: "alt", 0xA5: "alt",
               0xB0: "media_next", 0xB1: "media_prev", 0xB2: "media_stop",
               0xB3: "media_play", 0xAD: "mute", 0xAE: "vol_down", 0xAF: "vol_up"}
    return special.get(vk) or f"vk{vk:02x}"


def parse_hotkey(spec):
    """解析形如 'f8' 或 'ctrl+alt+k' 的快捷键。"""
    if not spec:
        return None
    mods = MOD_NOREPEAT
    key = None
    for part in str(spec).lower().split("+"):
        part = part.strip()
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part == "win":
            mods |= MOD_WIN
        elif part:
            key = part
    if not key:
        return None
    if key in VK_MAP:
        vk = VK_MAP[key]
    elif len(key) == 1:
        vk = ord(key.upper())
    else:
        return None
    return mods, vk


class HotkeyManager(threading.Thread):
    def __init__(self, bindings, on_error=None, on_ready=None):
        """bindings: {'f8': callback}，键名需是 parse_hotkey 支持的写法。"""
        super().__init__(daemon=True)
        self.bindings = dict(bindings)
        self.on_error = on_error
        self.on_ready = on_ready
        self.thread_id = None
        self.failures = []
        self._stop_event = threading.Event()
        self._last_fire = {}
        self._prev = {}
        self._specs = []
        self._specs_by_index = {}
        self._hwnd = None
        self._wndproc_ref = None
        self._detected = 0
        self._logged = 0

    def run(self):
        try:
            self._run()
        except Exception as exc:
            logutil.log_exception("热键线程异常崩溃", exc)

    # ---------- 主线程：注册系统热键 + Raw Input + 轮询 ----------
    def _run(self):
        self.thread_id = kernel32.GetCurrentThreadId()
        logutil.log(f"热键线程启动 thread_id={self.thread_id} 管理员权限={'是' if is_admin() else '否'}")

        registered = {}
        for spec in self.bindings:
            parsed = parse_hotkey(spec)
            if parsed:
                self._specs.append((spec, parsed[0], parsed[1]))
            else:
                self.failures.append((spec, "格式不支持"))
                logutil.log(f"注册失败 {spec!r}：格式不支持")

        for index, spec in enumerate([s for s, _, _ in self._specs], start=1):
            mods, vk = parse_hotkey(spec)
            if user32.RegisterHotKey(None, index, mods, vk):
                registered[index] = spec
                self._specs_by_index[index] = spec
                logutil.log(f"注册成功 {spec} (id={index} vk={vk})")
            else:
                error = ctypes.get_last_error()
                self.failures.append((spec, f"系统热键被占用，错误码 {error}"))
                logutil.log(f"注册失败 {spec} 错误码={error}")

        if self.failures and self.on_error:
            self.on_error(self.failures)
        elif self.on_ready and registered:
            self.on_ready(list(self.bindings.keys()))

        self._setup_raw_input()

        poller = threading.Thread(target=self._poll_loop, daemon=True)
        poller.start()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                index = int(msg.wParam)
                spec = self._specs_by_index.get(index)
                if spec:
                    logutil.log(f"收到系统热键 {spec}")
                    self._fire(spec, "hotkey")
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        self._stop_event.set()
        logutil.log("热键线程退出")
        for index in registered:
            user32.UnregisterHotKey(None, index)

    # ---------- Raw Input：接收系统广播的键盘事件 ----------
    def _setup_raw_input(self):
        try:
            hinst = kernel32.GetModuleHandleW(None)
            self._wndproc_ref = WNDPROC(self._wnd_proc)
            class_name = f"WFAtlasRaw{os.getpid()}"
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            if not user32.RegisterClassW(ctypes.byref(wc)):
                logutil.log(f"Raw Input 窗口类注册失败 错误码={ctypes.get_last_error()}")
                return False
            hwnd = user32.CreateWindowExW(0, class_name, "wfatlas-input", 0,
                                          0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
            if not hwnd:
                logutil.log(f"Raw Input 窗口创建失败 错误码={ctypes.get_last_error()}")
                return False
            rid = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd)
            if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1,
                                                  ctypes.sizeof(RAWINPUTDEVICE)):
                logutil.log(f"Raw Input 注册失败 错误码={ctypes.get_last_error()}")
                return False
            self._hwnd = hwnd
            logutil.log("Raw Input 键盘监听已就绪")
            return True
        except Exception as exc:
            logutil.log_exception("Raw Input 初始化失败", exc)
            return False

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_INPUT:
            try:
                self._read_raw(lparam)
            except Exception as exc:
                logutil.log_exception("WM_INPUT 处理失败", exc)
        elif msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _read_raw(self, lparam):
        header_size = ctypes.sizeof(RAWINPUTHEADER)
        size = wintypes.UINT(0)
        if user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), header_size):
            return
        if not size.value:
            return
        buf = ctypes.create_string_buffer(size.value)
        got = user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(size), header_size)
        if not got or got == 0xFFFFFFFF or got != size.value:
            return
        header = ctypes.cast(buf, ctypes.POINTER(RAWINPUTHEADER)).contents
        if header.dwType != RIM_TYPEKEYBOARD:
            return
        addr = ctypes.c_void_p(ctypes.addressof(buf) + header_size)
        kb = ctypes.cast(addr, ctypes.POINTER(RAWKEYBOARD)).contents
        if kb.Flags & RI_KEY_BREAK:
            return
        vk = int(kb.VKey)
        if vk in (0, 0xFF):
            return
        self._on_key_down(vk, "raw")

    # ---------- 轮询：只读键盘状态 ----------
    def _poll_loop(self):
        logutil.log(f"按键轮询兜底已启动（监视 {len(POLL_KEYS)} 个键位）")
        last_beat = time.monotonic()
        while not self._stop_event.is_set():
            for vk in POLL_KEYS:
                pressed = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                if pressed and not self._prev.get(vk, False):
                    self._on_key_down(vk, "poll")
                self._prev[vk] = pressed
            now = time.monotonic()
            if now - last_beat >= 60:
                last_beat = now
                logutil.log(f"轮询心跳：累计检测按键 {self._detected} 次")
            time.sleep(POLL_INTERVAL)

    # ---------- 公共 ----------
    def _on_key_down(self, vk, source):
        self._detected += 1
        name = vk_name(vk)
        if self._logged < 300:
            self._logged += 1
            logutil.log(f"检测到按键 {name} (vk=0x{vk:02x}) 来源={source}")
        for spec, mods, bind_vk in self._specs:
            if bind_vk != vk:
                continue
            if not self._mods_ok(mods):
                continue
            self._fire(spec, source)

    def _mods_ok(self, mods):
        if mods & MOD_CONTROL and not user32.GetAsyncKeyState(0x11) & 0x8000:
            return False
        if mods & MOD_ALT and not user32.GetAsyncKeyState(0x12) & 0x8000:
            return False
        if mods & MOD_SHIFT and not user32.GetAsyncKeyState(0x10) & 0x8000:
            return False
        if mods & MOD_WIN and not (
                user32.GetAsyncKeyState(0x5B) & 0x8000 or user32.GetAsyncKeyState(0x5C) & 0x8000):
            return False
        return True

    def _fire(self, spec, source):
        """多条路径可能同时命中同一次按键，用时间戳去重。"""
        if spec not in self.bindings:
            return
        now = time.monotonic()
        if now - self._last_fire.get(spec, 0.0) < REPEAT_GUARD:
            return
        self._last_fire[spec] = now
        logutil.log(f"触发快捷键 {spec}（来源={source}）")
        try:
            self.bindings[spec]()
        except Exception as exc:
            logutil.log_exception(f"快捷键回调异常（{source}）", exc)

    def stop(self):
        self._stop_event.set()
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        self.join(timeout=1.0)
