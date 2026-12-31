"""离线图鉴目录：加载、索引、检索。"""

import json
import os
import re
import unicodedata

from . import config

PRIME_PREFIX = "圣装"
PART_PRIME_CAT = "圣装部件"
PART_NORMAL_CAT = "普通部件"
# 可以判定“部件跟随母体精通”的分类
MASTER_PARENT_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护",
                      "守护武器", "曲翼", "曲翼枪械", "曲翼近战"}


def is_prime_part(item):
    """圣装部件：分类为部件且名称以“圣装”开头。"""
    return (item.get("cat") == "部件"
            and (item.get("zh") or "").startswith(PRIME_PREFIX))


def display_cat(item):
    """界面展示分类：把部件拆成“普通部件 / 圣装部件”两个独立列表。"""
    if item.get("cat") != "部件":
        return item.get("cat") or ""
    return PART_PRIME_CAT if is_prime_part(item) else PART_NORMAL_CAT

# OCR 常见形近字：比对前统一，避免“冰凇”被读成“冰松”就匹配不上
CONFUSABLE = {"凇": "松", "恶": "噩", "量": "噩", "覃": "蕈", "茸": "蕈", "茹": "菇",
              "菈": "拉"}


def group_prime(items):
    """同名普通条目在前、圣装条目紧随其后；其余条目保持原有先后顺序。"""
    groups = {}
    order = []
    for item in items:
        name = item.get("zh") or item.get("en") or ""
        base = name[len(PRIME_PREFIX):].strip() if name.startswith(PRIME_PREFIX) else name
        key = (item.get("cat"), base)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    result = []
    for key in order:
        group = groups[key]
        if len(group) > 1:
            ordinary = [it for it in group if not (it.get("zh") or "").startswith(PRIME_PREFIX)]
            prime = [it for it in group if (it.get("zh") or "").startswith(PRIME_PREFIX)]
            group = ordinary + prime
        result.extend(group)
    return result


def normalize(text):
    """统一全角/半角、去空格与标点，用于 OCR 文本与条目名比对。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.lower()
    out = []
    for ch in text:
        ch = CONFUSABLE.get(ch, ch)
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff":
            out.append(ch)
    return "".join(out)


# 公开图鉴数据里少数新圣装条目未本地化（英文/半汉化）或缺战甲本体：
# 按条目 id 修成国服中文名，并补齐缺失的圣装赤影狼母本体与 linkKey，
# 保证这些部件能被识别、能在图鉴里显示并挂到母体下。
PRIME_ZH_FIXES = {
    "/Lotus/Types/Recipes/Weapons/CorvasPrimeBlueprint": "圣装黑鸦 设计图",
    "/Lotus/Types/Recipes/Weapons/WeaponParts/GalariakPrimeBladeBlueprint": "圣装加拉亚刀刃 设计图",
    "/Lotus/Types/Recipes/Weapons/WeaponParts/GalariakPrimeHandleBlueprint": "圣装加拉亚握柄 设计图",
    "/Lotus/Types/Recipes/Weapons/LarkspurPrimeBlueprint": "圣装翠雀 设计图",
    "/Lotus/Types/Recipes/Weapons/PerigalePrimeBlueprint": "圣装月面狂风 设计图",
    "/Lotus/Types/Recipes/Weapons/WeaponParts/SagekPrimeBarrelBlueprint": "圣装杀格枪管 设计图",
    "/Lotus/Types/Recipes/Weapons/WeaponParts/SagekPrimeReceiverBlueprint": "圣装杀格枪机 设计图",
    "/Lotus/Types/Recipes/Weapons/SarofangPrimeBlueprint": "圣装沙罗之牙 设计图",
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeBlueprint": "圣装赤影狼母 设计图",
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeChassisBlueprint": "圣装赤影狼母机体 设计图",
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeHelmetBlueprint": "圣装赤影狼母头部神经光元 设计图",
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeSystemsBlueprint": "圣装赤影狼母系统 设计图",
    # Odonata Prime（圣装陨蜓）与普通 Odonata（陨蜓）的蓝图为半英文名
    "/Lotus/Types/Recipes/ArchwingRecipes/PrimeArchwing/PrimeArchwingBlueprint": "圣装陨蜓 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/PrimeArchwing/PrimeArchwingChassisBlueprint": "圣装陨蜓外甲 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/PrimeArchwing/PrimeArchwingSystemsBlueprint": "圣装陨蜓系统 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/PrimeArchwing/PrimeArchwingWingsBlueprint": "圣装陨蜓机翼 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StandardArchwing/StandardArchwingBlueprint": "陨蜓 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StandardArchwing/StandardArchwingChassisBlueprint": "陨蜓外甲 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StandardArchwing/StandardArchwingSystemsBlueprint": "陨蜓系统 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StandardArchwing/StandardArchwingWingsBlueprint": "陨蜓机翼 设计图",
    # Spira / Nikana / Kavasa 项圈：蓝图名也叫成了英文
    "/Lotus/Types/Recipes/Weapons/PrimeLiDaggerBlueprint": "圣装旋刃飞刀 设计图",
    "/Lotus/Types/Recipes/Weapons/LiDaggerBlueprint": "旋刃飞刀 设计图",
    "/Lotus/Types/Recipes/Weapons/PrimeNikanaBlueprint": "圣装侍刃 设计图",
    "/Lotus/Types/Recipes/Weapons/ConvertKatanaBlueprint": "龙之侍刃 设计图",
    "/Lotus/Types/Recipes/Kubrow/Collars/PrimeKubrowCollarABlueprint": "圣装喀婆萨库狛项圈 设计图",
    # 曲翼（鞘翅 / 刺影 / 圣使）的蓝图名在公开数据里是英文，改成国服中文
    "/Lotus/Types/Recipes/ArchwingRecipes/DemolitionArchwing/DemolitionArchwingBlueprint": "鞘翅 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/DemolitionArchwing/DemolitionArchwingChassisBlueprint": "鞘翅外甲 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/DemolitionArchwing/DemolitionArchwingSystemsBlueprint": "鞘翅系统 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/DemolitionArchwing/DemolitionArchwingWingsBlueprint": "鞘翅机翼 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StealthArchwing/StealthArchwingBlueprint": "刺影 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StealthArchwing/StealthArchwingChassisBlueprint": "刺影外甲 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StealthArchwing/StealthArchwingSystemsBlueprint": "刺影系统 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/StealthArchwing/StealthArchwingWingsBlueprint": "刺影机翼 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/SupportArchwing/SupportArchwingBlueprint": "圣使 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/SupportArchwing/SupportArchwingChassisBlueprint": "圣使外甲 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/SupportArchwing/SupportArchwingSystemsBlueprint": "圣使系统 设计图",
    "/Lotus/Types/Recipes/ArchwingRecipes/SupportArchwing/SupportArchwingWingsBlueprint": "圣使机翼 设计图",
}

# 公开数据缺少曲翼本体条目（只有部件 / 设计图），按国服名称补齐，供精通配备页识别与图鉴统计
ARCHWING_BODIES = {
    "/Lotus/Powersuits/Archwing/StandardJetPack/StandardJetPack": ("陨蜓", "Odonata"),
    "/Lotus/Powersuits/Archwing/PrimeJetPack/PrimeJetPack": ("圣装陨蜓", "Odonata Prime"),
    "/Lotus/Powersuits/Archwing/DemolitionJetPack/DemolitionJetPack": ("鞘翅", "Elytron"),
    "/Lotus/Powersuits/Archwing/StealthJetPack/StealthJetPack": ("刺影", "Itzal"),
    "/Lotus/Powersuits/Archwing/SupportJetPack/SupportJetPack": ("圣使", "Amesha"),
}

# 公开数据未收录、但国服已可获取的条目（按国服名称补齐，随程序内置，不依赖用户本地文件）
EXTRA_ITEMS = [
    {"id": "extra:halvu", "uid": "", "zh": "哈尔武", "en": "", "cat": "主武器",
     "sub": "Shotgun", "mr": 0, "drops": [],
     "how": ["公开图鉴数据暂未收录该武器，具体获取方式请以游戏内资料库为准。"]},
    {"id": "extra:brysko", "uid": "", "zh": "Brysko", "en": "Brysko", "cat": "战甲",
     "desc": "更新 45.0（Tau）新增战甲，由 Albrecht Entrati 在熔城反复重铸。国服译名与技能详情以游戏内资料库为准。",
     "how": "完成 Tau 系列任务后可获得 Brysko 蓝图；也可通过熔城的任务与赏金获得。",
     "region": "熔城", "mr": 0, "drops": []},
]

VORUNA_PRIME_ID = "/Lotus/Powersuits/Werewolf/VorunaPrime"
VORUNA_PART_LINKS = {
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeChassisBlueprint":
        "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeChassisComponent",
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeHelmetBlueprint":
        "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeHelmetComponent",
    "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeSystemsBlueprint":
        "/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeSystemsComponent",
}


# 国服译名修正：安魂 Eterna 遗物在游戏内中文名为「安魂永恒遗物」（Requiem Eterna）
RELIC_ZH_FIXES = {
    "/Lotus/Types/Game/Projections/T5VoidProjectionImmortalOmniA": "安魂永恒遗物",
}

def apply_catalog_fixes(items):
    """修正公开数据里未本地化的圣装部件名，补齐缺失的圣装赤影狼母本体与 linkKey。"""
    by_id = {it.get("id"): it for it in items if it.get("id")}
    for item_id, zh in PRIME_ZH_FIXES.items():
        it = by_id.get(item_id)
        if it:
            it["zh"] = zh
    for item_id, zh in RELIC_ZH_FIXES.items():
        it = by_id.get(item_id)
        if it:
            it["zh"] = zh
    for item_id, link in VORUNA_PART_LINKS.items():
        it = by_id.get(item_id)
        if it and not it.get("linkKey"):
            it["linkKey"] = link
    main_bp = by_id.get("/Lotus/Types/Recipes/WarframeRecipes/VorunaPrimeBlueprint")
    if main_bp is not None and not main_bp.get("linkKey"):
        main_bp["linkKey"] = VORUNA_PRIME_ID
    if VORUNA_PRIME_ID not in by_id:
        items.append({
            "id": VORUNA_PRIME_ID,
            "uid": VORUNA_PRIME_ID,
            "zh": "圣装赤影狼母",
            "en": "Voruna Prime",
            "cat": "战甲",
            "sub": "Suits",
            "mr": 0,
            "drops": [],
            "how": [],
        })
    for arch_id, (zh, en) in ARCHWING_BODIES.items():
        if arch_id not in by_id:
            items.append({
                "id": arch_id,
                "uid": arch_id,
                "zh": zh,
                "en": en,
                "cat": "曲翼",
                "sub": "Archwing",
                "mr": 0,
                "drops": [],
                "how": ["集齐对应的外甲、系统、机翼后在铸造厂制作设计图获得。"],
            })
    known_zh = {it.get("zh") for it in items}
    for extra in EXTRA_ITEMS:
        if extra.get("id") in by_id or extra.get("zh") in known_zh:
            continue
        items.append(dict(extra))
    return items


class Catalog:
    def __init__(self, path=None):
        self.path = path or config.active_catalog_path()
        self.items = []
        self.by_id = {}
        self.by_cat = {}
        self.name_index = {}
        self.meta = {}
        self._component_cache = {}
        self.load()

    def load(self):
        with open(self.path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        self.meta = {
            "count": payload.get("count"),
            "gameVersion": payload.get("gameVersion"),
            "generated": payload.get("generated"),
            "source": payload.get("source"),
        }
        self.items = payload.get("items", [])
        self.items = [it for it in self.items if not self._is_noise(it)]
        apply_catalog_fixes(self.items)
        self._merge_icons()
        self._ensure_frames()
        self.by_id = {it["id"]: it for it in self.items}
        self.by_cat = {}
        self.name_index = {}
        self.relic_by_name = {}
        self._component_cache = {}
        self._parent_index = None
        for it in self.items:
            self.by_cat.setdefault(it["cat"], []).append(it)
            for field in ("zh", "en"):
                key = normalize(it.get(field))
                if key:
                    self.name_index.setdefault(key, []).append(it)
            if it.get("cat") == "遗物":
                self.relic_by_name.setdefault(it.get("zh") or "", it)
        self._load_custom_items()

    @staticmethod
    def _is_noise(item):
        """过滤语言表里混进来的“九的”这类配方残片。"""
        name = (item.get("zh") or "").strip()
        uid = item.get("uid") or ""
        if "/Recipes/" in uid and name.endswith("的") and len(name) <= 3:
            return True
        return False

    def _ensure_frames(self):
        """公开数据缺少部分战甲本体时，用其“机体 设计图”反推补上母体条目。"""
        known = set()
        for it in self.items:
            for field in ("zh", "en"):
                key = normalize(it.get(field))
                if key:
                    known.add(key)
        suffix = "机体 设计图"
        extra = []
        for it in self.items:
            if it.get("cat") != "部件":
                continue
            name = it.get("zh") or ""
            if not name.endswith(suffix):
                continue
            base = name[:-len(suffix)].strip()
            key = normalize(base)
            if not base or not key or key in known:
                continue
            uid = (it.get("uid") or "").replace("ChassisBlueprint", "")
            if self._is_noise({"zh": base, "uid": uid}):
                continue
            extra.append({
                "id": uid or f"frame:{base}",
                "uid": uid,
                "zh": base,
                "en": base,
                "cat": "战甲",
                "masterable": True,
                "drops": [],
                "how": ["该战甲由公开数据中的部件设计图合成。"],
            })
            known.add(key)
        if extra:
            self.items.extend(extra)

    def _load_custom_items(self):
        """加载用户截图中识别到、但公开数据未收录的国服特有物品。"""
        path = config.CUSTOM_ITEMS_PATH
        try:
            with open(path, "r", encoding="utf-8") as f:
                names = json.load(f)
        except Exception:
            return
        if not names:
            return
        existing = set()
        for it in self.items:
            for field in ("zh", "en"):
                key = normalize(it.get(field))
                if key:
                    existing.add(key)
        for raw in names or []:
            if isinstance(raw, str):
                name, desc, how, info = raw.strip(), "", "", {}
            elif isinstance(raw, dict):
                name = str(raw.get("name") or "").strip()
                desc = str(raw.get("desc") or "")
                how = str(raw.get("how") or "")
                info = raw
            else:
                continue
            item_id = "custom:" + name
            if not name or item_id in self.by_id or normalize(name) in existing:
                continue
            entry = {
                "id": item_id,
                "uid": "",
                "zh": name,
                "en": name,
                "cat": str(info.get("cat") or "未收录"),
                "masterable": False,
                "desc": desc,
                "drops": [],
                "how": [how] if how else ["国服公开数据未收录，可点击详情里的“编辑介绍与获取方式”补充。"],
                "img": "",
                "region": str(info.get("region") or ""),
            }
            self.items.append(entry)
            self.by_id[item_id] = entry
            self.by_cat.setdefault(entry["cat"], []).append(entry)
            key = normalize(name)
            if key:
                self.name_index.setdefault(key, []).append(entry)

    def _merge_icons(self):
        """把公开 CDN 的物品图片地址并入条目（仅保存网址，图片按需下载）。"""
        path = os.path.join(config.ASSET_DIR, "icons.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                mapping = json.load(f)
        except Exception:
            return
        for it in self.items:
            url = mapping.get(it.get("uid") or it.get("id"))
            if url:
                it["img"] = url
        self._relic_icon_fallback()

    def _relic_icon_fallback(self):
        """遗物按古纪/前纪/中纪/后纪共用同一张图，缺图时借用同系列已有图片。"""
        by_series = {}
        for it in self.items:
            if it.get("cat") != "遗物" or not it.get("img"):
                continue
            series = self._relic_series(it.get("zh") or "")
            if series:
                by_series.setdefault(series, it["img"])
        for it in self.items:
            if it.get("cat") != "遗物" or it.get("img"):
                continue
            series = self._relic_series(it.get("zh") or "")
            if series and series in by_series:
                it["img"] = by_series[series]

    @staticmethod
    def _relic_series(name):
        for series in ("古纪", "前纪", "中纪", "后纪", "安魂", "无瑕"):
            if name.startswith(series):
                return series
        return ""

    def categories(self):
        order = ["战甲", "主武器", "副武器", "近战武器", "守护", "守护武器", "曲翼",
                 "曲翼枪械", "曲翼近战", "同伴", "赋能", "MOD", "资源", "道具"]
        known = [c for c in order if c in self.by_cat]
        extra = sorted(c for c in self.by_cat
                       if c not in order and c not in {"部件", PART_PRIME_CAT, PART_NORMAL_CAT})
        out = known + extra
        if "部件" in self.by_cat:
            out.extend([PART_NORMAL_CAT, PART_PRIME_CAT])
        return out

    def get(self, item_id):
        return self.by_id.get(item_id)

    def _ensure_parent_index(self):
        """按名称前缀索引可精通母体，用于补齐没有 linkKey 的部件归属。"""
        if getattr(self, "_parent_index", None) is not None:
            return
        entries = []
        for it in self.items:
            if it.get("cat") not in MASTER_PARENT_CATS:
                continue
            key = normalize(it.get("zh"))
            if len(key) >= 2:
                entries.append((key, it))
        entries.sort(key=lambda pair: -len(pair[0]))
        self._parent_index = entries

    def parent_of(self, item):
        """部件对应的母体条目；找不到返回 None。"""
        if not item:
            return None
        key = item.get("linkKey")
        parent = self.by_id.get(key) if key else None
        if parent and parent.get("cat") in MASTER_PARENT_CATS:
            return parent
        if item.get("cat") != "部件":
            return None
        self._ensure_parent_index()
        name = normalize(item.get("zh"))
        if len(name) < 3:
            return None
        for base, candidate in self._parent_index:
            if name.startswith(base):
                return candidate
        return None

    def components_for(self, item):
        """返回母体对应的主蓝图、部件蓝图与已铸造部件，按条目 ID 去重。"""
        if not item or item.get("cat") not in {"战甲", "主武器", "副武器", "近战武器", "守护"}:
            return []
        item_id = item["id"]
        if item_id in self._component_cache:
            return self._component_cache[item_id]

        found = {}

        frame_part_tails = ("Helmet", "Chassis", "Systems")

        def is_real_part(part):
            """战甲只保留头部、机体、系统及其设计图和总蓝图，排除印记、标志等信标条目。"""
            if item.get("cat") != "战甲":
                return True
            uid = part.get("uid") or ""
            if "/WarframeRecipes/" not in uid:
                return True
            tail = uid.rsplit("/", 1)[-1]
            base = tail
            for suffix in ("Blueprint", "Component"):
                if base.endswith(suffix):
                    base = base[: -len(suffix)]
                    break
            if any(base.endswith(key) for key in frame_part_tails):
                return True
            return tail.endswith("Blueprint") and part.get("linkKey") == item_id

        def add(part):
            if part and part.get("cat") == "部件" and part["id"] != item_id and is_real_part(part):
                found[part["id"]] = part

        parts = self.by_cat.get("部件", [])
        # 公开数据里的主蓝图关联最可靠，同时带出它声明的合成组件。
        for part in parts:
            if part.get("linkKey") == item_id:
                add(part)
                for component_id in part.get("components") or []:
                    add(self.by_id.get(component_id))

        # 普通战甲没有总蓝图关联，用国服母体名补齐头部、机体、系统及对应设计图。
        prefix = normalize(item.get("zh"))
        if prefix:
            for part in parts:
                if normalize(part.get("zh")).startswith(prefix):
                    add(part)

        def sort_key(part):
            if part.get("linkKey") == item_id:
                group = 0
            elif "设计图" in (part.get("zh") or ""):
                group = 1
            else:
                group = 2
            name = part.get("zh") or ""
            order = ("头部", "机体", "系统", "外壳", "枪管", "枪机", "枪托", "连接器", "刀刃", "握柄")
            rank = next((i for i, word in enumerate(order) if word in name), len(order))
            return group, rank, name

        result = sorted(found.values(), key=sort_key)
        self._component_cache[item_id] = result
        return result

    def search(self, keyword, cat=None):
        keyword = (keyword or "").strip()
        if cat == PART_PRIME_CAT:
            pool = [it for it in self.by_cat.get("部件", []) if is_prime_part(it)]
        elif cat == PART_NORMAL_CAT:
            pool = [it for it in self.by_cat.get("部件", []) if not is_prime_part(it)]
        elif cat:
            pool = self.by_cat.get(cat, [])
        else:
            pool = self.items
        if not keyword:
            return group_prime(pool)
        key = normalize(keyword)
        result = [it for it in pool if key in normalize(it.get("zh")) or key in normalize(it.get("en"))]
        return group_prime(result)

    def short_name(self, item):
        """用于覆盖层显示的精简名。"""
        name = item.get("zh") or item.get("en") or ""
        return re.sub(r"\s+", " ", name).strip()
