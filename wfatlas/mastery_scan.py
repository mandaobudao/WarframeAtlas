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

# 允许被截图识别的分类：战甲 / 武器 / 守护 / 守护武器 / 曲翼及曲翼武器 / 核桃(遗物) / 部件 / 赋能
# 其余分类（MOD、资源、道具、同伴等）只在图鉴里展示获取方式，不参与识别。
SCAN_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护", "守护武器",
             "曲翼", "曲翼枪械", "曲翼近战", "遗物", "部件", "赋能"}
RECORD_CATS = SCAN_CATS
# 有等级概念、可以“精通”的分类
MASTERABLE_CATS = {"战甲", "主武器", "副武器", "近战武器", "武器", "守护",
                   "守护武器", "曲翼", "曲翼枪械", "曲翼近战"}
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
            names.append((m, bool(line.get("verify_conflict"))))
            continue
        value = _level(line)
        if value is not None:
            levels.append({"value": value, "box": box})

    results = []
    for m, need_confirm in names:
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
            "match_method": "模糊" if need_confirm else getattr(m, "method", ""),
            "match_score": min(float(getattr(m, "score", 0.0) or 0.0), 0.85) if need_confirm
            else getattr(m, "score", 0.0),
        })
    return results


UI_NOISE_WORDS = ("识别屏幕", "停止滚动", "确认并写入", "库模式", "模式：", "模式:",
                  "选择你仓库", "识别中", "已暂停", "上一页", "下一页", "自动滚动",
                  "未获得", "已获得", "已精通", "未识别", "购物车", "取消")
# 与上面标注文字对应（去掉空格/竖线后的紧凑形式），供 drop_overlay_labels 过滤
OVERLAY_LABEL_TEXTS = {re.sub(r"[\s·|｜]", "", w) for w in UI_NOISE_WORDS}


def _join_name_block(block):
    if len(block) == 1:
        return block[0]
    xs = [l["box"][0] for l in block]
    ys = [l["box"][1] for l in block]
    x2 = [l["box"][0] + l["box"][2] for l in block]
    y2 = [l["box"][1] + l["box"][3] for l in block]
    joined = {
        "text": "".join((l.get("text") or "").strip() for l in block),
        "score": min(float(l.get("score") or 0) for l in block),
        "box": (min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys)),
    }
    if any(l.get("verify_conflict") for l in block):
        joined["verify_conflict"] = True
    return joined


def card_blocks(lines, scale=1.0):
    """按“列（x）+ 卡片内行块（y）”把 OCR 行聚成卡片，返回 [[line, ...], ...]。

    同一张卡片上的名称、最高等级 / 无等级、设计图后缀、数量等行都会落进同一块，
    用于按“张”统计暗卡，而不是把一张卡的多行文字当成多张暗卡。
    scale 为坐标缩放倍率（框选识别时图片会放大 2~3 倍）。
    """
    items = []
    for line in lines or []:
        box = line.get("box")
        text = (line.get("text") or "").strip()
        if not box or not text or line.get("quantity_zone"):
            continue
        if re.fullmatch(r"[0-9]+", _compact_text(text)):
            continue
        items.append(line)
    if not items:
        return []
    items_sorted = sorted(items, key=lambda l: l["box"][0] + l["box"][2] / 2.0)
    cols = []
    for line in items_sorted:
        x, y, w, h = line["box"]
        cx = x + w / 2.0
        hit = None
        for col in cols:
            if abs(cx - col["cx"]) <= max(64.0 * scale, min(w, col["w"]) * 0.65):
                hit = col
                break
        if hit is None:
            cols.append({"cx": cx, "w": w, "lines": [line]})
        else:
            hit["lines"].append(line)
    blocks = []
    for col in cols:
        col_lines = sorted(col["lines"], key=lambda l: l["box"][1] + l["box"][3] / 2.0)
        block = []
        block_cy = None
        for line in col_lines:
            x, y, w, h = line["box"]
            cy = y + h / 2.0
            if block and abs(cy - block_cy) <= 84.0 * scale:
                block.append(line)
                block_cy = (block_cy * (len(block) - 1) + cy) / len(block)
            else:
                if block:
                    blocks.append(block)
                block = [line]
                block_cy = cy
        if block:
            blocks.append(block)
    return blocks


RANK_WORD_HINTS = ("最高等级", "无等级", "最等级", "高等级", "未等级")


def is_card_name_line(line):
    """判断一行 OCR 文字是不是卡片物品名（排除“最高等级/无等级”、纯数字、界面噪声）。"""
    if not line or line.get("quantity_zone"):
        return False
    text = (line.get("text") or "").strip()
    if not text:
        return False
    compact = _compact_text(text)
    if not compact:
        return False
    if any(word in compact for word in RANK_WORD_HINTS):
        return False
    if all(ch.isdigit() or ch in "x×.,%|｜-—_·" for ch in compact):
        return False
    if any(word in compact for word in UI_NOISE_WORDS):
        return False
    return True


def _card_name_cells(lines):
    """按“列（x）+ 卡片内行块（y）”把名称行聚成卡片格，返回 [(lines, union_box, text)]。"""
    out = []
    for block in card_blocks(lines, 1.0):
        union = _join_name_block(block)
        out.append((block, union["box"], union["text"]))
    return out


def merge_card_grid_lines(lines):
    """把同一张卡片内被 OCR 拆成多行的名称按卡片格拼回一行，再参与匹配。

    长名字（如“圣装三位一体头部神经光元 设计图”）在卡片上折成 2~3 行，
    甚至把词从中间断开（“圣装三位一体头”+“部神经光元”+“设计图”）。
    按列 + 卡片内行块拼回后，名称才完整。
    """
    cells = _card_name_cells(lines)
    if not cells:
        return list(lines or [])
    return [_join_name_block(block) for block, _box, _text in cells]


def _is_inventory_item(item):
    """仓库模式真正会记录的条目分类（部件 / 遗物 / 赋能），不含战甲武器本体。"""
    return (item.get("cat") or "") in {"部件", "遗物", "赋能"}


def strong_scan_unmatched_cells(image, lines, matcher, accept, ocr, max_cells=12, max_deep_cells=3):
    """把拼起来仍匹配不上图鉴的卡片格逐行放大强识别，修正长名断行/漏字/错字。

    先用 PP-OCRv6 small 快速重读；仍匹配不上、且装了 PP-OCRv5 server 深识别模型时，
    再用它重读（较慢，每屏最多 max_deep_cells 个格子）。匹配成功才替换原文本行。
    """
    if image is None or not lines or matcher is None or ocr is None:
        return lines
    try:
        cells = _card_name_cells(lines)
    except Exception:
        return lines
    if not cells:
        return lines
    deep_available = False
    try:
        deep_available = bool(ocr.strong.deep_available())
    except Exception:
        deep_available = False
    deep_left = max_deep_cells if deep_available else 0

    def matched_ok(text, box):
        if not text:
            return False
        # 匹配到圣装战甲成品部件但没有“设计”字样时不再算失败：
        # 游戏里确实存在铸造出来的成品部件，是否设计图由用户弹窗确认。
        return matcher.match_line(text, box, accept=accept) is not None

    def needs_recheck(text, box):
        return matcher.match_line(text, box, accept=accept) is None

    def read_cell(block, tier):
        parts, scores = [], []
        for line in block:
            bx, by, bw, bh = line["box"]
            left = int(max(0, bx - 4))
            top = int(max(0, by - 3))
            right = int(min(image.width, bx + bw + 4))
            bottom = int(min(image.height, by + bh + 3))
            new_text, new_score = "", 0.0
            if right - left >= 10 and bottom - top >= 8:
                try:
                    piece = image.crop((left, top, right, bottom))
                    if tier == "strong":
                        new_text, new_score = ocr.recognize_line(piece, tier="strong")
                    else:
                        new_text, new_score = ocr.recognize_line(piece)
                except Exception:
                    new_text, new_score = "", 0.0
            if new_text and float(new_score or 0) >= 0.30:
                parts.append(str(new_text).strip())
                scores.append(float(new_score))
            else:
                parts.append((line.get("text") or "").strip())
                scores.append(float(line.get("score") or 0))
        return "".join(parts), scores

    drop_ids = set()
    new_lines = []
    tried = 0
    for block, union_box, text in cells:
        if tried >= max_cells:
            break
        union = _join_name_block(block)
        if any(word in text for word in UI_NOISE_WORDS):
            continue
        if not needs_recheck(text, union_box):
            continue
        tried += 1
        combined, scores = read_cell(block, "fast")
        ok = matched_ok(combined, union_box)
        if not ok and deep_left > 0:
            deep_left -= 1
            deep_text, deep_scores = read_cell(block, "strong")
            if matched_ok(deep_text, union_box):
                combined, scores, ok = deep_text, deep_scores, True
        if not ok:
            continue
        new_line = {"text": combined, "box": union_box,
                    "score": min(scores) if scores else 0.0}
        for line in block:
            drop_ids.add(id(line))
        new_lines.append(new_line)
    if not new_lines:
        return lines
    out = [line for line in lines if id(line) not in drop_ids]
    out.extend(new_lines)
    return out


def drop_overlay_labels(lines):
    """丢弃恰好等于程序标注文字的 OCR 整行（标注层若被截进来时的兜底过滤）。"""
    out = []
    for line in lines or []:
        text = _compact_text(line.get("text") or "")
        if text in OVERLAY_LABEL_TEXTS:
            continue
        out.append(line)
    return out


def crop_dialog_block(image, box, pad=8, target_width=360, max_scale=2.5):
    """裁出 OCR 框附近的截屏区块并放大，供核对弹窗让用户看清识别到的是什么。"""
    if image is None or not box:
        return None
    try:
        from PIL import Image
        x, y, w, h = (float(v) for v in box)
        left = int(max(0, x - pad))
        top = int(max(0, y - pad))
        right = int(min(image.width, x + w + pad))
        bottom = int(min(image.height, y + h + pad))
        if right - left < 4 or bottom - top < 4:
            return None
        crop = image.crop((left, top, right, bottom)).convert("RGB")
        factor = target_width / float(max(1, crop.width))
        factor = max(1.0, min(max_scale, factor, 180.0 / float(max(1, crop.height))))
        if factor > 1.01:
            crop = crop.resize((max(1, int(crop.width * factor)),
                                max(1, int(crop.height * factor))), Image.LANCZOS)
        return crop
    except Exception:
        return None


def attach_row_crop(row, image, box=None):
    """把识别框对应的截屏区块挂到结果行上（row["crop"]）。"""
    if not isinstance(row, dict) or image is None:
        return row
    if row.get("crop") is not None:
        return row
    crop = crop_dialog_block(image, box or row.get("box"))
    if crop is not None:
        row["crop"] = crop
    return row


def attach_dialog_crops(conflicts, uncertain, image):
    """给待确认的冲突候选 / 不确定结果附上对应截屏区块，弹窗里展示给用户分辨。"""
    if image is None:
        return
    for conflict in conflicts or []:
        fallback_box = conflict.get("box")
        for cand in conflict.get("candidates") or []:
            if isinstance(cand, dict):
                attach_row_crop(cand, image, cand.get("box") or fallback_box)
    for row in uncertain or []:
        if isinstance(row, dict):
            attach_row_crop(row, image)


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


def _card_grid_priority(row):
    """同一张卡片区块里出现多条结果时，决定保留哪一条。"""
    item = row.get("item") or {}
    zh = item.get("zh") or ""
    uid = item.get("uid") or ""
    raw = _compact_text(row.get("text") or "")
    is_blueprint = ("设计图" in zh or "蓝图" in zh or "Blueprint" in uid
                    or "设计图" in raw or "蓝图" in raw)
    method = row.get("match_method") or ""
    method_rank = {"精确": 3, "国服": 3, "包含": 2, "模糊": 1}.get(method, 2)
    try:
        score = float(row.get("match_score") or row.get("confidence") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    return (1 if is_blueprint else 0, method_rank, score)


def split_card_grid(rows):
    """按卡片网格聚类；同一格出现多个不同物品时返回冲突候选，交给用户选择。

    仓库 / 配备页都是规则卡片网格（一行 N 个卡片位置，每格最多一个物品）。
    返回 (deduped_rows, conflicts)：
      - 同一格只有一种物品：直接去重，保留最可信的一条；
      - 同一格出现多个不同物品：不擅自替用户决定，该格不进入 deduped_rows，
        放进 conflicts（{"box","candidates","default"}），由界面弹窗让用户选。
    """
    rows = list(rows or [])
    good = [r for r in rows if isinstance(r, dict) and r.get("box") and r.get("item")]
    if len(good) < 2:
        return rows, []
    # 先按 y 分成“行带”（行距远大于卡片内名称行与设计图行的距离，不会把上下两行混在一起）
    ordered = sorted(good, key=lambda r: (r["box"][1] + r["box"][3] / 2.0, r["box"][0]))
    bands = []
    for row in ordered:
        x, y, w, h = row["box"]
        cy = y + h / 2.0
        placed = False
        for band in bands:
            if abs(cy - band["cy"]) <= max(56.0, min(h, band["h"]) * 2.2):
                band["rows"].append(row)
                placed = True
                break
        if not placed:
            bands.append({"cy": cy, "h": h, "rows": [row]})
    # 每一行内按 x 聚成卡片格：不写死列数，一行人 6 格还是 8 格由本行卡片实际位置实时决定
    cells = []
    for band in bands:
        band_rows = sorted(band["rows"], key=lambda r: r["box"][0] + r["box"][2] / 2.0)
        line_cells = []
        for row in band_rows:
            x, y, w, h = row["box"]
            cx = x + w / 2.0
            hit = None
            for cell in line_cells:
                if abs(cx - cell["cx"]) <= max(64.0, min(w, cell["w"]) * 0.65):
                    hit = cell
                    break
            if hit is None:
                line_cells.append({"cx": cx, "w": w, "rows": [row]})
            else:
                hit["rows"].append(row)
        cells.extend(line_cells)
    kept_ids = set()
    conflicts = []
    for cell in cells:
        cell_rows = cell["rows"]
        ids = {(r.get("item") or {}).get("id") for r in cell_rows}
        if len(cell_rows) == 1 or len(ids) == 1:
            kept_ids.add(id(max(cell_rows, key=_card_grid_priority)))
        else:
            best = max(cell_rows, key=_card_grid_priority)
            conflicts.append({
                "box": tuple(best.get("box") or cell_rows[0]["box"]),
                "candidates": list(cell_rows),
                "default": best,
            })
    deduped = [r for r in rows
               if id(r) in kept_ids
               or not (isinstance(r, dict) and r.get("box") and r.get("item"))]
    return deduped, conflicts


def dedupe_card_grid(rows):
    """同一卡片区块只保留一个识别结果（非交互场景的兜底：冲突时按设计图/高分优先）。"""
    deduped, conflicts = split_card_grid(rows)
    if conflicts:
        chosen = [c["default"] for c in conflicts]
        origin = {id(r): i for i, r in enumerate(rows or [])}
        deduped = sorted(deduped + chosen, key=lambda r: origin.get(id(r), 0))
    return deduped


def split_uncertain(rows):
    """把不确定的识别结果（模糊匹配 / 低置信度）挑出来交给用户确认，不擅自发配。"""
    sure, unsure = [], []
    for row in rows or []:
        method = row.get("match_method") or ""
        try:
            score = float(row.get("match_score") or 1.0)
        except (TypeError, ValueError):
            score = 1.0
        if method == "模糊" or (method and score < 0.90):
            unsure.append(row)
        else:
            sure.append(row)
    return sure, unsure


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
    merged_lines = merge_name_lines(merge_card_grid_lines(name_lines))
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
        # 注：圣装战甲的 机体 / 系统 / 头部神经光元 在游戏里既可能是“设计图”也可能是
        # 已铸造的成品部件；卡片上写了“设计图”就匹配设计图，没写就按成品部件记录。
        # 名称被折行/拆字的情况已由 merge_card_grid_lines 拼回整名后再匹配。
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
        need_confirm = bool(line.get("verify_conflict"))
        match_method = "模糊" if need_confirm else getattr(match, "method", "")
        match_score = min(float(getattr(match, "score", 0.0) or 0.0), 0.85) if need_confirm \
            else getattr(match, "score", 0.0)
        if is_relic:
            # 遗物等级等所有遗物卡片收齐后一对一归属，避免抢到旁边卡片的等级文字
            relic_rows.append({"item": item, "quantity": quantity, "box": box, "via": via,
                               "match_method": match_method, "match_score": match_score})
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
            "match_method": match_method,
            "match_score": match_score,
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
            "match_method": row.get("match_method", ""),
            "match_score": row.get("match_score", 0.0),
        }
    return list(results.values())
