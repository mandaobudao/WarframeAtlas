"""物品图片缓存：按需从公开 CDN 下载图标并落盘，不读取任何游戏资源文件。"""

import hashlib
import os
import threading
import urllib.request

from . import config


class ImageCache:
    def __init__(self):
        self.dir = os.path.join(config.CACHE_DIR, "icons")
        os.makedirs(self.dir, exist_ok=True)
        self._inflight = set()
        self._lock = threading.Lock()

    def path_for(self, url):
        return os.path.join(self.dir, hashlib.md5(url.encode("utf-8")).hexdigest() + ".png")

    def fetch(self, url, callback):
        """callback(path) 在后台线程触发；界面更新需自行切回主线程。"""
        if not url:
            callback(None)
            return
        path = self.path_for(url)
        if os.path.exists(path):
            callback(path)
            return
        with self._lock:
            if url in self._inflight:
                return
            self._inflight.add(url)

        def work():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = resp.read()
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)
                callback(path)
            except Exception:
                callback(None)
            finally:
                with self._lock:
                    self._inflight.discard(url)

        threading.Thread(target=work, daemon=True).start()
