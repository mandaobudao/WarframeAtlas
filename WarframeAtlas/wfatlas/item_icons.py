"""物品图标识别：用公开 CDN 图标建立感知哈希库，按图标匹配物品。

图标形状与亮度无关，暗卡也能识别。全程只读截图和公开图片，不接触游戏数据。
"""

import json
import os
import urllib.request

from . import config, logutil

HASH_FILE = os.path.join(config.DATA_DIR, "icon_hashes.json")
ICON_DIR = os.path.join(config.CACHE_DIR, "icons")
UA = {"User-Agent": "Mozilla/5.0 WarframeAtlas"}
MAX_DISTANCE = 12
MASTERABLE_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护",
                   "守护武器", "曲翼枪械", "曲翼近战"}


def dhash(image, size=8):
    """64 位差值哈希，对亮度变化和缩放不敏感。"""
    import numpy as np

    gray = image.convert("L").resize((size + 1, size))
    arr = np.asarray(gray, dtype=np.int16)
    bits = 0
    for value in (arr[:, 1:] > arr[:, :-1]).flatten():
        bits = (bits << 1) | int(value)
    return bits


def hamming(a, b):
    return bin(a ^ b).count("1")


class ItemIconLibrary:
    def __init__(self, catalog):
        self.catalog = catalog
        self.icons = {}
        self._load()

    def _load(self):
        try:
            with open(HASH_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        for item_id, value in (data or {}).items():
            if item_id in self.catalog.by_id:
                try:
                    self.icons[item_id] = int(value)
                except (TypeError, ValueError):
                    continue

    def ready(self):
        return len(self.icons) > 50

    def build(self, progress=None):
        """并发下载可精通物品的图标并更新哈希库，返回新增数量。"""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from PIL import Image

        try:
            with open(os.path.join(config.ASSET_DIR, "icons.json"), "r", encoding="utf-8") as f:
                urls = json.load(f)
        except Exception:
            return 0
        os.makedirs(ICON_DIR, exist_ok=True)
        targets = [it for it in self.catalog.items
                   if it.get("uid") in urls and it.get("cat") in MASTERABLE_CATS]

        def fetch(item):
            uid = item["uid"]
            path = os.path.join(ICON_DIR, uid.replace("/", "_") + ".png")
            if item["id"] in self.icons and os.path.exists(path):
                return 0
            try:
                if not os.path.exists(path):
                    request = urllib.request.Request(urls[uid], headers=UA)
                    with urllib.request.urlopen(request, timeout=20) as resp:
                        raw = resp.read()
                    with open(path, "wb") as out:
                        out.write(raw)
                with Image.open(path) as image:
                    self.icons[item["id"]] = dhash(image.convert("RGB"))
                return 1
            except Exception as exc:
                logutil.log_exception("下载图标失败", exc)
                return 0

        added = 0
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(fetch, item) for item in targets]
            for index, future in enumerate(as_completed(futures), start=1):
                try:
                    added += future.result()
                except Exception:
                    continue
                if index % 100 == 0:
                    self.save()
                if progress and index % 50 == 0:
                    progress(index, len(targets))
        self.save()
        return added

    def save(self):
        try:
            os.makedirs(config.DATA_DIR, exist_ok=True)
            with open(HASH_FILE, "w", encoding="utf-8") as f:
                json.dump({key: str(value) for key, value in self.icons.items()}, f)
        except Exception as exc:
            logutil.log_exception("保存图标哈希失败", exc)

    def match(self, image, limit=MAX_DISTANCE):
        """返回 (条目, 汉明距离)。image 为卡片图标区域。"""
        if not self.icons:
            return None, 64
        crop = image.convert("RGB")
        width, height = crop.size
        if width > 6 and height > 6:
            crop = crop.crop((int(width * 0.08), int(height * 0.08),
                              int(width * 0.92), int(height * 0.92)))
        value = dhash(crop)
        best_item, best = None, limit + 1
        for item_id, ref in self.icons.items():
            distance = hamming(value, ref)
            if distance < best:
                best, best_item = distance, item_id
        if best_item and best <= limit:
            return self.catalog.get(best_item), best
        return None, best
