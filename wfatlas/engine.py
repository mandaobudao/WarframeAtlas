"""识别引擎：定时截图 → OCR → 名称匹配 → 生成标注数据。

运行在独立后台线程，所有结果通过队列交给界面线程渲染。
全程只读取屏幕像素与本地文件，不改动任何游戏数据。
"""

import queue
import threading
import time

from . import auto_scroll, capture, logutil
from .iconmatch import IconTemplates
from .matcher import Matcher, merge_name_lines
from .ocr import OcrRunner
from .state import STATUS_MASTERED, STATUS_OWNED, STATUS_UNKNOWN


class ScanResult:
    def __init__(self):
        self.ok = False
        self.message = ""
        self.matches = []
        self.unmatched = []
        self.labels = []
        self.region = None
        self.ocr_lines = 0
        self.capture_ms = 0.0
        self.ocr_ms = 0.0
        self.match_ms = 0.0
        self.total_ms = 0.0
        self.engine_name = ""
        self.icon_hits = 0
        self.timestamp = time.time()
        self.hwnd = None
        self.signature = None
        self.auto_scroll_enabled = False
        self.scroll_note = ""
        self.cached = False
        self.groups = []
        # 同一卡片位置识别出多个不同物品：候选列表，等用户在界面选择后才继续
        self.conflicts = []
        # 不确定的识别结果（模糊匹配/低置信度）：等用户在界面确认后才继续
        self.uncertain = []


class RecognitionEngine(threading.Thread):
    def __init__(self, settings, catalog, state, on_auto_mark=None):
        super().__init__(daemon=True)
        self.settings = settings
        self.catalog = catalog
        self.state = state
        self.on_auto_mark = on_auto_mark
        self.results = queue.Queue(maxsize=3)
        self.running = threading.Event()
        self.enabled = threading.Event()
        self._stop = threading.Event()
        self.matcher = Matcher(catalog, float(settings.get("match_threshold", 0.86)))
        self.icons = IconTemplates()
        self.icon_lib = None  # 由主界面注入公开图标哈希库，用于暗卡图标补充
        self.ocr = OcrRunner(settings)
        self.last_detect_at = 0.0
        self.warned = False
        self.scan_count = 0
        self.last_result = None
        self.screen_mode = ("inventory" if settings.get("recognition_mode") == "inventory"
                            else "mastery")
        # 界面处理完一屏结果后通知引擎，确保先显示识别结果再滚动
        self._display_ack = threading.Event()
        # 卡片格冲突（同一位置多个识别结果）时：暂停滚动和识别，等用户确认后再继续
        self._conflict_ack = threading.Event()
        self.awaiting_conflict = False
        # 自动巡检：识别完一屏才滚动一屏，绝不先滚动再识别
        self.auto_scroll = threading.Event()
        # 用户点击停止时：先禁止后续滚动，等当前这屏识别真正结束再停，避免中途卡死
        self._auto_stop_requested = threading.Event()
        self.busy = threading.Event()
        self._scroll_method = None
        self._scroll_switched = False
        self._scroll_stuck = 0
        self._scroll_last_sig = None
        self._scroll_note = ""
        self._scroll_screens = 0
        self._scroll_seen = set()
        self._scroll_idle = 0
        self._scroll_empty = 0
        # 自动滚动是否真的滚到了底部：只有滚到底的整轮扫描才算“仓库快照”
        self.reached_bottom = False
        # 画面未变化时直接复用上次识别结果，避免对同一屏反复跑 OCR
        self._last_scan_sig = None
        self._last_scan_at = 0.0
        self._last_scan_payload = None
        self._last_scan_mode = ""

    # ---- 控制 ----
    def start_engine(self):
        if not self.is_alive():
            self.start()

    def toggle(self):
        if self.enabled.is_set():
            self.disable()
            return False
        self.enable()
        return True

    def enable(self):
        self.last_detect_at = time.time()
        self.warned = False
        self.reached_bottom = False
        self._conflict_ack.clear()
        self.awaiting_conflict = False
        self.screen_mode = ("inventory" if self.settings.get("recognition_mode") == "inventory"
                            else "mastery")
        self.enabled.set()

    def set_screen_mode(self, mode):
        """由核对窗右上角手动切换识别模式：精通模式 / 仓库模式。"""
        self.screen_mode = "inventory" if mode == "inventory" else "mastery"
        self._scroll_last_sig = None
        self._scroll_stuck = 0
        self._scroll_seen = set()
        self._scroll_empty = 0
        self.reached_bottom = False
        self._conflict_ack.clear()
        self.awaiting_conflict = False
        logutil.log(f"识别模式切换为 {self.screen_mode}")

    def notify_displayed(self):
        """界面线程处理完一屏结果后调用，通知引擎可以开始计时滚动。"""
        self._display_ack.set()

    def resolve_conflict(self):
        """用户在冲突选择窗里确认后调用：放行引擎，继续滚动/识别。"""
        self._conflict_ack.set()

    def disable(self):
        self.enabled.clear()
        self._conflict_ack.set()
        self.awaiting_conflict = False
        self.auto_scroll.clear()

    @property
    def is_enabled(self):
        return self.enabled.is_set()

    def shutdown(self):
        self._stop.set()
        self.enabled.clear()

    def reload_matcher(self):
        self.matcher = Matcher(self.catalog, float(self.settings.get("match_threshold", 0.86)))

    # ---- 自动巡检（识别完一屏 → 再滚一屏） ----
    def start_auto_scroll(self, method=None):
        """开启自动滚动：每轮先识别当前屏，识别结果入清单后才向下滚动一屏。"""
        self._auto_stop_requested.clear()
        self._scroll_method = method or self.settings.get("scroll_method", "wheel")
        self._scroll_switched = False
        self._scroll_stuck = 0
        self._scroll_last_sig = None
        self._scroll_note = ""
        self._scroll_screens = 0
        self._scroll_seen = set()
        self._scroll_idle = 0
        self._scroll_empty = 0
        self.reached_bottom = False
        self._conflict_ack.clear()
        self.awaiting_conflict = False
        if self.screen_mode not in ("mastery", "inventory"):
            self.screen_mode = ("inventory" if self.settings.get("recognition_mode") == "inventory"
                                else "mastery")
        self.auto_scroll.set()
        logutil.log(f"自动滚动开启 method={self._scroll_method} mode={self.screen_mode}")

    def stop_auto_scroll(self, note=""):
        if note:
            self._scroll_note = note
        self.auto_scroll.clear()
        self._auto_stop_requested.clear()
        self._conflict_ack.set()
        self.awaiting_conflict = False

    def request_auto_stop(self):
        """用户点击停止：立刻禁止后续滚动，当前屏识别结束后由 run() 真正停住。"""
        self._auto_stop_requested.set()
        self.auto_scroll.clear()
        self._conflict_ack.set()
        self.awaiting_conflict = False

    @property
    def auto_scrolling(self):
        return self.auto_scroll.is_set()

    @staticmethod
    def _collect_unmatched(lines, rows, conflicts):
        """OCR 行里没落在任何已识别/冲突卡片位置上的文字（用于发现缺失图鉴条目）。"""
        boxes = []
        for row in list(rows or []):
            if row.get("box"):
                boxes.append(tuple(row["box"]))
        for conflict in list(conflicts or []):
            for cand in conflict.get("candidates") or []:
                if cand.get("box"):
                    boxes.append(tuple(cand["box"]))

        def near(box):
            x, y, w, h = box
            cx, cy = x + w / 2.0, y + h / 2.0
            for bx, by, bw, bh in boxes:
                if (abs(cx - (bx + bw / 2.0)) <= max(46.0, w * 0.6)
                        and abs(cy - (by + bh / 2.0)) <= max(40.0, h * 2.6)):
                    return True
            return False

        noise = {"仓库", "出售", "名称", "搜索", "全部", "返回", "总计", "圣装部件",
                 "已精通", "已获得", "未获得", "未识别", "最高等级", "无等级"}
        out = []
        for line in lines or []:
            box = line.get("box")
            text = (line.get("text") or "").strip()
            flat = text.replace(" ", "").replace("|", "").replace("｜", "")
            if not box or line.get("quantity_zone") or len(flat) < 2:
                continue
            if flat in noise or near(box):
                continue
            if any(word in flat for word in ("识别屏幕", "停止滚动", "确认并写入", "库模式",
                                             "模式：", "模式:", "选择你仓库", "识别中")):
                continue
            if all(ch.isdigit() or ch in "x×,.%" for ch in flat):
                continue
            out.append(line)
        return out

    def _after_scan_scroll(self, result):
        """滚动必须在 OCR 与名称匹配全部结束之后执行，避免半屏翻页导致漏识别。

        结束条件：滚过一屏之后识别出来的还是之前那些物品，说明仓库已经到底，
        自动滚动自行关闭，采集保持开启，由用户自己按采集快捷键结束。
        """
        # 先等界面把这一屏的结果真正显示出来（清单累积、浮层刷新），再开始等待与滚动，
        # 否则第一屏识别较慢时会让人感觉还没识别完就滚走了
        if not self._display_ack.wait(4.0):
            logutil.log("自动滚动：等待界面显示本屏结果超时，已继续")
        if (not self.auto_scroll.is_set() or self._auto_stop_requested.is_set()
                or self._stop.is_set()):
            return
        # 有待用户确认的结果（同格多物品冲突 / 不确定的模糊匹配）：暂停滚动与识别
        conflicts = getattr(result, "conflicts", None)
        uncertain = getattr(result, "uncertain", None)
        if conflicts or uncertain:
            self.awaiting_conflict = True
            self._scroll_note = "有待确认的识别结果，已暂停滚动与识别，等待确认…"
            logutil.log(f"待确认：冲突 {len(conflicts or [])} 处，不确定结果 {len(uncertain or [])} 条，暂停自动滚动等待确认")
            while (not self._conflict_ack.is_set() and self.auto_scroll.is_set()
                   and not self._stop.is_set()):
                self._conflict_ack.wait(0.1)
            self.awaiting_conflict = False
            if not self.auto_scroll.is_set() or self._stop.is_set():
                return
            self._scroll_note = ""
        self._scroll_screens += 1
        # 当前这屏没识别到任何内容时先保持不动重试，绝不在没识别完当前屏时就开始滚动
        if not result.ok and not result.matches and not result.labels:
            self._scroll_empty += 1
            if self._scroll_empty <= 2:
                self._scroll_note = "本屏还没有识别结果，保持画面不动重试…"
                logutil.log(f"自动滚动：第 {self._scroll_empty} 次未识别到内容，暂不滚动")
                return
            logutil.log("自动滚动：本屏连续 3 次未识别到内容，继续尝试滚动")
        else:
            self._scroll_empty = 0
        sig = result.signature
        if sig is not None and self._similar(sig, self._scroll_last_sig):
            self._scroll_stuck += 1
        else:
            self._scroll_stuck = 0
        self._scroll_last_sig = sig

        ids = {r["item"]["id"] for r in (result.matches or [])
               if isinstance(r, dict) and isinstance(r.get("item"), dict)}
        fresh = ids - self._scroll_seen
        self._scroll_seen |= ids

        if not result.hwnd:
            self.auto_scroll.clear()
            self._scroll_note = "未找到游戏窗口，自动滚动已关闭"
            logutil.log("自动滚动停止：未找到游戏窗口")
            return

        # 连续多屏画面都没变化才判定到底；不依据“有没有新物品”，
        # 暗卡没识别出来也照样继续往下滚。
        if self._scroll_stuck >= 3:
            self.auto_scroll.clear()
            self.reached_bottom = True
            self._scroll_note = "画面连续 3 屏没有变化，已滚动到底部，自动滚动已关闭"
            logutil.log(f"自动滚动停止：连续 3 屏画面无变化，共 {self._scroll_screens} 屏")
            return

        # 画面一屏没动，就改用前台真实滚轮（把鼠标临时移过去再立刻还原）再试
        method = "wheel_cursor" if self._scroll_stuck >= 1 else (self._scroll_method or "wheel")
        pause = float(self.settings.get("scroll_pause", 0.5))
        if self._scroll_screens == 1:
            # 第一屏多留一点时间，确认用户能看清第一屏已经识别完成
            pause = max(pause, 1.2)
        time.sleep(pause)
        # 等待滚动前再确认一次：用户已点停止就绝不再滚动
        if (not self.auto_scroll.is_set() or self._auto_stop_requested.is_set()
                or self._stop.is_set()):
            return
        # 每次最多滚 2 格：一格约半行，两格约一行，保证上下屏有大量重叠，不会跳过整行
        raw_notches = int(self.settings.get("scroll_notches", -2) or -2)
        notches = -min(2, max(1, abs(raw_notches)))
        ok = auto_scroll.advance(result.hwnd, method, notches)
        logutil.log(f"第 {self._scroll_screens} 屏识别 {len(ids)} 项（新增 {len(fresh)}），"
                    f"耗时 {float(getattr(result, 'total_ms', 0.0) or 0) / 1000.0:.1f}s，"
                    f"滚动 method={method} notches={notches} 结果={ok}")
        if not ok:
            self.auto_scroll.clear()
            self._scroll_note = "滚动发送失败，自动滚动已关闭"
            return
        time.sleep(float(self.settings.get("scroll_settle", 0.7)))

    # ---- 主循环 ----
    def run(self):
        self.ocr.warmup()
        while not self._stop.is_set():
            if not self.enabled.is_set():
                time.sleep(0.1)
                continue
            self.busy.set()
            try:
                try:
                    result = self.scan_once()
                except Exception as exc:  # pragma: no cover
                    logutil.log_exception("扫描异常", exc)
                    result = ScanResult()
                    result.message = f"识别异常：{exc}"
                self.last_result = result
                stop_requested = self._auto_stop_requested.is_set()
                if ((getattr(result, "conflicts", None) or getattr(result, "uncertain", None))
                        and not stop_requested):
                    # 新一轮待确认（冲突或不确定结果）：先清掉旧确认，等用户选完再放行
                    self._conflict_ack.clear()
                if stop_requested:
                    # 用户已点停止：这一屏不再弹任何确认窗，冲突/不确定结果直接丢弃，
                    # 已识别出的正常结果照常进清单，随后真正停止且不再滚动
                    result.conflicts = []
                    result.uncertain = []
                result.auto_scroll_enabled = self.auto_scroll.is_set()
                result.scroll_note = self._scroll_note
                self._display_ack.clear()
                if (result.signature is not None and not self.auto_scroll.is_set()
                        and not result.cached):
                    self._last_scan_sig = result.signature
                    self._last_scan_at = time.time()
                    self._last_scan_mode = self.settings.get("scan_mode", "mastery")
                    self._last_scan_payload = {
                        "matches": result.matches,
                        "labels": result.labels,
                        "groups": result.groups,
                        "ocr_lines": result.ocr_lines,
                        "ok": result.ok,
                        "message": result.message,
                    }
                try:
                    self.results.put_nowait(result)
                except queue.Full:
                    try:
                        self.results.get_nowait()
                        self.results.put_nowait(result)
                    except queue.Empty:
                        pass
                # 本屏识别结果已经交给界面之后，才允许滚动到下一屏
                if self.auto_scroll.is_set() and not self._auto_stop_requested.is_set():
                    try:
                        self._after_scan_scroll(result)
                    except Exception as exc:  # pragma: no cover
                        logutil.log_exception("自动滚动异常", exc)
                        self.auto_scroll.clear()
                        self._scroll_note = f"自动滚动异常：{exc}"
                if self._auto_stop_requested.is_set():
                    # 当前屏识别真正结束：此时才停，且不会再滚动
                    self._auto_stop_requested.clear()
                    self.auto_scroll.clear()
                    self.enabled.clear()
                    self._scroll_note = "自动滚动已停止"
                    logutil.log("自动滚动：当前屏识别结束，已停止且未再滚动")
            finally:
                self.busy.clear()
            interval = max(0.3, float(self.settings.get("scan_interval_ms", 1200)) / 1000.0)
            end = time.time() + interval
            while time.time() < end and not self._stop.is_set():
                if not self.enabled.is_set():
                    break
                time.sleep(0.05)

    def scan_once(self):
        result = ScanResult()
        result.timestamp = time.time()
        region, hwnd = capture.target_region(self.settings)
        if not region:
            result.message = "未找到游戏窗口，请确认游戏已以窗口化全屏运行"
            return result
        result.region = region
        result.hwnd = hwnd

        t0 = time.perf_counter()
        image = capture.grab(region)
        t1 = time.perf_counter()
        result.capture_ms = (t1 - t0) * 1000
        result.signature = self._signature(image)

        scan_mode = self.settings.get("scan_mode", "mastery")
        # 同一屏重复扫描时直接复用结果；画面一变就立刻重新识别，做到接近实时
        if (not self.auto_scroll.is_set() and result.signature is not None
                and self._similar(result.signature, self._last_scan_sig)
                and self._last_scan_payload and self._last_scan_mode == scan_mode
                and time.time() - self._last_scan_at < 8.0):
            payload = self._last_scan_payload
            result.matches = payload["matches"]
            result.labels = payload["labels"]
            result.groups = payload.get("groups", [])
            result.ocr_lines = payload["ocr_lines"]
            result.ok = payload["ok"]
            result.message = payload["message"]
            result.cached = True
            result.engine_name = self.ocr.engine_used
            result.total_ms = (time.perf_counter() - t0) * 1000
            return result

        if scan_mode == "mastery":
            return self._scan_mastery(result, image, t0, t1)

        scan_image, offset = self._crop_for_scan(image)
        lines = self.ocr.recognize(scan_image)
        t2 = time.perf_counter()
        result.ocr_ms = (t2 - t1) * 1000
        result.ocr_lines = len(lines)
        result.engine_name = self.ocr.engine_used

        # 合并被拆成两行的物品名，并把坐标换算回窗口坐标
        lines = merge_name_lines(lines)
        ox, oy = offset
        for line in lines:
            if line.get("box"):
                x, y, w, h = line["box"]
                line["box"] = (x + ox, y + oy, w, h)

        matches = self.matcher.match_lines(lines)
        t3 = time.perf_counter()
        result.match_ms = (t3 - t2) * 1000
        result.total_ms = (t3 - t0) * 1000
        result.matches = matches
        matched_boxes = {tuple(m.box) for m in matches if m.box}
        result.unmatched = [l for l in lines if l.get("box") and tuple(l["box"]) not in matched_boxes]

        if not matches:
            result.message = "本屏未识别到图鉴条目"
            return result

        result.ok = True
        self.last_detect_at = time.time()
        self.warned = False

        icon_hits = []
        if self.settings.get("icon_match_enabled", True) and self.icons.ready:
            # 图标模板匹配较慢，每 3 屏做一次，名称识别仍然每屏都跑
            self._icon_tick = getattr(self, "_icon_tick", 0) + 1
            if self._icon_tick % 3 == 1:
                icon_hits = self.icons.match(image, float(self.settings.get("icon_threshold", 0.8)))
                result.icon_hits = len(icon_hits)

        # 先处理图标命中（可能写入自动标记），再生成名称标注，保证状态一致
        labels = self._icon_labels(icon_hits, matches)
        labels += self._build_labels(matches)
        result.labels = labels
        return result

    def _scan_mastery(self, result, image, t0, t1, background=False, progress=None):
        """配备界面：实时在物品右上角标注 已精通 / 未精通。

        只标注，不写本地状态；写入走“精通采集”页的确认流程。
        判定来源：卡片下方的“最高等级 / 无等级”文字 + 精通图标模板。
        配了在线模型时所有文字都由在线模型识别，本地只做文字定位。
        """
        from .mastery_scan import (drop_overlay_labels, parse, parse_inventory,
                                   sort_screen_rows, split_card_grid, split_uncertain)

        # 识别模式完全由用户在 F8 核对窗右上角选择：仓库模式 / 精通模式，不做自动猜测
        inventory_mode = self.screen_mode == "inventory"
        ratio = self.settings.get("mastery_region_ratio")
        if inventory_mode:
            ratio = list(ratio or [0.03, 0.19, 0.99, 0.92])
            ratio[1] = min(float(ratio[1]), 0.19)  # 覆盖仓库第一行部件的数量标签
        scan_image, offset = self._crop_for_scan(image, ratio)
        include_quantities = True
        # 后台逐屏识别（滚动截屏）整屏交给在线模型；前端实时识别始终用本地模型
        use_cloud = bool(background) and self.ocr.cloud_ready()
        scale = None if use_cloud else (
            float(self.settings.get("inventory_ocr_scale", 0.75)) if inventory_mode else None)
        lines = self.ocr.recognize(scan_image, include_quantities=include_quantities,
                                   scale=scale, progress=progress, cloud=use_cloud)
        # 兜底：把误截进来的“已精通 / 已获得 / 未获得”等标注文字丢掉
        lines = drop_overlay_labels(lines)
        t2 = time.perf_counter()
        result.ocr_ms = (t2 - t1) * 1000
        result.ocr_lines = len(lines)
        result.engine_name = "在线模型（整屏识别）" if use_cloud else self.ocr.engine_used

        ox, oy = offset
        for line in lines:
            if line.get("box"):
                x, y, w, h = line["box"]
                line["box"] = (x + ox, y + oy, w, h)

        # 是否开启暗卡强化完全跟随核对窗里的「暗卡强化（图标+强识别）」勾选状态
        use_augment = bool(self.settings.get("icon_augment", True))
        # 实时 / 自动滚动识别：普通模型为主，每屏最多用 PP-OCRv5 server 精修 1 行，
        # 避免 server 单行较慢导致一屏识别太久、自动滚动看起来卡住不滚。
        deep_budget = 0
        if not use_cloud:
            try:
                if self.ocr.strong.deep_available():
                    # 后台逐屏识别可以多给几次 server 精修名额（只在失败/暗卡片格上消耗），
                    # 正常识别不到的卡片宁可用 server 再读也不放过
                    deep_budget = 3 if background else 1
            except Exception:
                deep_budget = 0
        # 暗卡强化：对名称条发暗的卡片单独放大做单行强识别，宁可慢一点也要认准暗卡
        # 在线模型已经整屏认过字，不需要再做暗卡强化
        if use_augment and lines and not use_cloud:
            try:
                from . import card_state
                from .mastery_scan import (card_blocks, is_card_name_line,
                                           _is_equip, _is_scan)
                accept = _is_scan if inventory_mode else _is_equip
                boxed = [line for line in lines
                         if line.get("box") and not line.get("quantity_zone")]
                score_map = {}
                if boxed:
                    scores = card_state.score_many(image, [line["box"] for line in boxed])
                    score_map = {id(line): sc for line, sc in zip(boxed, scores)}
                enhanced_cards = 0
                deep_used_count = 0
                deep_left = deep_budget
                max_dark = 40
                for block in card_blocks(boxed, 1.0):
                    if enhanced_cards >= max_dark:
                        break
                    name_lines = [line for line in block if is_card_name_line(line)]
                    if not name_lines:
                        continue
                    primary = max(name_lines, key=lambda l: len("".join((l.get("text") or "").split())))
                    sc = score_map.get(id(primary))
                    if sc is None or sc > 0.12:
                        continue
                    card_done = False
                    for line in name_lines:
                        text = line.get("text") or ""
                        matched = self.matcher.match_line(text, None, accept=accept) is not None
                        if matched and float(line.get("score") or 0) >= 0.85:
                            continue
                        bx, by, bw, bh = line["box"]
                        left = int(max(0, bx - 6))
                        right = int(min(image.width, bx + bw + 6))
                        top = int(max(0, by - 4))
                        bottom = int(min(image.height, by + bh + 4))
                        if right - left < 16 or bottom - top < 8:
                            continue
                        piece = image.crop((left, top, right, bottom))
                        new_text, new_score = self.ocr.recognize_line(piece)
                        accepted = (new_text and new_score >= 0.35
                                    and self.matcher.match_line(new_text, None, accept=accept) is not None)
                        deep_used = False
                        if not accepted and deep_left > 0:
                            # 快模型认不出时用 PP-OCRv5 server 精修兜底（每屏限 1 行）
                            deep_left -= 1
                            deep_text, deep_score = self.ocr.recognize_line(piece, tier="strong")
                            if (deep_text and deep_score >= 0.30
                                    and self.matcher.match_line(deep_text, None, accept=accept) is not None):
                                new_text, new_score, accepted, deep_used = deep_text, deep_score, True, True
                        card_done = True
                        if deep_used:
                            deep_used_count += 1
                        if accepted:
                            line["text"] = new_text
                            line["score"] = max(float(line.get("score") or 0), new_score)
                            line["via"] = "暗卡深识别(PP-OCRv5)" if deep_used else "暗卡强识别"
                    if card_done:
                        enhanced_cards += 1
                deep_budget = deep_left
                if enhanced_cards:
                    logutil.log(f"暗卡强识别：{enhanced_cards} 张卡片（PP-OCRv5 深识别 {deep_used_count} 行）")
            except Exception as exc:
                logutil.log_exception("暗卡增强失败", exc)

        # 长名称/断行/小字兜底：对拼接后仍匹配不上的卡片格放大重读。
        # 后台整屏已交给在线模型，不再重复请求。
        if not use_cloud:
            try:
                from .mastery_scan import _is_equip, _is_inventory_item, strong_scan_unmatched_cells
                accept_strong = _is_inventory_item if inventory_mode else _is_equip
                lines = strong_scan_unmatched_cells(image, lines, self.matcher, accept_strong,
                                                     self.ocr, max_cells=12,
                                                     max_deep_cells=deep_budget)
            except Exception as exc:
                logutil.log_exception("卡片格强识别失败", exc)

        column_width = None
        if inventory_mode:
            # 仓库模式：只识别仓库条目（部件 / 遗物 / 赋能及仓库里的装备），不做精通白底判定
            rows = parse_inventory(lines, self.matcher)
            if rows:
                from .arcane_rank import fill_arcane_ranks
                fill_arcane_ranks(image, rows)
        else:
            # 精通模式：只识别配备页装备的精通状态，不做仓库数量匹配
            rows = parse(lines, self.matcher)
            if rows and self.settings.get("card_dim_enabled", True):
                from . import card_state
                boxes = [r["box"] for r in rows]
                column_width = card_state.column_width(boxes)
                dims = card_state.classify(
                    image, boxes, float(self.settings.get("dim_sensitivity", 1.0)))
                for row, dim in zip(rows, dims):
                    if dim is True:
                        row["status"] = "hidden"
                        row["via"] = "名称条无白底（未获得）"
                    elif dim is False and row["status"] == "unknown":
                        row["status"] = "owned"
                        row["via"] = "名称条白底（已获得）"
        result.matches = rows

        # 一个卡片区块只留一个识别结果；同一格出现多个不同物品时留给用户选择（conflicts）
        rows, conflicts = split_card_grid(rows)
        result.conflicts = conflicts
        # 严格按截图顺序排列：从上到下、同一行从左到右
        rows = sort_screen_rows(rows)
        # 不确定的结果（模糊匹配/低置信度）不擅自写入，交给界面弹窗让用户确认
        rows, uncertain = split_uncertain(rows)
        result.uncertain = uncertain
        if self.auto_scroll.is_set() or self._auto_stop_requested.is_set():
            # 自动滚动识别中 / 用户请求停止时绝不弹窗阻断：
            # 同格多结果按默认候选（设计图优先 / 高分）继续，不确定结果本次跳过不写入。
            if conflicts:
                defaults = [c.get("default") for c in conflicts if c.get("default") is not None]
                if defaults:
                    rows = sort_screen_rows(rows + defaults)
                logutil.log(f"自动滚动：同格多结果 {len(conflicts)} 处按默认候选继续，不中断滚动")
                result.conflicts = []
            if uncertain:
                samples = []
                for row in uncertain[:8]:
                    raw = (row.get("text") or "").strip()
                    guess = ((row.get("item") or {}).get("zh") or "").strip()
                    samples.append(f"{raw}→{guess}" if raw and guess else (raw or guess))
                logutil.log(f"自动滚动：跳过 {len(uncertain)} 条不确定识别结果，不写入，继续滚动："
                            + " | ".join(samples))
                result.uncertain = []
        if image is not None and (result.conflicts or result.uncertain):
            try:
                from .mastery_scan import attach_dialog_crops
                attach_dialog_crops(result.conflicts, result.uncertain, image)
            except Exception:
                pass
        result.matches = rows

        # 按卡片所在行分组，供界面一行一行核对
        def group_lines(items):
            groups = []
            for row in sorted(items, key=lambda r: r["box"][1]):
                height = row["box"][3]
                if groups and abs(row["box"][1] - groups[-1][0]["box"][1]) <= max(8, height * 1.8):
                    groups[-1].append(row)
                else:
                    groups.append([row])
            return groups

        result.groups = group_lines(rows)
        from .mastery_scan import MASTERABLE_CATS

        # 精通图标只“归属”给最近的卡片，不单独生成无主标签，避免误标别的东西
        icon_mastered = set()
        if (not inventory_mode and self.settings.get("icon_match_enabled", True)
                and self.icons.ready and rows):
            self._icon_tick = getattr(self, "_icon_tick", 0) + 1
            if self._icon_tick % 3 == 1:
                hits = self.icons.match(scan_image, float(self.settings.get("icon_threshold", 0.7)))
                result.icon_hits = len(hits)
                for hit in hits:
                    hx, hy, hw, hh = hit["box"]
                    gx, gy = hx + ox, hy + oy
                    best, best_d = None, 1e9
                    for r in rows:
                        x, y, w, h = r["box"]
                        center_x = x + w / 2.0
                        dx = abs(gx - center_x)
                        dy = gy - y
                        if dx <= max(w * 1.8, 150) and -h * 5.0 <= dy <= h * 1.5:
                            distance = dx + abs(dy) * 0.6
                            if distance < best_d:
                                best, best_d = r, distance
                    if best is not None:
                        icon_mastered.add(id(best))

        # 自动滚动也启用暗卡强化：用公开图标哈希补上 OCR 完全漏掉的卡片
        # （图标库只有可精通装备，只在配备页启用，避免把仓库里的部件/赋能图标误匹配成装备）
        if (use_augment and not inventory_mode
                and getattr(self, "icon_lib", None) is not None and self.icon_lib.ready() and rows):
            try:
                self._icon_augment_rows(image, rows, group_lines(rows))
                rows = sort_screen_rows(rows)
                result.matches = rows
                result.groups = group_lines(rows)
            except Exception as exc:
                logutil.log_exception("自动滚动图标补充失败", exc)

        def label_pos(x, y, w, h):
            """标注紧贴名称框左上方，保证与卡片文字框对齐，不再上下偏离。"""
            return int(max(0, x)), int(max(0, y - 32))

        labels = []
        for r in rows:
            if r["status"] == "unknown":
                continue
            cat = r["item"].get("cat")
            x, y, w, h = r["box"]
            lx, ly = label_pos(x, y, w, h)
            if r["status"] == "hidden":
                labels.append((lx, ly, "未获得", STATUS_UNKNOWN, r["item"]["id"]))
                continue
            if cat == "部件":
                from .catalog import is_prime_part
                parent = self.catalog.parent_of(r["item"])
                mastered_part = (is_prime_part(r["item"]) and parent
                                 and self.state.get_status(parent["id"]) >= STATUS_MASTERED)
                if mastered_part:
                    labels.append((lx, ly, "已精通", STATUS_MASTERED, r["item"]["id"]))
                else:
                    labels.append((lx, ly, "已获得", STATUS_OWNED, r["item"]["id"]))
                continue
            mastered = r["status"] == "mastered" or id(r) in icon_mastered
            if cat in MASTERABLE_CATS:
                # 亮卡但没有“最高等级”：只是“已获得”，不算精通
                text = "已精通" if mastered else "已获得"
            else:
                text = "已获得"
            labels.append((lx, ly, text,
                           STATUS_MASTERED if mastered else STATUS_OWNED, r["item"]["id"]))

        # 记录 OCR 读到但没匹配上图鉴的文字（日志 + 界面“未识别文本”），便于发现缺失/未本地化条目
        try:
            unmatched = self._collect_unmatched(lines, rows, conflicts)
            result.unmatched = unmatched
            sample = []
            for line in unmatched:
                text = (line.get("text") or "").strip()
                if 2 <= len(text) and text not in sample:
                    sample.append(text)
                if len(sample) >= 8:
                    break
            if sample:
                logutil.log("未匹配文本：" + " | ".join(sample))
        except Exception:
            pass
        t3 = time.perf_counter()
        result.match_ms = (t3 - t2) * 1000
        result.total_ms = (t3 - t0) * 1000
        result.labels = labels
        if labels:
            result.ok = True
            self.last_detect_at = time.time()
            self.warned = False
        else:
            result.message = ("本屏未识别到仓库条目，可滚动界面后再看" if inventory_mode
                              else "本屏未识别到战甲/武器/部件，可滚动界面后再看")
        return result

    def _icon_augment_rows(self, image, rows, groups):
        """用公开图标哈希补充 OCR 完全漏掉的暗卡（只补可精通装备）。"""
        from . import card_state
        from .mastery_scan import MASTERABLE_CATS

        icon_lib = getattr(self, "icon_lib", None)
        known = {r["item"]["id"] for r in rows}
        inventory_page = self.screen_mode == "inventory"
        added = 0
        for group in groups:
            xs = sorted(r["box"][0] for r in group)
            if len(xs) < 2:
                continue
            gaps = [b - a for a, b in zip(xs, xs[1:]) if 40 < b - a < 400]
            if not gaps:
                continue
            gaps.sort()
            column = gaps[len(gaps) // 2]
            name_y = min(r["box"][1] for r in group)
            name_h = max(r["box"][3] for r in group)
            columns = set(xs)
            left = xs[0]
            while left - column > 8:
                left -= column
                columns.add(left)
            right = xs[-1]
            while right + column < image.width - 8:
                right += column
                columns.add(right)
            for x in sorted(columns):
                if any(abs(x - known_x) < column * 0.5 for known_x in xs):
                    continue
                icon_h = max(24, column * 0.72)
                top = int(name_y - icon_h * 0.95)
                if top < 0:
                    continue
                crop = image.crop((int(x), top, int(x + column * 0.92), int(top + icon_h)))
                item, distance = icon_lib.match(crop)
                if not item or item["id"] in known:
                    continue
                if item.get("cat") not in MASTERABLE_CATS:
                    continue
                known.add(item["id"])
                status = "owned" if inventory_page else "hidden"
                via = f"图标匹配（距离 {distance}）"
                box = (x, name_y, column * 0.9, name_h)
                if not inventory_page:
                    sc = card_state.score(image, box)
                    if sc is not None and sc >= 0.30:
                        status = "owned"
                        via = f"图标匹配·白底（距离 {distance}）"
                row = {"item": item, "name": item.get("zh"), "status": status,
                       "box": box, "via": via}
                group.append(row)
                rows.append(row)
                added += 1
        if added:
            logutil.log(f"自动滚动图标匹配补充 {added} 张")

    @staticmethod
    def _signature(image):
        """画面指纹：64×64 灰度缩略图。

        只用 24×24 并粗量化时，滚过一整行后因为卡片网格重复会被误判成同一屏；
        提高到 64×64 保留卡片图案与文字差异，滚一行也能明显区分。
        """
        try:
            import numpy as np
            small = image.convert("L").resize((64, 64))
            return np.asarray(small, dtype=np.int16)
        except Exception:
            return None

    @staticmethod
    def _similar(a, b):
        """两张指纹是否算同一屏（允许少量像素因动态背景闪烁变化）。"""
        if a is None or b is None:
            return False
        try:
            import numpy as np
            if getattr(a, "shape", None) != getattr(b, "shape", None):
                return False
            diff = np.abs(a.astype(np.int16) - b.astype(np.int16))
            changed = float((diff > 18).mean())
            return changed < 0.05
        except Exception:
            return False

    def _crop_for_scan(self, image, ratio="default"):
        """只识别物品网格所在区域，减少无关文字，降低 OCR 耗时。

        ratio 为 [左, 上, 右, 下] 的比例，None 则识别整个窗口。
        """
        if ratio == "default":
            ratio = self.settings.get("scan_region_ratio")
        if not ratio or len(ratio) != 4:
            return image, (0, 0)
        w, h = image.size
        left = int(w * max(0.0, min(1.0, ratio[0])))
        top = int(h * max(0.0, min(1.0, ratio[1])))
        right = int(w * max(0.0, min(1.0, ratio[2])))
        bottom = int(h * max(0.0, min(1.0, ratio[3])))
        if right - left < 100 or bottom - top < 100:
            return image, (0, 0)
        return image.crop((left, top, right, bottom)), (left, top)

    def _build_labels(self, matches):
        labels = []
        offset_y = int(self.settings.get("overlay_offset_y", -8))
        for m in matches:
            box = m.box
            if not box:
                continue
            status = self.state.get_status(m.item["id"])
            label = self._status_text(m.item, status)
            # 叠加层与截图区域原点重合，这里使用相对坐标
            x = box[0]
            y = box[1] + offset_y - 30
            if y < 4:
                y = box[1] + box[3] + 6
            labels.append((x, y, label, status, m.item["id"]))
        return labels

    def _status_text(self, item, status):
        masterable = item.get("masterable", True)
        if status == STATUS_MASTERED:
            return "已精通" if masterable else "已收集"
        if status == STATUS_OWNED:
            return "未精通" if masterable else "已获得"
        return "未获得" if masterable else "未收集"

    def _icon_labels(self, icon_hits, matches):
        """图标命中时，关联最近的物品名并自动标记为已精通；只为新标记的条目加图标标签。"""
        if not icon_hits:
            return []
        labels = []
        name_boxes = [(m, m.box) for m in matches if m.box]
        auto_mark = bool(self.settings.get("icon_auto_mark", True))
        changed = []
        for hit in icon_hits:
            hx, hy, hw, hh = hit["box"]
            hcx, hcy = hx + hw / 2, hy + hh / 2
            best, best_dist = None, 1e9
            for m, box in name_boxes:
                bx, by = box[0] + box[2] / 2, box[1] + box[3] / 2
                dist = ((bx - hcx) ** 2 + (by - hcy) ** 2) ** 0.5
                if dist < best_dist:
                    best, best_dist = m, dist
            if best is None or best_dist > 260:
                continue
            if auto_mark and self.state.get_status(best.item["id"]) < STATUS_MASTERED:
                self.state.set_status(best.item["id"], STATUS_MASTERED, save=False)
                changed.append(best.item["id"])
                labels.append((hx, hy - 24, "已精通", STATUS_MASTERED, best.item["id"]))
        if changed:
            self.state.save()
            if self.on_auto_mark:
                try:
                    self.on_auto_mark(changed)
                except Exception:
                    pass
        return labels
