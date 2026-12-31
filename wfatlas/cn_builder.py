"""用踩蘑菇（caimogu）国服公开数据构建图鉴。

数据源：
- game_data/data.min.json  物品、分类、掉落
- game_data/zh.json        国服客户端中文语言表

部件显示名规则（已与国服客户端截图核对）：
- 战甲部件：zh[name 语言键] + “ 设计图”，例如 “圣剑机体 设计图”
- 武器部件：zh[uniqueName]，例如 “圣装丧钟枪机”
"""

import gzip
import io
import json
import os
from datetime import datetime

CATEGORY_MAP = {
    "Warframes": "战甲",
    "Weapons": "武器",
    "Mods": "MOD",
    "Resources": "资源",
    "Relics": "遗物",
    "Arcanes": "赋能",
    "Sentinels": "守护",
    "Gear": "道具",
    "Misc": "杂项",
    "Skins": "外观",
    "Sigils": "纹章",
    "Fish": "鱼类",
    "Quests": "系列任务",
    "Railjack": "航道星舰",
    "Upgrades": "升级",
    "Customs": "自定义",
    "Primary": "主武器",
    "Secondary": "副武器",
    "Melee": "近战武器",
}

WEAPON_SUBTYPE = {
    "pistol": "副武器",
    "melee": "近战武器",
    "primary": "主武器",
    "rifle": "主武器",
    "shotgun": "主武器",
    "bow": "主武器",
    "sniper": "主武器",
    "launcher": "主武器",
}

SENTINEL_RECIPE_PARENT = {
    "/Lotus/Types/Recipes/SentinelRecipes/ArcTrapSentinelBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/ArcDronePowerSuit",
    "/Lotus/Types/Recipes/SentinelRecipes/CarrierSentinelBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/CarrierPowerSuit",
    "/Lotus/Types/Recipes/SentinelRecipes/DethCubeSentinelBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/DethCubePowerSuit",
    "/Lotus/Types/Recipes/SentinelRecipes/RadarSentinelBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/RadarPowerSuit",
    "/Lotus/Types/Recipes/SentinelRecipes/ShadeSentinelBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/ShadePowerSuit",
    "/Lotus/Types/Recipes/SentinelRecipes/TnSentinelCrossBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/TnSentinelCrossPowerSuit",
    "/Lotus/Types/Recipes/SentinelRecipes/WyrmSentinelBlueprint":
        "/Lotus/Types/Sentinels/SentinelPowersuits/WyrmPowerSuit",
}


FRAME_SKIP_DIR = ("NpcPowersuits", "Operator", "PowersuitAbilities", "All/", "Pets", "SpaceEnemies")
FRAME_SKIP_TAIL = ("AbilityCard", "AugmentCard", "Weapon", "Melee", "Suit", "Mod", "Card", "Pet")


def frame_uids(zh, prime_names=()):
    """从语言表识别普通战甲母体：家族目录名本身，或存在同名圣装版本。

    圣装条目由掉落数据提供，这里只补普通版；同时排除技能卡、强化卡、显赫武器与 NPC 战甲。
    """
    result = []
    for uid, name in zh.items():
        if not isinstance(uid, str) or not uid.startswith("/Lotus/Powersuits/"):
            continue
        parts = uid.split("/")
        if len(parts) != 5:
            continue
        family, tail = parts[3], parts[4]
        if any(s in family for s in FRAME_SKIP_DIR) or any(t in tail for t in FRAME_SKIP_TAIL):
            continue
        if tail.endswith("Prime"):
            continue
        if tail != family and name not in prime_names:
            continue
        result.append(uid)
    return result


def _load(path):
    raw = open(path, "rb").read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def _store_icon(uid, data):
    relative = uid[len("/Lotus/"):] if uid.startswith("/Lotus/") else uid
    candidates = (uid, "/Lotus/StoreItems/" + relative, "/Lotus/StoreItems/Types/" + relative,
                  "/Lotus/Types/StoreItems/" + relative)
    index = next((data["StoreIcons"][key] for key in candidates if key in data["StoreIcons"]), None)
    if isinstance(index, int) and 0 <= index < len(data["Icons"]):
        return "https://data-resource.caimogu.cc/warframe/icons" + data["Icons"][index]
    return ""


def weapon_category(uid, type_name=""):
    """按公开数据的类型与路径细分武器，避免混入含义不清的“武器”类。"""
    t = (type_name or "").lower()
    if "arch-gun" in t or "/HeavyWeapons/" in uid:
        return "曲翼枪械"
    if "/Melee/" in uid or "melee" in t:
        return "近战武器"
    if any(p in uid for p in ("/Akimbo/", "/Pistols/", "/Secondaries/",
                              "/ThrowingWeapons/", "/GrineerPistol/")):
        return "副武器"
    if any(p in uid for p in ("/LongGuns/", "/Bows/", "/Bow/", "/Machinegun/")):
        return "主武器"
    if "pistol" in t or "throwing" in t:
        return "副武器"
    if any(k in t for k in ("rifle", "shotgun", "bow", "sniper", "launcher")):
        return "主武器"
    if "/Gear/" in uid:
        return "道具"
    if "WeaponTest" in uid:
        return "杂项"
    return "主武器" if "Rifle" in uid else "杂项"


def _category(uid, item, types):
    if "/Recipes/" in uid:
        return "部件"
    # 遗物统一按投影路径归类：部分新遗物在公开数据里 category 缺失/为 Misc，
    # 但 uid 仍在 /Lotus/Types/Game/Projections/ 下，不能落到“杂项”。
    if "/Projections/" in uid or "VoidProjection" in uid:
        return "遗物"
    # Zaw 刀头/握柄、组合枪零件虽然路径在 Weapons 下，国服界面里是独立部件
    if any(k in uid for k in KIT_PART_KEYS):
        return "部件"
    cat = item.get("category")
    if cat == "Weapons" and "/Archwing/" in uid:
        return "曲翼近战" if "/Melee" in uid else "曲翼枪械"
    if cat == "Weapons":
        t = item.get("type")
        if isinstance(t, int) and t < len(types):
            type_name = types[t]
        else:
            type_name = str(t or "")
        return weapon_category(uid, type_name)
    if cat:
        return CATEGORY_MAP.get(cat, cat)
    if item.get("productCategory") == "Recipes":
        return "部件"
    return "杂项"


ARCHWING_PREFIX = "<ARCHWING> "


def clean_name(name):
    """去掉国服语言表里的 <ARCHWING> 前缀，只留物品名。"""
    if not isinstance(name, str):
        return name
    return name.replace(ARCHWING_PREFIX, "").strip()


def _display_name(uid, item, zh):
    name_key = item.get("name")
    by_uid = zh.get(uid)
    by_key = zh.get(name_key) if name_key else None
    if "/WarframeRecipes/" in uid:
        tail = uid.rsplit("/", 1)[-1]
        is_blueprint = tail.endswith("Blueprint")
        for suffix in ("Blueprint", "Component"):
            if tail.endswith(suffix):
                tail = tail[: -len(suffix)]
                break
        crafted = zh.get(f"/Lotus/Language/Menu/CraftingComponent_{tail}Name")
        base = clean_name(crafted or by_key or by_uid)
        if is_blueprint and base and "设计图" not in base:
            return base + " 设计图"
        return base
    return clean_name(by_uid or by_key)


def _entry(uid, name, cat, item, drops):
    return {
        "id": uid,
        "uid": uid,
        "en": "",
        "zh": name,
        "cat": cat,
        "sub": item.get("productCategory") or item.get("category") or "",
        "masterable": bool(item.get("masterable")),
        "mr": 0,
        "img": "",
        "desc": "",
        "tradable": bool(item.get("tradable")),
        "linkKey": item.get("linkKey") or "",
        "components": item.get("components") or [],
        "drops": drops,
        "how": _how(drops),
    }


WEAPON_PATH_SKIP = ("/CrewShip/", "/Amplifiers/", "/Antiques/", "/Countermeasures/",
                    "/AmmoItem", "/Ordnance", "/Turret", "/Archwing/", "/Operator/")
WEAPON_NAME_SKIP = ("任意武器", "测试", "通用耗材", "舰体修复物")

# 组装武器（Kitgun / Zaw）的零件，国服界面里是独立卡片，归入部件
KIT_PART_KEYS = ("/Barrel/", "/Chamber/", "/Grip/", "/Blade/", "/Handle/",
                 "/Link/", "/Magazine/", "/Scope/", "/Strike/", "/Loader/", "/Tip/")

# 公开数据未收录 / 漏收录的近期遗物（2025-2026 Prime 版本），按国服统一格式补齐，
# 避免这些遗物在图鉴里搜不到、识屏时被略过。
SUPPLEMENT_RELICS = [
    ("古纪", "A13"), ("古纪", "A14"), ("古纪", "C15"), ("古纪", "G15"), ("古纪", "L8"),
    ("古纪", "P10"), ("古纪", "R6"), ("古纪", "S19"), ("古纪", "V12"),
    ("前纪", "C11"), ("前纪", "D9"), ("前纪", "D10"), ("前纪", "K9"), ("前纪", "S16"),
    ("前纪", "V17"), ("前纪", "V18"), ("前纪", "V21"),
    ("中纪", "A17"), ("中纪", "C10"), ("中纪", "C11"), ("中纪", "C12"), ("中纪", "K10"),
    ("中纪", "R6"), ("中纪", "V13"), ("中纪", "Y2"),
    ("后纪", "A24"), ("后纪", "A25"), ("后纪", "C12"), ("后纪", "C13"), ("后纪", "C14"),
    ("后纪", "K13"), ("后纪", "K14"), ("后纪", "S21"),
]
_RELIC_PREFIX_TAG = {"古纪": "T1", "前纪": "T2", "中纪": "T3", "后纪": "T4", "安魂": "T5"}


def missing_weapon_category(uid):
    """语言表补全普通武器时按路径末段判定分类。"""
    tail = uid.rsplit("/", 1)[-1].lower()
    if any(k in tail for k in ("pistol", "dart", "aegis")):
        return "副武器"
    if any(k in tail for k in ("prod", "blade", "sword", "hammer", "whip", "staff",
                               "scythe", "hatchet", "fist", "claw")):
        return "近战武器"
    return "主武器"


def build(data_path, zh_path, out):
    data = _load(data_path)
    zh = _load(zh_path)
    items = data["Items"]
    locations = data["Locations"]
    loc_map = data.get("LocationsMap", {})
    types = data.get("Types", [])

    entries = []
    for uid, item in items.items():
        name = _display_name(uid, item, zh)
        if not name:
            continue
        drops = []
        for d in item.get("drops") or []:
            idx = d.get("location")
            en_name = locations[idx] if isinstance(idx, int) and idx < len(locations) else str(idx)
            drops.append({
                "loc": loc_map.get(en_name, en_name),
                "chance": d.get("chance"),
                "rarity": d.get("rarity") or "",
                "type": d.get("type") or "",
            })
        drops.sort(key=lambda x: -(x["chance"] or 0))
        cat = _category(uid, item, types)
        entries.append(_entry(uid, name, cat, item, drops))

    # 普通守护未进入掉落物品表，从国服语言表补齐；普通蓝图按公开 UID 关联母体。
    existing_ids = {e["id"] for e in entries}
    for entry in entries:
        if entry["id"] in SENTINEL_RECIPE_PARENT:
            entry["linkKey"] = SENTINEL_RECIPE_PARENT[entry["id"]]
    prefix = "/Lotus/Types/Sentinels/SentinelPowersuits/"
    for uid, name in zh.items():
        if not uid.startswith(prefix) or not uid.endswith("PowerSuit") or uid in existing_ids:
            continue
        if not isinstance(name, str):
            continue
        entry = _entry(uid, name, "守护", {"category": "Sentinels", "masterable": True}, [])
        entry["img"] = _store_icon(uid, data)
        entries.append(entry)
        existing_ids.add(uid)

    # 普通战甲多数未进入掉落物品表，从国服语言表补齐，保证普通版与圣装版成对出现。
    prime_names = {e["zh"][len("圣装"):] for e in entries
                   if e["cat"] == "战甲" and e["zh"].startswith("圣装")}
    for uid in frame_uids(zh, prime_names):
        if uid in existing_ids:
            continue
        name = zh.get(uid)
        if not isinstance(name, str) or not name.strip():
            continue
        entry = _entry(uid, name, "战甲", {"category": "Warframes", "masterable": True}, [])
        entry["img"] = _store_icon(uid, data)
        entries.append(entry)
        existing_ids.add(uid)

    # 普通战甲总蓝图在语言表里是英文名，按国服母体名统一为“母体名 设计图”并关联母体。
    frame_by_tail = {}
    for entry in entries:
        if entry["cat"] == "战甲":
            frame_by_tail.setdefault(entry["id"].rsplit("/", 1)[-1], entry)
    for entry in entries:
        if entry["cat"] != "部件" or "/WarframeRecipes/" not in entry["uid"]:
            continue
        tail = entry["uid"].rsplit("/", 1)[-1]
        if not tail.endswith("Blueprint"):
            continue
        frame = frame_by_tail.get(tail[:-len("Blueprint")])
        if frame and not frame["zh"].startswith("圣装"):
            entry["zh"] = frame["zh"] + " 设计图"
            entry["linkKey"] = frame["id"]

    # 部分主蓝图的语言表有英文缺漏，用其 linkKey 指向的国服母体名补齐。
    entry_by_id = {e["id"]: e for e in entries}
    craftable = {"战甲", "主武器", "副武器", "近战武器", "守护"}
    for entry in entries:
        parent = entry_by_id.get(entry.get("linkKey"))
        if parent and parent.get("cat") in craftable:
            entry["zh"] = parent["zh"] + " 设计图"

    # 补充语言表中存在、但掉落数据未收录的部件（例如非圣装战甲部件）
    frame_by_tail = {}
    for entry in entries:
        if entry["cat"] == "战甲":
            frame_by_tail.setdefault(entry["id"].rsplit("/", 1)[-1], entry)
    existing = set(items.keys())
    seen_names = {e["zh"] for e in entries}
    for uid, value in zh.items():
        if not isinstance(uid, str) or not uid.startswith("/Lotus/Types/Recipes/"):
            continue
        if uid in existing or not isinstance(value, str):
            continue
        name = _display_name(uid, {}, zh)
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        entry = _entry(uid, name, "部件", {}, [])
        tail = uid.rsplit("/", 1)[-1]
        frame = frame_by_tail.get(tail[:-len("Blueprint")]) if tail.endswith("Blueprint") else None
        if frame and "/WarframeRecipes/" in uid:
            # 普通战甲总蓝图在语言表里是英文名，统一成国服母体名。
            entry["zh"] = frame["zh"] + " 设计图"
            entry["linkKey"] = frame["id"]
        parent_id = SENTINEL_RECIPE_PARENT.get(uid)
        if parent_id:
            entry["linkKey"] = parent_id
            parent = entry_by_id.get(parent_id)
            if parent:
                entry["zh"] = parent["zh"] + " 设计图"
        entries.append(entry)

    # 普通战甲总蓝图与部件在语言表里没有母体关联，用同前缀部件的中文名反推母体名。
    frame_by_name = {e["zh"]: e for e in entries if e["cat"] == "战甲"}
    prefix_frame = {}
    for entry in entries:
        if entry["cat"] != "部件" or "/WarframeRecipes/" not in entry["uid"]:
            continue
        tail = entry["uid"].rsplit("/", 1)[-1]
        for en_word, zh_word in (("Helmet", "头部神经光元"), ("Chassis", "机体"), ("Systems", "系统")):
            if en_word not in tail:
                continue
            name = entry["zh"] or ""
            pos = name.find(zh_word)
            if pos > 0:
                prefix_frame.setdefault(tail.split(en_word)[0], name[:pos].strip())
            break
    for entry in entries:
        if entry["cat"] != "部件" or "/WarframeRecipes/" not in entry["uid"]:
            continue
        tail = entry["uid"].rsplit("/", 1)[-1]
        if not tail.endswith("Blueprint"):
            continue
        frame = frame_by_name.get(prefix_frame.get(tail[:-len("Blueprint")]))
        if frame:
            entry["zh"] = frame["zh"] + " 设计图"
            entry["linkKey"] = frame["id"]

    # 语言表里存在、但公开物品表漏掉的普通武器（例如兰卡、伊格尼斯、曲翼近战），按路径补全。
    existing_names = {e["zh"] for e in entries}
    for uid, value in zh.items():
        if not isinstance(uid, str) or not uid.startswith("/Lotus/Weapons/"):
            continue
        if uid in existing_ids or not isinstance(value, str):
            continue
        # 曲翼近战武器（半人马、死亡使徒等）完全没进掉落表，只能从语言表补
        arch_melee = "/Archwing/" in uid and "/Melee/" in uid
        if not arch_melee and any(s in uid for s in WEAPON_PATH_SKIP):
            continue
        if any(s in uid for s in ("Blueprint", "Component", "/Mods/", "Skin",
                                  "Projection", "WeaponSkin", "Deco")):
            continue
        name = clean_name(value)
        if not (2 <= len(name) <= 12) or name in existing_names:
            continue
        if any(word in name for word in WEAPON_NAME_SKIP):
            continue
        if not all("\u4e00" <= ch <= "\u9fff" for ch in name if not ch.isalnum()):
            continue
        if arch_melee:
            category, masterable = "曲翼近战", True
        elif any(k in uid for k in KIT_PART_KEYS):
            category, masterable = "部件", False
        else:
            category, masterable = missing_weapon_category(uid), True
        entry = _entry(uid, name, category,
                       {"category": "Weapons", "masterable": masterable}, [])
        entry["img"] = _store_icon(uid, data)
        entries.append(entry)
        existing_ids.add(uid)
        existing_names.add(name)

    # 守护武器（例如冰凇）不在公开物品表里，从语言表补齐
    for uid, value in zh.items():
        if not isinstance(uid, str):
            continue
        if not uid.startswith("/Lotus/Types/Sentinels/SentinelWeapons/") or uid.count("/") != 5:
            continue
        if uid in existing_ids or not isinstance(value, str):
            continue
        name = value.strip()
        if not (2 <= len(name) <= 16) or name in existing_names:
            continue
        entry = _entry(uid, name, "守护武器",
                       {"category": "Sentinels", "masterable": True}, [])
        entry["img"] = _store_icon(uid, data)
        entries.append(entry)
        existing_ids.add(uid)
        existing_names.add(name)

    # 补齐公开数据漏掉的近期遗物（按国服统一名称规则）
    existing_relic_names = {e["zh"] for e in entries if e.get("cat") == "遗物"}
    for prefix, code in SUPPLEMENT_RELICS:
        name = f"{prefix} {code} 遗物"
        if name in existing_relic_names:
            continue
        uid = (f"/Lotus/Types/Game/Projections/"
               f"Supplement{_RELIC_PREFIX_TAG.get(prefix, 'T9')}{code}Relic")
        entry = _entry(uid, name, "遗物", {"category": "Relics", "tradable": True}, [])
        entries.append(entry)
        existing_relic_names.add(name)

    # 合并其余补充条目（遗漏遗物、赋能、新装备及其部件），避免重建图鉴时再次丢失
    try:
        from .catalog_supplement import SUPPLEMENT_ITEMS
        existing_ids = {e.get("id") for e in entries}
        existing_names = {e.get("zh") for e in entries}
        for extra in SUPPLEMENT_ITEMS:
            eid = extra.get("id")
            ename = extra.get("zh")
            if not eid or eid in existing_ids or ename in existing_names:
                continue
            entries.append(dict(extra))
            existing_ids.add(eid)
            existing_names.add(ename)
    except Exception:
        pass

    payload = {
        "schema": 2,
        "source": "踩蘑菇 warframe.caimogu.cc（国服公开数据）",
        "packageVersion": datetime.now().strftime("%Y.%m.%d"),
        "gameVersion": "国服",
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(entries),
        "items": entries,
    }
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, out)
    return {"total": len(entries), "version": payload["packageVersion"],
            "size_mb": os.path.getsize(out) / 1024 / 1024}


def _how(drops):
    if not drops:
        return ["暂无公开掉落数据，可在游戏内资料库核对"]
    locs = []
    for d in drops[:6]:
        if d["chance"] is not None:
            locs.append(f"{d['loc']}（{d['chance']}%）")
        else:
            locs.append(d["loc"])
    return ["掉落来源：" + "；".join(locs)]
