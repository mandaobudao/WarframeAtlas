"""路径、默认设置与配置读写。所有数据只落在本地磁盘，不接触游戏进程或文件。"""

import json
import os
import sys

APP_NAME = "WarframeAtlas"
APP_VERSION = "1.0.2"


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(probe)
        return True
    except Exception:
        return False


def data_dir():
    """优先使用程序目录下的 userdata（便携、可随文件夹迁移），不可写时回退本地应用数据目录。"""
    portable = os.path.join(app_dir(), "userdata")
    if _writable(portable):
        return portable
    fallback = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
    os.makedirs(fallback, exist_ok=True)
    return fallback


DATA_DIR = data_dir()
if getattr(sys, "frozen", False):
    ASSET_DIR = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)), "assets")
else:
    ASSET_DIR = os.path.join(app_dir(), "assets")
CATALOG_PATH = os.path.join(ASSET_DIR, "catalog.json")
USER_CATALOG_PATH = os.path.join(DATA_DIR, "catalog.json")
CUSTOM_ITEMS_PATH = os.path.join(DATA_DIR, "custom_items.json")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
TEMPLATE_DIR = os.path.join(DATA_DIR, "templates")
CACHE_DIR = os.path.join(DATA_DIR, "cache")

DEFAULT_SETTINGS = {
    "hotkey_toggle": "f8",
    "hotkey_calibrate": "f9",
    "hotkey_scroll": "f7",
    "scroll_notches": -2,
    "scan_interval_ms": 400,
    "scan_mode": "mastery",
    "recognition_mode": "mastery",
    "window_topmost": False,
    # F8 核对窗是否置顶；关闭后核对窗可以放到其他窗口后面
    "review_topmost": True,
    "night_mode": False,
    # 窗口是否对截图/录屏隐形：默认关闭，保证系统截屏、录屏能正常拍到程序界面
    "window_hide_from_capture": False,
    "card_dim_enabled": True,
    "dim_sensitivity": 1.0,
    "warn_no_detect_sec": 10,
    "capture_window_title": "Warframe",
    "capture_region": None,
    "scan_region_ratio": [0.04, 0.19, 0.70, 0.88],
    "mastery_region_ratio": [0.03, 0.33, 0.99, 0.92],
    "ocr_scale": 1.0,
    "inventory_ocr_scale": 0.85,
    "match_threshold": 0.86,
    "show_unknown": True,
    "overlay_font_size": 13,
    "overlay_offset_y": -8,
    "overlay_alpha": 0.94,
    "icon_match_enabled": True,
    "icon_threshold": 0.70,
    "icon_auto_mark": True,
    "strong_rec_enabled": True,
    "strong_rec_deep": True,
    # 在线模型（OpenAI 兼容视觉接口）：默认关闭，启用后所有文字识别都走在线模型
    "cloud_enabled": False,
    "cloud_base_url": "",
    "cloud_model": "",
    "cloud_api_key": "",
    "cloud_timeout": 25,
    "remember_account": "默认账号",
    "update_feed": "https://registry.npmmirror.com/warframe-items/latest",
}


def ensure_dirs():
    for d in (DATA_DIR, TEMPLATE_DIR, CACHE_DIR):
        os.makedirs(d, exist_ok=True)


def active_catalog_path():
    """优先使用用户目录下更新过的图鉴，其次使用随程序分发的版本。

    若用户目录里的图鉴比随程序分发的版本还旧（例如旧存档被恢复回来），
    直接用随程序分发的新版，避免缺条目。
    """
    if os.path.exists(USER_CATALOG_PATH):
        try:
            if (os.path.exists(CATALOG_PATH)
                    and os.path.getmtime(USER_CATALOG_PATH) < os.path.getmtime(CATALOG_PATH)):
                # 用户目录里的图鉴是旧版：直接用随程序分发的最新版覆盖掉，
                # 保证磁盘上只留一份最新最全的图鉴，不再出现旧版残留。
                import shutil
                try:
                    shutil.copyfile(CATALOG_PATH, USER_CATALOG_PATH)
                except OSError:
                    pass
                return USER_CATALOG_PATH if os.path.exists(USER_CATALOG_PATH) else CATALOG_PATH
        except OSError:
            pass
        return USER_CATALOG_PATH
    return CATALOG_PATH


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            settings.update(json.load(f) or {})
    except Exception:
        pass
    return settings


def save_settings(settings):
    ensure_dirs()
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def save_json_atomic(path, payload):
    ensure_dirs()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
