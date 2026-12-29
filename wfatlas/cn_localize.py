"""国服（WeGame）名称匹配。

图鉴目录已使用国服客户端中文名（含“圣装”“设计图”），
这里负责：清理 OCR 误字、去空格、精确/前缀/包含匹配，以及用户手动绑定别名。

用户可在 userdata/aliases.json 补充 {"截图里的名字": "目录条目ID"}。
"""

import io
import json
import os

from . import config
from .catalog import normalize

# 游戏字体下 OCR 的高频误字（只用于比对，不修改界面显示文本）
OCR_FIXES = {
    "设讠图": "设计图",
    "枪枧": "枪机",
    "神烃": "神经",
    "光完": "光元",
    "圣宿": "圣装",
    "圣蛇": "圣装",
    "土装": "圣装",
    "圣震": "圣装",
    "圣裝": "圣装",
    "律徊": "徘徊",
    "天刀": "天薙刀",
}


class CnLocalizer:
    def __init__(self, catalog):
        self.catalog = catalog
        self.user_aliases = {}
        self._load_user_aliases()
        self.normal = {}
        self.first = {}
        self._build_index()

    def _load_user_aliases(self):
        path = os.path.join(config.DATA_DIR, "aliases.json")
        try:
            with io.open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.user_aliases = data
        except Exception:
            self.user_aliases = {}

    def save_user_alias(self, cn_name, item_id):
        self.user_aliases[cn_name] = item_id
        config.save_json_atomic(os.path.join(config.DATA_DIR, "aliases.json"), self.user_aliases)
        self._build_index()

    def remove_user_alias(self, cn_name):
        if cn_name in self.user_aliases:
            del self.user_aliases[cn_name]
            config.save_json_atomic(os.path.join(config.DATA_DIR, "aliases.json"), self.user_aliases)
            self._build_index()

    @staticmethod
    def clean(text):
        if not text:
            return ""
        text = text.replace(" ", "").replace("　", "")
        for wrong, right in OCR_FIXES.items():
            text = text.replace(wrong, right)
        return text

    def _build_index(self):
        self.normal = {}
        self.first = {}
        for item in self.catalog.items:
            base = normalize(item.get("zh") or "")
            if not base:
                continue
            for key in {base, base.replace("设计图", "")}:
                if key:
                    self.normal.setdefault(key, []).append(item)
                    self.first.setdefault(key[0], []).append((key, item))
        for cn, item_id in self.user_aliases.items():
            item = self.catalog.get(item_id)
            if item:
                key = normalize(cn)
                if key:
                    self.normal.setdefault(key, []).append(item)
                    self.first.setdefault(key[0], []).append((key, item))

    def lookup(self, raw_text):
        key = normalize(self.clean(raw_text))
        if len(key) < 2:
            return None
        for candidate in (key, key.replace("设计图", "")):
            hits = self.normal.get(candidate)
            if hits:
                return hits[0]

        best, best_len = None, 0
        for name, item in self.first.get(key[0], []):
            if name.startswith(key):
                if len(key) > best_len:
                    best, best_len = item, len(key)
            elif key.startswith(name):
                if len(name) > best_len:
                    best, best_len = item, len(name)
        if best is not None and best_len >= max(3, int(len(key) * 0.6)):
            return best
        return None
