"""OCR 文本 → 图鉴条目匹配。

策略优先级：完全一致 > 包含匹配（取最长）> 前缀匹配 > 相似度模糊匹配。
这是纯字符串比对，不依赖任何游戏内部数据。
"""

import difflib
import re

from .catalog import normalize
from .cn_localize import CnLocalizer

NOISE_RE = re.compile(r"^[x×]?\s*\d+[\s,.]?\d*$", re.IGNORECASE)
PART_SUFFIXES = ("设计图", "蓝图", "头部神经光元", "机体", "系统", "枪管", "枪机", "枪托",
                 "握柄", "刀刃", "连接器", "弓臂", "弓弦", "上弓臂", "下弓臂", "总图")

# 遗物代号 OCR 常见形近：字母 O/I/Z/S/G/B 被认成数字 0/1/2/5/6/8（如“中纪 O3”读成“中纪 03”）。
# 比对前把数字还原成字母，两边用同一套规则生成规范键，既能认出错字又不会误配到别的遗物。
_RELIC_NAME_RE = re.compile(r"^(古纪|前纪|中纪|后纪|安魂)([0-9a-z]+)(遗物)$")
_RELIC_DIGIT_MAP = str.maketrans({"0": "o", "1": "i", "2": "z", "5": "s", "6": "g", "8": "b"})


def relic_canonical_key(text):
    """把“中纪 O3 遗物 / 中纪 03 遗物”归一到同一个遗物规范键。"""
    key = normalize(text)
    m = _RELIC_NAME_RE.match(key)
    if not m:
        return None
    return m.group(1) + m.group(2).translate(_RELIC_DIGIT_MAP) + m.group(3)


def _suffix_only(text):
    """判断一行文字是否只是部件后缀（设计图 / 机体 / 头部神经光元…）。"""
    rest = re.sub(r"[\s·]", "", text or "")
    if not rest:
        return False
    changed = True
    while changed and rest:
        changed = False
        for suffix in sorted(PART_SUFFIXES, key=len, reverse=True):
            if rest.startswith(suffix):
                rest = rest[len(suffix):]
                changed = True
                break
    return rest == ""


def merge_name_lines(lines, max_gap=60):
    """把同一物品卡片上被 OCR 拆成两行的名称合并（例如“圣装咏浪之灵头”+“部神经光元 设计图”）。

    只合并垂直相邻、水平明显重叠的行，纯数字/数量行不参与。
    """
    usable = []
    for line in lines:
        text = (line.get("text") or "").strip()
        if not text or NOISE_RE.match(text):
            continue
        box = line.get("box")
        if not box:
            continue
        usable.append({"text": text, "score": line.get("score", 0), "box": list(box)})

    def overlap_x(a, b):
        left = max(a[0], b[0])
        right = min(a[0] + a[2], b[0] + b[2])
        return max(0, right - left)

    merged = True
    rounds = 0
    while merged and rounds < 2:
        merged = False
        rounds += 1
        used = [False] * len(usable)
        out = []
        for i, a in enumerate(usable):
            if used[i]:
                continue
            best_j, best_gap = None, None
            for j, b in enumerate(usable):
                if i == j or used[j]:
                    continue
                a_center_y = a["box"][1] + a["box"][3] / 2
                b_center_y = b["box"][1] + b["box"][3] / 2
                gap = b_center_y - a_center_y
                if gap < 6 or gap > max_gap:
                    continue
                if overlap_x(a["box"], b["box"]) < min(a["box"][2], b["box"][2]) * 0.25:
                    continue
                # OCR 框可能上下重叠，行中心距离比框边缘距离更可靠；同时避免斜着拼到下一列。
                a_center_x = a["box"][0] + a["box"][2] / 2
                b_center_x = b["box"][0] + b["box"][2] / 2
                score = gap + abs(a_center_x - b_center_x) * 0.15
                if best_gap is None or score < best_gap:
                    best_j, best_gap = j, score
            if best_j is not None:
                b = usable[best_j]
                used[i] = used[best_j] = True
                x0 = min(a["box"][0], b["box"][0])
                y0 = min(a["box"][1], b["box"][1])
                x1 = max(a["box"][0] + a["box"][2], b["box"][0] + b["box"][2])
                y1 = max(a["box"][1] + a["box"][3], b["box"][1] + b["box"][3])
                out.append({
                    "text": a["text"] + b["text"],
                    "score": min(a["score"], b["score"]),
                    "box": [x0, y0, x1 - x0, y1 - y0],
                })
                merged = True
            else:
                used[i] = True
                out.append(a)
        usable = out
    # 同一行被拆成两段的名称（例如“圣装虚空残响”+“设计图”小间距分开）横向合并
    usable.sort(key=lambda l: (l["box"][1], l["box"][0]))
    merged_h = []
    for item in usable:
        if merged_h:
            prev = merged_h[-1]
            px, py, pw, ph = prev["box"]
            cx, cy, cw, ch = item["box"]
            gap_x = cx - (px + pw)
            same_line = abs((py + ph / 2.0) - (cy + ch / 2.0)) <= max(6, min(ph, ch) * 0.5)
            if same_line and -2 <= gap_x <= 18:
                left = min(px, cx)
                right = max(px + pw, cx + cw)
                top = min(py, cy)
                bottom = max(py + ph, cy + ch)
                prev["text"] = prev["text"] + item["text"]
                prev["score"] = min(prev["score"], item["score"])
                prev["box"] = [left, top, right - left, bottom - top]
                continue
        merged_h.append({"text": item["text"], "score": item["score"], "box": list(item["box"])})
    # 纯部件后缀行（设计图 / 机体 / 系统 / 头部神经光元…）贴回上方或左侧的名称行，
    # 防止卡片换行后只读到“圣装虚空残响”而漏掉“设计图”
    merged = list(merged_h)
    changed = True
    while changed:
        changed = False
        for i, item in enumerate(merged):
            if not _suffix_only(item["text"]):
                continue
            ix, iy, iw, ih = item["box"]
            best_j, best_score = None, None
            for j, other in enumerate(merged):
                if i == j or _suffix_only(other["text"]):
                    continue
                ox, oy, ow, oh = other["box"]
                overlap = min(ix + iw, ox + ow) - max(ix, ox)
                vgap = iy - (oy + oh)
                score = None
                if overlap >= min(iw, ow) * 0.15 and -10 <= vgap <= max(90, oh * 2.2):
                    score = max(0, vgap) + abs((ix + iw / 2.0) - (ox + ow / 2.0)) * 0.2
                hgap = ix - (ox + ow)
                same_line = abs((iy + ih / 2.0) - (oy + oh / 2.0)) <= max(6, min(ih, oh) * 0.6)
                if same_line and -4 <= hgap <= max(40, ow * 0.25):
                    side_score = max(0, hgap) + 5
                    score = side_score if score is None else min(score, side_score)
                if score is not None and (best_score is None or score < best_score):
                    best_j, best_score = j, score
            if best_j is not None:
                other = merged[best_j]
                ox, oy, ow, oh = other["box"]
                left = min(ox, ix)
                right = max(ox + ow, ix + iw)
                top = min(oy, iy)
                bottom = max(oy + oh, iy + ih)
                other["text"] = other["text"] + item["text"]
                other["score"] = min(other["score"], item["score"])
                other["box"] = [left, top, right - left, bottom - top]
                merged.pop(i)
                changed = True
                break
    return merged


class Match:
    __slots__ = ("item", "score", "method", "text", "box")

    def __init__(self, item, score, method, text, box):
        self.item = item
        self.score = score
        self.method = method
        self.text = text
        self.box = box

    def __repr__(self):
        return f"<Match {self.item.get('zh')} {self.score:.2f} {self.method}>"


class Matcher:
    def __init__(self, catalog, threshold=0.86, localizer=None):
        self.catalog = catalog
        self.threshold = threshold
        self.localizer = localizer or CnLocalizer(catalog)
        self._by_len = {}
        self._by_first = {}
        self._by_prefix3 = {}
        self._relic_alias = {}
        self._build()

    def _build(self):
        for item in self.catalog.items:
            for field in ("zh", "en"):
                key = normalize(item.get(field))
                if not key:
                    continue
                self._by_len.setdefault(len(key), []).append(item)
                self._by_first.setdefault(key[0], []).append((key, item))
                self._by_prefix3.setdefault(key[:3], []).append((key, item))
            if item.get("cat") == "遗物":
                relic_key = relic_canonical_key(item.get("zh") or "")
                if relic_key and relic_key not in self._relic_alias:
                    self._relic_alias[relic_key] = item

    @staticmethod
    def _clean(text):
        text = text.replace("｜", " ").replace("|", " ")
        return text.strip()

    @staticmethod
    def _wants_blueprint(text):
        """屏幕文字本身提到设计图时，才允许匹配到设计图条目。

        OCR 常把“设计图”的“图”字漏读成“设计”，也要按设计图处理。
        """
        return any(word in text for word in ("设计", "藍圖", "蓝图"))

    @staticmethod
    def _acceptable(item, wants_blueprint):
        """成品卡片不能落到“设计图”条目上；文字里写了设计图也只能匹配设计图条目。"""
        is_blueprint = ("设计图" in (item.get("zh") or "")
                        or "Blueprint" in (item.get("uid") or ""))
        if wants_blueprint:
            return is_blueprint
        return not is_blueprint

    def _ok(self, item, wants_blueprint, accept, raw=None):
        """accept 用于限定候选分类（例如配备页只允许战甲/武器/守护/曲翼）。"""
        if not self._acceptable(item, wants_blueprint):
            return False
        if raw is not None and not self._prime_ok(item, raw):
            return False
        return accept is None or accept(item)

    @staticmethod
    def _prime_ok(item, raw):
        """识别文字里没有“圣装 / Prime”时，不允许匹配到圣装条目。

        防止普通战甲 / 武器（尤其没有圣装版本的）被误认成圣装版本。
        """
        name = item.get("zh") or item.get("en") or ""
        if name.startswith("圣装") or "Prime" in name:
            norm = normalize(raw or "")
            if "圣装" not in norm and "prime" not in (raw or "").lower():
                return False
        return True

    def match_line(self, text, box=None, accept=None):
        raw = self._clean(text)
        if not raw:
            return None
        if NOISE_RE.match(raw):
            return None
        wants_blueprint = self._wants_blueprint(raw)

        # 0. 国服规则精确匹配（圣装/设计图/专属译名）；若图鉴里存在同名本体，优先本体
        hit = self.localizer.lookup(raw)
        if hit is not None and self._ok(hit, wants_blueprint, accept, raw):
            own = [h for h in self.catalog.name_index.get(normalize(raw), [])
                   if (accept is None or accept(h)) and self._prime_ok(h, raw)]
            if own:
                return Match(own[0], 1.0, "精确", raw, box)
            return Match(hit, 1.0, "国服", raw, box)

        key = normalize(raw)
        if not key:
            return None

        # 1. 完全一致（含“九”这类单字战甲）
        hits = [h for h in self.catalog.name_index.get(key, [])
                if (accept is None or accept(h)) and self._prime_ok(h, raw)]
        if hits:
            return Match(hits[0], 1.0, "精确", raw, box)
        if len(key) < 2:
            return None

        # 遗物代号形近还原：中纪 03 遗物 → 中纪 O3 遗物（按规范键精确命中，不猜别的遗物）
        relic_key = relic_canonical_key(raw)
        if relic_key:
            item = self._relic_alias.get(relic_key)
            if item is not None and self._ok(item, wants_blueprint, accept, raw):
                return Match(item, 0.99, "精确", raw, box)

        # 2. 包含/前缀组合匹配：取重叠字符数最长的条目
        best = None
        best_len = 0
        n = len(key)
        for i in range(n):
            for j in range(n, i + 1, -1):
                if j - i <= best_len:
                    break
                hits = [h for h in self.catalog.name_index.get(key[i:j], [])
                        if self._ok(h, wants_blueprint, accept, raw)]
                if hits:
                    best = hits[0]
                    best_len = j - i
                    break
        # 行文本只是条目前半段（OCR 截断）时，按重叠长度择优
        for name, item in self._by_prefix3.get(key[:3], []):
            if not self._ok(item, wants_blueprint, accept, raw):
                continue
            if name.startswith(key) and len(key) > best_len:
                best = item
                best_len = len(key)
        if best is not None and best_len >= 2:
            # 名称后面还跟着“机体 / 系统 / 枪管 / 头部神经光元”等部件字样时，
            # 不能把它截断成战甲/武器本体（例如 圣装虚空残响机体 ≠ 圣装虚空残响）
            best_name = normalize(best.get("zh") or best.get("en"))
            remainder = ""
            pos = key.find(best_name) if best_name else -1
            if pos >= 0:
                remainder = key[:pos] + key[pos + len(best_name):]
            if best.get("cat") != "部件" and len(remainder) >= 2:
                best = None
            # 长文本不能只凭一个短前缀就命中总蓝图，继续让完整名称参与相似度比对。
            elif best.get("cat") != "部件" or best_len >= n * 0.6:
                return Match(best, 0.98, "包含", raw, box)

        # 3. 相似度兜底（同首字符、长度接近）
        pool = self._by_first.get(key[0], [])
        best_ratio = 0.0
        best_item = None
        # 长设计图名（如“圣装三位一体头部神经光元 设计图”）常被 OCR 漏字，
        # 允许差 4 个字并把相似度门槛降低一点；短名仍按原阈值，避免误配。
        long_bp = bool(wants_blueprint and n >= 8)
        max_len_diff = 4 if long_bp else 3
        need_ratio = 0.72 if long_bp else self.threshold
        for name, item in pool:
            if abs(len(name) - n) > max_len_diff:
                continue
            if not self._ok(item, wants_blueprint, accept, raw):
                continue
            ratio = difflib.SequenceMatcher(None, key, name).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_item = item
        if best_item is not None and best_ratio >= need_ratio:
            best_name = normalize(best_item.get("zh") or best_item.get("en"))
            pos = key.find(best_name) if best_name else -1
            remainder = (key[:pos] + key[pos + len(best_name):]) if pos >= 0 else ""
            if best_item.get("cat") != "部件" and len(remainder) >= 2:
                return None
            return Match(best_item, best_ratio, "模糊", raw, box)
        return None

    def match_in_cats(self, text, cats, min_ratio=0.55, allow_one_diff=False):
        """只在指定分类里找最像的条目，用于同屏分类纠错与暗卡补字。

        allow_one_diff：同长度且只差一个字也算命中，专门对付暗卡把“蕈菇”认成“草菇”这类情况。
        """
        key = normalize(self._clean(text))
        if len(key) < 2:
            return None
        wants_blueprint = self._wants_blueprint(text)
        best, best_ratio, near = None, 0.0, None
        for item in self.catalog.items:
            if item.get("cat") not in cats:
                continue
            name = normalize(item.get("zh") or "")
            if not name or abs(len(name) - len(key)) > 2:
                continue
            if not self._acceptable(item, wants_blueprint):
                continue
            if not self._prime_ok(item, text):
                continue
            ratio = difflib.SequenceMatcher(None, key, name).ratio()
            if ratio > best_ratio:
                best_ratio, best = ratio, item
            if (allow_one_diff and near is None and len(name) == len(key)
                    and sum(a == b for a, b in zip(key, name)) >= len(key) - 1):
                near = item
        if best is not None and best_ratio >= min_ratio:
            return Match(best, best_ratio, "同屏纠错", text, None)
        if near is not None:
            return Match(near, 0.9, "同屏补字", text, None)
        return None

    def candidates(self, text, accept=None, limit=6, min_ratio=0.45):
        """给不确定的 OCR 文本列出相似候选（供用户手动确认，不直接发配）。"""
        raw = self._clean(text)
        key = normalize(raw)
        if not key:
            return []
        wants_blueprint = self._wants_blueprint(raw)
        pool = self._by_first.get(key[0], [])
        scored, seen = [], set()
        n = len(key)
        for name, item in pool:
            if abs(len(name) - n) > max(6, n // 2):
                continue
            if not self._ok(item, wants_blueprint, accept, raw):
                continue
            ratio = difflib.SequenceMatcher(None, key, name).ratio()
            if ratio < min_ratio or item["id"] in seen:
                continue
            seen.add(item["id"])
            scored.append((ratio, item))
        scored.sort(key=lambda pair: -pair[0])
        return [(item, ratio) for ratio, item in scored[:limit]]

    def match_lines(self, lines):
        """对整屏 OCR 行做匹配，并按条目去重（保留最靠前、面积最大的框）。"""
        results = {}
        for line in lines:
            text = line.get("text", "")
            box = line.get("box")
            m = self.match_line(text, box)
            if not m:
                continue
            item_id = m.item["id"]
            old = results.get(item_id)
            if old is None:
                results[item_id] = m
            elif (m.score, -(box[2] * box[3] if box else 0)) > (old.score, -(old.box[2] * old.box[3] if old.box else 0)):
                results[item_id] = m
        return list(results.values())
