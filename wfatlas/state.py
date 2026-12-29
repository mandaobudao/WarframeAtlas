"""玩家本地图鉴状态存储：未获得 / 已获得 / 已精通 / 已完全收集。

只读写本地 JSON 文件，不读取游戏文件、不注入进程、不发送任何游戏输入。
"""

import json
import os
import time

from . import config

STATUS_UNKNOWN = 0   # 未获得
STATUS_OWNED = 1     # 已获得（未精通）
STATUS_MASTERED = 2  # 已精通 / 已收集完成

RELIC_STATES = ("完整", "优良", "无瑕", "光辉")

STATUS_LABEL = {
    STATUS_UNKNOWN: "未获得",
    STATUS_OWNED: "已获得",
    STATUS_MASTERED: "已精通",
}

STATUS_COLOR = {
    STATUS_UNKNOWN: "#7a8699",
    STATUS_OWNED: "#e2a33c",
    STATUS_MASTERED: "#3fbf7f",
}


class State:
    def __init__(self, path=None):
        self.path = path or config.STATE_PATH
        self.data = {"version": 1, "current": "默认账号", "accounts": {}}
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if isinstance(payload, dict) and "accounts" in payload:
                self.data = payload
        except Exception:
            pass
        if not self.data.get("accounts"):
            self.data["accounts"] = {"默认账号": self._empty_account()}
        if self.data.get("current") not in self.data["accounts"]:
            self.data["current"] = next(iter(self.data["accounts"]))
        for account in self.data["accounts"].values():
            account.setdefault("status", {})
            account.setdefault("favorites", [])
            account.setdefault("quantities", {})
            account.setdefault("arcanes", {})
            account.setdefault("updated", time.time())

    @staticmethod
    def _empty_account():
        return {"status": {}, "favorites": [], "quantities": {}, "arcanes": {},
                "updated": time.time()}

    @property
    def current(self):
        return self.data["current"]

    @property
    def account(self):
        return self.data["accounts"][self.current]

    def accounts(self):
        return list(self.data["accounts"].keys())

    def switch_account(self, name):
        if name in self.data["accounts"]:
            self.data["current"] = name
            self.save()

    def create_account(self, name):
        if name and name not in self.data["accounts"]:
            self.data["accounts"][name] = self._empty_account()
            self.data["current"] = name
            self.save()
            return True
        return False

    def get_status(self, item_id):
        return int(self.account["status"].get(item_id, STATUS_UNKNOWN))

    def statuses(self):
        return self.account["status"]

    def set_status(self, item_id, status, save=True):
        status = int(status)
        if status == STATUS_UNKNOWN:
            self.account["status"].pop(item_id, None)
            self.account.setdefault("quantities", {}).pop(item_id, None)
            self.account.setdefault("arcanes", {}).pop(item_id, None)
        else:
            self.account["status"][item_id] = status
        self.account["updated"] = time.time()
        if save:
            self.save()

    def bulk_set(self, item_ids, status, save=True):
        for item_id in item_ids:
            if int(status) == STATUS_UNKNOWN:
                self.account["status"].pop(item_id, None)
                self.account.setdefault("quantities", {}).pop(item_id, None)
                self.account.setdefault("arcanes", {}).pop(item_id, None)
            else:
                self.account["status"][item_id] = int(status)
        self.account["updated"] = time.time()
        if save:
            self.save()

    def get_quantity(self, item_id):
        try:
            return max(0, int(self.account.setdefault("quantities", {}).get(item_id, 0)))
        except (TypeError, ValueError):
            return 0

    def set_quantity(self, item_id, quantity, save=True):
        quantities = self.account.setdefault("quantities", {})
        quantity = max(0, int(quantity))
        if quantity:
            quantities[item_id] = quantity
        else:
            quantities.pop(item_id, None)
        self.account["updated"] = time.time()
        if save:
            self.save()

    # ---------- 遗物：同一遗物按完整/优良/无瑕/光辉分别计数 ----------
    def get_relic_count(self, item_id, state_name):
        return self.get_quantity(f"{item_id}|{state_name}")

    def set_relic_count(self, item_id, state_name, quantity, save=True):
        self.set_quantity(f"{item_id}|{state_name}", quantity, save=save)

    def relic_total(self, item_id):
        return sum(self.get_relic_count(item_id, name) for name in RELIC_STATES)

    # ---------- 赋能：按等级（0~5）分别记录持有数量 ----------
    def get_arcane_stacks(self, item_id):
        """返回 {等级: 数量}，例如 {5: 2, 3: 1}。"""
        raw = self.account.setdefault("arcanes", {}).get(item_id) or {}
        out = {}
        for key, value in raw.items():
            try:
                rank = max(0, min(5, int(key)))
                count = max(0, int(value))
            except (TypeError, ValueError):
                continue
            if count:
                out[rank] = out.get(rank, 0) + count
        return out

    def get_arcane_total(self, item_id):
        return sum(self.get_arcane_stacks(item_id).values())

    def get_arcane_max_rank(self, item_id):
        stacks = self.get_arcane_stacks(item_id)
        return max(stacks) if stacks else 0

    def set_arcane_stacks(self, item_id, stacks, save=True):
        clean = {}
        for rank, count in (stacks or {}).items():
            try:
                rank = max(0, min(5, int(rank)))
                count = max(0, int(count))
            except (TypeError, ValueError):
                continue
            if count:
                clean[str(rank)] = count
        arcanes = self.account.setdefault("arcanes", {})
        if clean:
            arcanes[item_id] = clean
            if self.get_status(item_id) < STATUS_OWNED:
                self.account["status"][item_id] = STATUS_OWNED
        else:
            arcanes.pop(item_id, None)
        self.account["updated"] = time.time()
        if save:
            self.save()

    def merge_arcane_stacks(self, item_id, stacks, save=True):
        """同一屏重复扫描时取每个等级数量的较大值，避免重复叠加。"""
        current = self.get_arcane_stacks(item_id)
        for rank, count in (stacks or {}).items():
            try:
                rank = max(0, min(5, int(rank)))
                count = max(0, int(count))
            except (TypeError, ValueError):
                continue
            if count > current.get(rank, 0):
                current[rank] = count
        self.set_arcane_stacks(item_id, current, save=save)

    def favorites(self):
        return set(self.account.get("favorites", []))

    def toggle_favorite(self, item_id):
        favs = self.account.setdefault("favorites", [])
        if item_id in favs:
            favs.remove(item_id)
        else:
            favs.append(item_id)
        self.save()
        return item_id in favs

    def counts(self, catalog):
        """统计可精通装备（战甲 / 武器 / 守护 / 曲翼等）的获得与精通进度。

        图鉴里还有大量掉落物、MOD、资源、部件、遗物等不能“精通”的条目，
        不能算进分母，否则已完成度会被这几千件非装备条目稀释。
        """
        from .mastery_scan import MASTERABLE_CATS
        items = [it for it in catalog.items if (it.get("cat") or "") in MASTERABLE_CATS]
        total = len(items)
        owned = mastered = 0
        for it in items:
            st = self.get_status(it["id"])
            if st >= STATUS_OWNED:
                owned += 1
            if st >= STATUS_MASTERED:
                mastered += 1
        return {"total": total, "owned": owned, "mastered": mastered}

    def clear_current(self):
        """清空当前账号的全部图鉴数据（状态、数量、赋能、收藏），保留账号与文件本身。"""
        acc = self.account
        acc["status"] = {}
        acc["quantities"] = {}
        acc["arcanes"] = {}
        acc["favorites"] = []
        acc["updated"] = time.time()
        self.save()

    def save(self):
        config.save_json_atomic(self.path, self.data)

    def export_to(self, path):
        config.save_json_atomic(path, self.data)

    def import_from(self, path):
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if isinstance(payload, dict) and "accounts" in payload:
            for name, acc in payload["accounts"].items():
                acc.setdefault("status", {})
                acc.setdefault("favorites", [])
                acc.setdefault("quantities", {})
                acc.setdefault("arcanes", {})
                acc.setdefault("updated", time.time())
                self.data["accounts"][name] = acc
            self.save()
            return len(payload["accounts"])
        raise ValueError("不是有效的图鉴状态文件")
