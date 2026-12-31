"""手动导入识别结果：不用 API、不花钱的用法。

流程：
1. 「滚动截屏识别」先把每屏截图保存到 userdata/manual_capture；
2. 复制本模块生成的提示词，连同全部截图一起发给千问等支持图片的网页 / 桌面端；
3. 把对方返回的 JSON 粘贴回程序，匹配图鉴后填进核对窗，确认后才写入。
"""

import json
import os
import re
import time

from . import config, logutil

MASTERY_PROMPT = """你是《星际战甲》物品识别助手。下面我会按顺序上传同一界面（个人档案 → 配备）连续滚动的{count}张截图。
任务：找出每张截图里所有卡片上的物品名称，并判断它的状态：已精通 / 未精通 / 未获得，三种必须选一个。

【状态怎么判断（只看卡片上的文字和明暗，不要凭常识猜）】
1. 已精通：卡片上写着「最高等级」四个字；
2. 未精通：卡片上有具体等级数字（如 30级、19级、12级），或者写着「无等级」；这表示已经获得但没练满；
3. 未获得：卡片上没有写着「等级」，或者整张卡片明显发暗 / 发灰、名称条是暗的（没有亮色名称条）；
4. 不要因为它是圣装、不要因为看起来应该练满，就判成已精通；也不要把「无等级」判成未获得。

【输出格式】
只输出一个 JSON 数组，不要输出解释，不要用 markdown 代码块，每个元素都必须带 status 字段：
[{{"name":"圣装狂野犀牛","status":"已精通"}},{{"name":"狂野犀牛","status":"未精通"}},{{"name":"圣装哪吒","status":"未获得"}}]

【名称要求】
1. 原文照抄卡片上的名称，包括「圣装」「Prime」「设计图」等前后缀，不要翻译、不要补全、不要改错别字；
2. 同一个物品在多张截图里重复出现只保留一条；状态以最完整的那张为准（已精通 > 未精通 > 未获得）；
3. 不要输出数量、段位、价格等其它字段。"""

PARTS_PROMPT = """你是《星际战甲》物品识别助手。下面我会按顺序上传同一界面（仓库 → 出售）连续滚动的{count}张截图，画面里全部是部件或设计图卡片。
任务：找出每张卡片上的物品名称和数量。

【数量在哪（注意是左上角，不是右上角）】
- 数量角标在卡片的左上角；不要看右上角；
- 卡片左上角的数字就是数量，例如 12 或 ×12，写进 qty；
- 左上角没有数字说明只有 1 个，qty 写 1。

【输出格式】
只输出一个 JSON 数组，不要输出解释，不要用 markdown 代码块：
[{{"name":"圣装狂野犀牛头部神经光元设计图","qty":1}},{{"name":"圣装狂野犀牛机体","qty":2}}]

【名称要求】
1. 原文照抄卡片上的名称，包括「圣装」「设计图」等前后缀，不要翻译、不要补全、不要改错别字；
2. 同一个物品在多张截图里重复出现只保留一条，qty 取所有截图里的最大值；
3. 不要输出价格、段位等其它字段。"""

RELIC_PROMPT = """你是《星际战甲》物品识别助手。下面我会按顺序上传同一界面（仓库 → 出售）连续滚动的{count}张截图，画面里全部是遗物（玩家说的“核桃”）卡片。
任务：找出每张卡片上的遗物名称、精炼等级和卡片右上角的数量。

【遗物名称怎么取】
- 卡片上写着「某某遗物」的那段文字就是遗物名称，例如「亚希 A2 遗物」；
- 原文照抄，保留空格和字母数字，不要翻译、不要补全。

【精炼等级怎么判断（按文字相邻关系判断，不要按图片距离猜）】
- 精炼等级只可能是 优良、无瑕、光辉 这三个词之一（未精炼的「完整」卡片上不会写「完整」两个字）；
- 这三个词紧挨着遗物名称，可能在名称同一行，也可能换到下一行，但换行后也离名称非常非常近，属于同一段连续文字，中间没有其他内容；
- 在这段紧邻名称的文字里：出现「优良」→ 等级优良，出现「无瑕」→ 无瑕，出现「光辉」→ 光辉；
- 如果卡片上别的地方（离名称很远）出现这些字，不要当成它的等级；超出正常行距/字间距的都不算；
- 三个词在这段紧邻文字里一个都没有 → 等级就是「完整」；
- 名称里的「遗物」二字不要当成等级。

【输出格式】
只输出一个 JSON 数组，不要输出解释，不要用 markdown 代码块：
[{{"name":"亚希 A2 遗物","qty":12,"relic":"光辉"}},{{"name":"丽塔 A1 遗物","qty":3,"relic":"完整"}}]

【数量】
- 卡片右上角的数字就是数量，例如 12 或 ×12，写进 qty；没有数字就写 1；
- 同一个遗物在多张截图里重复出现只保留一条，qty 取最大值；同名的完整/优良/无瑕/光辉要分开成不同条目。"""

ARCANE_PROMPT = """你是《星际战甲》物品识别助手。下面我会按顺序上传同一界面（仓库 → 出售）连续滚动的{count}张截图，画面里全部是赋能卡片（不是只有名字带“赋能”二字的才是赋能，这个界面里的卡片全部按赋能处理）。
任务：找出每张卡片上的名称、右上角数量、以及赋能的等级。

【赋能等级怎么判断】
- 赋能卡片底部或侧边有一排 5 个等级标记（菱形 / 亮点）；
- 亮几个就是几级：全亮 = 5，亮 3 个 = 3，一个都不亮 = 0，写进 arcane_rank；
- 看不清就不要写 arcane_rank 这个字段。

【输出格式】
只输出一个 JSON 数组，不要输出解释，不要用 markdown 代码块：
[{{"name":"赋能·狂怒","qty":2,"arcane_rank":3}},{{"name":"赋能·优雅","qty":1,"arcane_rank":5}}]

【名称与数量】
1. 原文照抄卡片上的名称，不要翻译、不要补全、不要改错别字；
2. 卡片右上角的数字就是数量，没有数字就写 1；
3. 同一个赋能重复出现只保留一条，qty 取最大值；同一个赋能不同等级分开成不同条目。"""

_RELIC_GRADES = ("完整", "优良", "无瑕", "光辉")

_TEMPLATES = (
    ("mastery", "精通（战甲 / 武器配备页）", MASTERY_PROMPT),
    ("parts", "部件 / 设计图（数量）", PARTS_PROMPT),
    ("relic", "遗物 / 核桃（精炼等级）", RELIC_PROMPT),
    ("arcane", "赋能（等级）", ARCANE_PROMPT),
)
_MODE_ALIAS = {"inventory": "parts", "mastery": "mastery", "parts": "parts",
               "relic": "relic", "arcane": "arcane"}


def build_prompt(mode, count=None):
    key = _MODE_ALIAS.get(mode, "mastery")
    for name, _title, template in _TEMPLATES:
        if name == key:
            try:
                n = max(1, int(count))
            except Exception:
                n = 0
            return template.format(count=str(n) if n else "若干")
    return MASTERY_PROMPT.format(count="若干")


def build_prompts(count=None):
    """返回四类提示词：[(key, 标题, 正文)]，供用户按截图内容分别复制。"""
    return [(key, title, build_prompt(key, count)) for key, title, _t in _TEMPLATES]


def _extract_json(text):
    raw = str(text or "")
    start = raw.find("[")
    if start < 0:
        start = raw.find("{")
    if start < 0:
        return None
    for end in range(len(raw), start, -1):
        chunk = raw[start:end]
        try:
            return json.loads(chunk)
        except Exception:
            continue
    return None


_STATUS_RANK = {"unowned": 0, "owned": 1, "mastered": 2}


def _status_code(raw):
    """把模型返回的状态文字归一成 mastered / owned / unowned。"""
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    if "未获得" in s or "未拥有" in s or "没有" in s or "unowned" in s or "unknown" in s or "hidden" in s:
        return "unowned"
    if "未精通" in s or "已获得" in s or "已拥有" in s or s == "owned" or "无等级" in s:
        return "owned"
    if "已精通" in s or "最高等级" in s or "master" in s:
        return "mastered"
    return None


def _norm_entry(item):
    if isinstance(item, str):
        return {"name": item.strip()}
    if not isinstance(item, dict):
        return None
    name = (item.get("name") or item.get("名称") or item.get("物品") or item.get("物品名称")
            or item.get("遗物名称") or item.get("装备名称") or item.get("relic_name")
            or item.get("item") or item.get("item_name"))
    if not name:
        return None
    entry = {"name": str(name).strip()}
    qty = item.get("qty", item.get("quantity", item.get("数量", item.get("个数"))))
    if qty is not None:
        digits = re.findall(r"\d+", str(qty))
        if digits:
            entry["qty"] = int(digits[0])
    mastered = item.get("mastered", item.get("已精通"))
    if isinstance(mastered, str):
        mastered = mastered.strip() in ("true", "True", "是", "已精通", "最高等级")
    if mastered:
        entry["mastered"] = True
    status_raw = item.get("status", item.get("state", item.get("状态", item.get("精通状态"))))
    status = _status_code(status_raw)
    if status is None and mastered is not None:
        status = "mastered" if mastered else "owned"
    if status:
        entry["status"] = status
    relic = item.get("relic", item.get("精炼", item.get("精炼等级", item.get("遗物等级"))))
    if relic:
        for grade in _RELIC_GRADES:
            if grade in str(relic):
                entry["relic"] = grade
                break
    rank = item.get("arcane_rank", item.get("赋能等级", item.get("等级")))
    if rank is not None:
        digits = re.findall(r"\d+", str(rank))
        if digits:
            entry["arcane_rank"] = max(0, min(5, int(digits[0])))
    return entry


def _parse_lines(text):
    """模型没给 JSON 时的兜底：一行一个物品，支持「名称 ×3」「名称 x3」。"""
    entries = []
    for line in str(text or "").splitlines():
        line = line.strip().strip("-*• \t")
        if not line or line in ("[", "]", "{", "}"):
            continue
        if re.match(r"^(name|物品|名称)\s*[:：]", line):
            line = re.split(r"[:：]", line, 1)[1].strip()
        line = line.rstrip(",，;；")
        qty = None
        m = re.search(r"[×xX*]\s*(\d+)", line)
        if m:
            qty = int(m.group(1))
            line = (line[:m.start()] + " " + line[m.end():]).strip(" ，,")
        else:
            m = re.search(r"\s+(\d+)\s*$", line)
            if m:
                qty = int(m.group(1))
                line = line[:m.start()].strip()
        mastered = "最高等级" in line or "已精通" in line
        unowned = "未获得" in line or "未拥有" in line
        owned = "未精通" in line or "已获得" in line or "无等级" in line
        for word in ("最高等级", "已精通", "未获得", "未拥有", "未精通", "已获得", "无等级"):
            line = line.replace(word, "").strip()
        entry = {"name": line}
        if mastered:
            entry["status"] = "mastered"
            entry["mastered"] = True
        elif unowned:
            entry["status"] = "unowned"
        elif owned:
            entry["status"] = "owned"
        for grade in _RELIC_GRADES:
            if qty and line.endswith(grade) and len(line) > len(grade):
                entry["name"] = line[:-len(grade)].strip()
                entry["relic"] = grade
                break
        if not entry["name"]:
            continue
        if qty:
            entry["qty"] = qty
        entries.append(entry)
    return entries


def parse_result(text):
    data = _extract_json(text)
    entries = []
    if isinstance(data, dict):
        data = data.get("items") or data.get("data") or data.get("list") or []
    if isinstance(data, list):
        for item in data:
            entry = _norm_entry(item)
            if entry and entry.get("name"):
                entries.append(entry)
    if not entries and data is None:
        entries = _parse_lines(text)
    # 去重：同一物品、同一精炼等级/赋能等级才合并；同一遗物的不同等级分开保留
    merged = {}
    for entry in entries:
        key = (entry["name"], entry.get("relic"), entry.get("arcane_rank"))
        old = merged.get(key)
        if old is None:
            merged[key] = entry
        else:
            old["qty"] = max(int(old.get("qty") or 1), int(entry.get("qty") or 1))
            # 同物品多屏出现时取更完整的状态：已精通 > 未精通 > 未获得
            old_status = old.get("status") or ("mastered" if old.get("mastered") else None)
            new_status = entry.get("status")
            if new_status and _STATUS_RANK.get(new_status, -1) > _STATUS_RANK.get(old_status, -1):
                old["status"] = new_status
                old["mastered"] = new_status == "mastered"
            if not old.get("relic") and entry.get("relic"):
                old["relic"] = entry["relic"]
            if old.get("arcane_rank") is None and entry.get("arcane_rank") is not None:
                old["arcane_rank"] = entry["arcane_rank"]
    # 精炼等级若被模型拼在名称里，拆出来（「光辉 亚希 A2 遗物」或「亚希 A2 遗物（光辉）」）
    bracket_re = re.compile(r"[（(\[【]\s*(完整|优良|无瑕|光辉)\s*[)）\]】]")
    for entry in merged.values():
        name = entry["name"]
        m = bracket_re.search(name)
        if m:
            entry.setdefault("relic", m.group(1))
            name = bracket_re.sub("", name).strip()
            entry["name"] = name
        for grade in _RELIC_GRADES:
            if name.startswith(grade):
                rest = name[len(grade):].lstrip(" ·-：:")
                if rest:
                    entry.setdefault("relic", grade)
                    entry["name"] = rest
                break
            if name.endswith(grade):
                rest = name[:-len(grade)].rstrip(" ·-：:")
                if rest:
                    entry.setdefault("relic", grade)
                    entry["name"] = rest
                break
    return list(merged.values())


def _build_exact_index(catalog):
    """建立“规范化名称 -> 条目”的精确索引；手动导入只信精确匹配，不做模糊猜测。"""
    from .catalog import normalize

    index = {}
    for item in getattr(catalog, "items", []) or []:
        for key in (item.get("zh"), item.get("en")):
            if not key:
                continue
            norm = normalize(key)
            if not norm:
                continue
            index.setdefault(norm, []).append(item)
            if norm.endswith("遗物") and len(norm) > 2:
                index.setdefault(norm[:-2], []).append(item)
    return index


def _is_cjk(ch):
    return "\u4e00" <= ch <= "\u9fff"


def _extra_char(longer, shorter):
    """若 longer 恰好比 shorter 多一个字符，返回多出来的那个字符，否则返回 None。"""
    if len(longer) != len(shorter) + 1:
        return None
    for i in range(len(longer)):
        if longer[:i] + longer[i + 1:] == shorter:
            return longer[i]
    return None


def _near_name(norm, index):
    """精确匹配失败时找唯一近似候选（防模型抄错字）。

    - 同长度、仅差一个字：形近字抄错，如「破损斑杖」→「破损珽杖」、「通卡拐刀」→「通卡拐刃」；
    - 长度差一个字、且多/少的是汉字：漏抄汉字，如「灵敏芭莉丝」→「灵敏席芭莉丝」；
      含数字/字母的名称（如「中纪 C11」与「中纪 C1」）不做增删匹配，避免把 C11 认成 C1。
    候选不唯一时直接放弃，不做猜测。
    """
    if len(norm) < 2:
        return None
    candidates = set()
    for key in index.keys():
        if key == norm:
            continue
        if len(key) == len(norm):
            diff = 0
            for a, b in zip(key, norm):
                if a != b:
                    diff += 1
                    if diff > 1:
                        break
            if diff == 1:
                candidates.add(key)
        elif len(key) == len(norm) + 1:
            extra = _extra_char(key, norm)
            if extra and _is_cjk(extra):
                candidates.add(key)
        elif len(key) + 1 == len(norm):
            extra = _extra_char(norm, key)
            if extra and _is_cjk(extra):
                candidates.add(key)
        if len(candidates) > 1:
            return None
    return next(iter(candidates)) if len(candidates) == 1 else None


def build_rows(entries, matcher, mode):
    """把解析结果按 JSON 里的名称精确匹配到图鉴条目，返回 (rows, unmatched_names)。

    手动导入不做“包含 / 相似度”模糊匹配：名称对不上就如实报未匹配，
    绝不把「中纪 C11」悄悄匹配成「中纪 C1」。
    """
    from .catalog import normalize
    from .mastery_scan import MASTERABLE_CATS, _is_equip, _is_inventory_item

    catalog = getattr(matcher, "catalog", None)
    index = _build_exact_index(catalog) if catalog is not None else {}
    rows, unmatched = [], []
    for entry in entries:
        name = (entry.get("name") or "").strip()
        if not name:
            continue
        norm = normalize(name)
        hits = list(index.get(norm) or [])
        if not hits and norm.endswith("遗物"):
            hits = list(index.get(norm[:-2]) or [])
        if not hits:
            # 模型把形近字抄错时（如 珽→斑、刃→刀），只接受同长度唯一差一字的纠正
            near = _near_name(norm, index)
            if near:
                hits = list(index.get(near) or [])
                if hits:
                    logutil.log(f"手动导入近似纠正：{name} -> {near}")
        if not hits:
            unmatched.append(name)
            continue
        # 先按当前模式筛分类；筛不到再允许任意可识别分类（JSON 里可能混着其它类型）
        if mode == "inventory":
            picked = [h for h in hits if _is_inventory_item(h)]
        else:
            picked = [h for h in hits if _is_equip(h)]
        if not picked:
            picked = [h for h in hits
                      if _is_equip(h) or _is_inventory_item(h)
                      or (h.get("cat") or "") in MASTERABLE_CATS]
        if not picked:
            unmatched.append(name)
            continue
        item = picked[0]
        try:
            quantity = max(1, int(entry.get("qty") or 1))
        except Exception:
            quantity = 1
        row = {"item": item, "status": "", "quantity": quantity, "via": "手动导入"}
        cat = item.get("cat") or ""
        if cat == "遗物":
            row["relic_state"] = entry.get("relic") or "完整"
        if cat == "赋能" and entry.get("arcane_rank") is not None:
            row["arcane_rank"] = int(entry["arcane_rank"])
        if mode != "inventory" or cat in MASTERABLE_CATS:
            status = entry.get("status") or ("mastered" if entry.get("mastered") else None)
            if status == "mastered":
                row["status"] = "mastered"
            elif status == "unowned":
                row["status"] = "hidden"  # add_results 把 hidden 记为“未获得”
            else:
                row["status"] = ""
        rows.append(row)
    return rows, unmatched


UNMATCHED_FILE = "unmatched_items.json"


def save_unmatched(unmatched_names, entries, mode):
    """把没匹配上图鉴的条目累积记到 userdata/unmatched_items.json，方便用户回传补充图鉴。

    同名条目只保留一条并累计出现次数、更新最近时间；没有未匹配时不动文件。
    """
    names = [str(n).strip() for n in (unmatched_names or []) if str(n or "").strip()]
    if not names:
        return ""
    path = os.path.join(config.DATA_DIR, UNMATCHED_FILE)
    payload = {"说明": "手动导入时没匹配上图鉴的条目，回传这个文件即可补充图鉴数据。",
               "items": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            old = json.load(f) or {}
        if isinstance(old.get("items"), list):
            payload["items"] = old["items"]
    except Exception:
        pass
    items = payload["items"]
    index = {}
    for rec in items:
        if isinstance(rec, dict) and rec.get("name"):
            index[(rec.get("name"), rec.get("mode"))] = rec
    by_name = {}
    for entry in entries or []:
        by_name.setdefault((entry.get("name") or "").strip(), entry)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for name in names:
        key = (name, mode)
        rec = index.get(key)
        if rec is None:
            rec = {"name": name, "mode": mode, "count": 0, "first": now, "last": now}
            items.append(rec)
            index[key] = rec
        rec["count"] = int(rec.get("count") or 0) + 1
        rec["last"] = now
        entry = by_name.get(name) or {}
        for field in ("status", "qty", "relic", "arcane_rank"):
            if entry.get(field) not in (None, ""):
                rec[field] = entry[field]
    try:
        config.save_json_atomic(path, payload)
        logutil.log(f"未匹配条目已记录：{path}（本次 {len(names)} 条）")
    except Exception as exc:
        logutil.log_exception("保存未匹配条目失败", exc)
        return ""
    return path
