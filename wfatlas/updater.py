"""图鉴数据更新：从踩蘑菇公开数据同步国服物品。

仅访问公开的静态数据文件，不访问游戏目录、不读取游戏进程。
"""

import json
import os
import urllib.request

from . import config
from .cn_builder import build

UA = {"User-Agent": "Mozilla/5.0"}
BASE = "https://data-resource.caimogu.cc/warframe/game_data"
FILES = {
    "data": f"{BASE}/data.min.json",
    "zh": f"{BASE}/zh.json",
}


def local_version():
    try:
        with open(config.active_catalog_path(), "r", encoding="utf-8") as f:
            meta = json.load(f)
        return meta.get("packageVersion") or "未知"
    except Exception:
        return "未知"


def check():
    """返回本地数据版本与数据来源说明。彩蘑菇为静态数据，无法预知远端版本号。"""
    return {"local": local_version(), "latest": "以实时下载为准", "newer": True,
            "source": "踩蘑菇 warframe.caimogu.cc"}


def _download(url, path, progress=None, label=""):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as resp, open(path, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(0.1 + 0.8 * (done / total if total else 0),
                         f"{label} {done // 1024}/{total // 1024 if total else '?'} KB")


def download_and_rebuild(progress=None):
    work = os.path.join(config.DATA_DIR, "update")
    os.makedirs(work, exist_ok=True)
    data_path = os.path.join(work, "cmg_data.json")
    zh_path = os.path.join(work, "cmg_zh.json")
    _download(FILES["data"], data_path, progress, "物品数据")
    _download(FILES["zh"], zh_path, progress, "中文语言表")
    if progress:
        progress(0.95, "重建图鉴目录…")
    info = build(data_path, zh_path, config.USER_CATALOG_PATH)
    if progress:
        progress(1.0, "更新完成")
    return info
