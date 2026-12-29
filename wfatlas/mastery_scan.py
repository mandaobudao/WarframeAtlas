"""配备界面（个人档案 → 配备）的战甲/武器精通状态解析。

该界面每个物品卡片显示：
    物品名
    最高等级   ← 已精通
    无等级     ← 未精通
因此直接用文字判定，比图标更稳定；精通图标只作辅助。
"""

import re
import unicodedata

from .catalog import normalize
from .matcher import merge_name_lines, _suffix_only

MASTERED_WORDS = ("最高等级", "最等级", "高等级")
UNRANKED_WORDS = ("无等级", "无等級")

# 允许被截图识别的分类：战甲 / 武器 / 守护 / 守护武器 / 曲翼枪械 / 曲翼近战 / 核桃(遗物) / 部件 / 赋能
# 其余分类（MOD、资源、道具、同伴等）只在图鉴里展示获取方式，不参与识别。
SCAN_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护", "守护武器",
             "曲翼枪械", "曲翼近战", "遗物", "部件", "赋能"}
RECORD_CATS = SCAN_CATS
# 有等级概念、可以“精通”的分类
MASTERABLE_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护",
                   "守护武器", "曲翼枪械", "曲翼近战"}
# 配备页里可能出现、且有名称卡片和等级的条目
EQUIP_CATS = MASTERABLE_CATS
LEVEL_MAX = 40
MASTERED_LEVEL = 30


def _kind(text):
    t = text.replace(" ", "")
    if any(w in t for w in MASTERED_WORDS):
        return "mastered"
    if any(w in t for w in UNRANKED_WORDS):
        return "unranked"
    return None


def _is_equip(item):
    """配备页只认战甲/武器/守护/曲翼，部件、MOD 等不会出现在这里。"""
    return (item.get("cat") or "") in EQUIP_CATS


def _is_scan(item):
    """截图识别白名单：装备、核桃(遗物)、部件。"""
    return (item.get("cat") or "") in SCAN_CATS


def _level(line):
    """卡片上的等级数字（0-40）。"""
    text = unicodedata.normalize("NFKC", (line.get("text") or "").strip())
    text = text.replace("级", "").replace(" ", "")
    if not re.fullmatch(r"\d{1,2}", text):
        return None
    value = int(text)
    return value if 0 <= value <= LEVEL_MAX else None


def _nearest(box, candidates, max_dy=64, max_dx=80):
    """找名称卡片正下方最近的候选（等级或等级文字）。"""
    bx, by, bw, bh = box
    best, best_score = None, 1e9
    for cand in candidates:
        cx, cy, cw, ch = cand["box"]
        dy = cy - (by + bh)
        dx = abs(cx - bx)
        if -10 <= dy <= max_dy and dx < max_dx:
            score = abs(dy) + dx
            if score < best_score:
                best, best_score = cand, score
    return best


def _equip_match(matcher, text, box):
    """配备页匹配装备：拒绝把“近战·渐强”这类赋能名截一段误认成装备“近战”。"""
    match = matcher.match_line(text, box, accept=_is_equip)
    if not match:
        return None
    raw = normalize(text)
    name = normalize(match.item.get("zh") or match.item.get("en"))
    if match.method in ("包含", "模糊") and name and len(name) < len(raw) * 0.6:
        return None
    if "·" in (text or "") and "·" not in (match.item.get("zh") or ""):
        if raw != name:
            return None
    return match


def parse(lines, matcher):
    """把 OCR 行解析成 [{'item','name','status','box'}]。

    status: mastered（等级 ≥30 或有“最高等级”）/ owned（等级 <30）/
            unranked（“无等级”）/ unknown（只有名称）
    """
    rank_words = []
    levels = []
    names = []
    for line in lines:
        if line.get("quantity_zone"):
            continue
        text = (line.get("text") or "").strip()
        box = line.get("box")
        if not text or not box:
            continue
        kind = _kind(text)
        if kind:
            rank_words.append({"kind": kind, "box": box})
            continue
        m = _equip_match(matcher, text, box)
        if m and m.item.get("cat") in RECORD_CATS:
            names.append(m)
            continue
        value = _level(line)
        if value is not None:
            levels.append({"value": value, "box": box})

    results = []
    for m in names:
        cat = m.item.get("cat")
        word = _nearest(m.box, rank_words)
        level = _nearest(m.box, levels)
        if word:
            status = "mastered" if word["kind"] == "mastered" else "unranked"
            via = "等级文字"
        elif level:
            # 数字等级只说明“已获得”，不代表精通；
            # 精通只由卡片上的“最高等级”（其右上角带精通标志）判定。
            status = "owned"
            via = f"等级 {level['value']}"
        else:
            # 没有等级 / 最高等级 / 无等级文字时不直接当成已获得，
            # 交给后面的名称条白底检测判断是亮卡（已获得）还是暗卡（未获得）
            status = "unknown"
            via = "仅名称"
        if cat not in MASTERABLE_CATS and status in ("unranked",):
            status = "owned"
        results.append({
            "item": m.item,
            "name": m.item.get("zh"),
            "text": m.text,
            "status": status,
            "box": m.box,
            "via": via,
        })
    return results


def sort_screen_rows(rows):
    """按截图顺序排序：同一行从左到右，行与行从上到下。"""
    with_box = [r for r in rows if r.get("box")]
    others = [r for r in rows if not r.get("box")]
    if not with_box:
        return list(rows)
    with_box.sort(key=lambda r: (r["box"][1], r["box"][0]))
    grouped = []
    for row in with_box:
        y, h = row["box"][1], row["box"][3]
        if grouped and abs(y - grouped[-1][0]["box"][1]) <= max(8, h * 1.2):
            grouped[-1].append(row)
        else:
            grouped.append([row])
    out = []
    for group in grouped:
        group.sort(key=lambda r: r["box"][0])
        out.extend(group)
    return out + others


QUANTITY_RE = re.compile(r"^[^0-9]{0,2}([0-9]{1,7})$")


def _quantity(line):
    # 数量框里的数字置信度通常 0.85 以上；暗器 / 图标残影常被读成 0.3~0.6 的假数字
    if line.get("quantity_zone") and float(line.get("score") or 0) < 0.65:
        return None
    text = unicodedata.normalize("NFKC", (line.get("text") or "").strip())
    text = text.replace(",", "").replace("，", "").replace(" ", "")
    if line.get("quantity_zone"):
        match = re.fullmatch(r"[^0-9]{0,2}([0-9]{1,7})[^0-9]{0,2}", text)
    else:
        match = QUANTITY_RE.fullmatch(text)
    if not match:
        return None
    value = int(match.group(1))
    return value if 0 < value <= 9999999 else None


RELIC_GRADE_WORDS = (("完整", "完整"), ("优良", "优良"), ("无瑕", "无瑕"),
                     ("无暇", "无瑕"), ("光辉", "光辉"))

# 圣装战甲 / 守护的这三类部件在仓库里只会以“设计图”形式出现（成品是铸造产物，不进仓库）
WARFRAME_COMPONENT_WORDS = ("机体", "系统", "头部神经光元")


def _compact_text(text):
    return re.sub(r"[\s·|｜]", "", text or "")


def _needs_blueprint_suffix(item):
    """匹配到的是不是“本应带设计图后缀”的圣装战甲成品部件。

    如果 OCR 把“设计图”漏读或拆到下一行没拼上，文字会先匹配到这个成品部件；
    此时不能把它记进图鉴，而要尝试找回同一张卡片的设计图后缀行。
    """
    if (item.get("cat") or "") != "部件":
        return False
    zh = item.get("zh") or ""
    if not zh.startswith("圣装"):
        return False
    if "设计图" in zh or "蓝图" in zh:
        return False
    return zh.replace(" ", "").endswith(WARFRAME_COMPONENT_WORDS)


def _find_blueprint_suffix_line(box, merged_lines, used):
    """在合并后的行里找紧邻这张卡片、且还没被用掉的“设计图 / 蓝图”后缀行。"""
    x, y, w, h = box
    best, best_score = None, None
    for idx, other in enumerate(merged_lines):
        if idx in used:
            continue
        text = other.get("text") or ""
        compact = _compact_text(text)
        if not any(word in compact for word in ("设计图", "蓝图", "图纸")):
            continue
        if compact not in ("设计图", "蓝图", "图纸") and not _suffix_only(text):
            continue
        ob = other.get("box")
        if not ob:
            continue
        ox, oy, ow, oh = ob
        vgap = oy - (y + h)
        overlap = min(x + w, ox + ow) - max(x, ox)
        below = -10 <= vgap <= max(96, h * 2.5) and overlap >= min(w, ow) * 0.12
        hgap = ox - (x + w)
        same_line = abs((oy + oh / 2.0) - (y + h / 2.0)) <= max(6, min(h, oh) * 0.6)
        side = same_line and -6 <= hgap <= max(120, w * 0.6)
        score = None
        if below:
            score = max(0, vgap) + abs((x + w / 2.0) - (ox + ow / 2.0)) * 0.2
        if side:
            s2 = max(0, hgap) + 5
            score = s2 if score is None else min(score, s2)
        if score is not None and (best_score is None or score < best_score):
            best, best_score = idx, score
    return best


def _split_relic_grade(text):
    """从一行文字里分离遗物精炼等级（完整/优良/无瑕/光辉）。"""
    raw = (text or "").strip()
    for word, grade in RELIC_GRADE_WORDS:
        if word in raw:
            cleaned = raw.replace(word, "").replace("等级", "").strip()
            return grade, cleaned
    return None, raw


def parse_inventory(lines, matcher):
    """解析“仓库 / 出售”界面：记录仓库里出现的全部图鉴条目与数量。

    国服仓库中单个物品不显示数字，因此已识别但没有数量框的条目数量为 1。
    遗物会把卡片上的 完整/优良/无瑕/光辉 精炼等级一起记录，分别计数。
    """
    quantities = []
    for line in lines:
        if line.get("box"):
            value = _quantity(line)
            if value is not None:
                quantities.append((value, line["box"], float(line.get("score") or 0)))

    # 先分离遗物精炼等级文字，避免它被合并进名称导致匹配失败
    grade_boxes = []
    name_lines = []
    for line in lines:
        if line.get("quantity_zone"):
            continue
        text = line.get("text") or ""
        grade, cleaned = _split_relic_grade(text)
        if grade and line.get("box"):
            grade_boxes.append((grade, line["box"]))
            if len(cleaned) < 2:
                continue
            new_line = dict(line)
            new_line["text"] = cleaned
            name_lines.append(new_line)
        else:
            name_lines.append(line)

    results = {}
    relic_rows = []
    merged_lines = merge_name_lines(name_lines)
    used_suffix = set()
    for index, line in enumerate(merged_lines):
        if index in used_suffix:
            continue
        box = line.get("box")
        if not box:
            continue
        text = line.get("text") or ""
        match = matcher.match_line(text, box, accept=_is_scan)
        if not match or match.item.get("cat") not in RECORD_CATS:
            continue
        item = match.item
        compact = _compact_text(text)
        if _needs_blueprint_suffix(item) and "设计图" not in compact and "蓝图" not in compact:
            # 圣装战甲的 机体 / 系统 / 头部神经光元 在仓库里只以设计图形式存在；
            # 这里匹配到成品部件，说明“设计图”后缀被 OCR 拆走了。
            # 先尝试把紧邻的独立“设计图”行拼回来，拼不上就跳过，宁可不记也不记错。
            sup = _find_blueprint_suffix_line(box, merged_lines, used_suffix)
            fixed = None
            if sup is not None:
                suffix_text = (merged_lines[sup].get("text") or "").strip()
                new_match = matcher.match_line(f"{text} {suffix_text}", box, accept=_is_scan)
                if (new_match is not None and new_match.item.get("cat") == "部件"
                        and ("设计图" in (new_match.item.get("zh") or "")
                             or "Blueprint" in (new_match.item.get("uid") or ""))):
                    match = new_match
                    item = new_match.item
                    used_suffix.add(sup)
                    fixed = item
            if fixed is None:
                continue
        extra_via = ""
        if item.get("cat") in MASTERABLE_CATS:
            # 仓库模式不会产出战甲/武器本体；如果只匹配到本体名，说明名称还没读全
            # （正常名称一定带“设计图 / 机体 / 系统 / 头部神经光元”等后缀），
            # 这里宁可不记录，也不能猜成别的部件或反向改母体状态
            continue
        if item.get("cat") not in {"部件", "遗物", "赋能"}:
            continue
        x, y, w, h = box
        best = None
        for value, quantity_box, conf in quantities:
            qx, qy, qw, qh = quantity_box
            gap = y - (qy + qh)
            dx = abs(qx - x)
            if -12 <= gap <= 190 and dx <= 75 and qx <= x + w:
                distance = max(0, gap) + dx * 1.5
                # 先按距离取同一张卡片正上方的数量标签，再参考识别置信度
                key = (-round(distance, 1), round(conf, 2))
                if best is None or key > best[0]:
                    best = (key, value)
        quantity = best[1] if best else 1
        is_arcane = item.get("cat") == "赋能"
        is_relic = item.get("cat") == "遗物"
        item_id = item["id"]
        via = "仓库数量" if best else "仓库（单个不显示数字）"
        if extra_via:
            via = f"{extra_via} · {via}"
        if is_relic:
            # 遗物等级等所有遗物卡片收齐后一对一归属，避免抢到旁边卡片的等级文字
            relic_rows.append({"item": item, "quantity": quantity, "box": box, "via": via})
            continue
        # 同一赋能可能同时有多张不同等级的卡片，分开保留
        key = f"{item_id}@{int(x)}_{int(y)}" if is_arcane else item_id
        old = results.get(key)
        if old is not None and old["quantity"] >= quantity and best is None:
            continue
        row = {
            "item": item,
            "name": item.get("zh"),
            "status": "owned",
            "quantity": quantity,
            "box": box,
            "via": via,
        }
        if is_arcane:
            # 等级由卡片上的 5 个点在后处理里识别（arcane_rank.fill_arcane_ranks）
            row["arcane_rank"] = None
        results[key] = row

    # 遗物精炼等级：每张卡片只认自己最近的等级文字（一对一）。
    # 卡片上没写等级（完整/优良/无瑕/光辉）就是“完整”，扫不到数字时数量按 1 计，
    # 否则仓库模式里这条遗物就看不到数量。
    pairs = []
    for index, row in enumerate(relic_rows):
        rx, ry, rw, rh = row["box"]
        cx, cy = rx + rw / 2.0, ry + rh / 2.0
        for gi, (grade, gbox) in enumerate(grade_boxes):
            gx, gy, gw, gh = gbox
            dx = abs((gx + gw / 2.0) - cx)
            dy = abs((gy + gh / 2.0) - cy)
            if dx <= max(rw * 1.2, 130) and dy <= 150:
                pairs.append((dx + dy, index, gi, grade))
    pairs.sort()
    grade_of = {}
    used_grades = set()
    for _score, index, gi, grade in pairs:
        if index in grade_of or gi in used_grades:
            continue
        grade_of[index] = grade
        used_grades.add(gi)
    for index, row in enumerate(relic_rows):
        state = grade_of.get(index, "完整")
        quantity = max(1, int(row.get("quantity") or 1))
        key = f"{row['item']['id']}|{state}"
        old = results.get(key)
        if old is not None:
            old["quantity"] = max(old["quantity"], quantity)
            continue
        results[key] = {
            "item": row["item"],
            "name": row["item"].get("zh"),
            "status": "owned",
            "quantity": quantity,
            "box": row["box"],
            "via": row["via"],
            "relic_state": state,
        }
    return list(results.values())
