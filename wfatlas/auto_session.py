"""自动滚动截屏 + 后台深识别会话。

流程（全程只在游戏窗口外截图、发送滚轮/按键，不读内存、不注入、不改游戏数据）：
1. 自动向下滚动并逐屏截图：滚动前、每次滚动后都截下来，直到滚不动为止。
   - 仓库模式：滚动后的画面与上一屏几乎一致（像素指纹相似）即判定到底；
   - 精通模式：背景会持续变化，所以改用卡片名称文字行（每行卡片名）是否不变来判定到底。
2. 停止滚动后，把截好的多张截图交给后台线程逐屏识别：每屏整张发给在线模型认字
   （本地模型只做文字定位）。没配置在线模型时本功能不可用。
3. 识别结果逐屏填进 F8 核对窗清单，由用户查看并确认后才写入本地图鉴。
"""

import os
import shutil
import tempfile
import threading
import time

from . import auto_scroll, capture, config, logutil
from .engine import RecognitionEngine, ScanResult

# 最多截取的屏幕数（防止界面异常时无限滚动/无限识别）
MAX_FRAMES = 80
# 仓库模式画面相似判定（与引擎保持一致）
# 精通模式文字行相似判定：名称行重合度达到该比例才认为是同一屏
SAME_TEXT_RATIO = 0.82


class AutoScrollSession:
    def __init__(self, app, panel):
        self.app = app
        self.panel = panel
        self.engine = app.engine
        self.settings = app.settings
        self.mode = "inventory" if getattr(self.engine, "screen_mode", "mastery") == "inventory" else "mastery"
        self.method = self.settings.get("scroll_method", "wheel") or "wheel"
        raw_notches = int(self.settings.get("scroll_notches", -2) or -2)
        # 每次最多滚 2 格：约一行，保证上下屏有重叠不跳行
        self.notches = -min(2, max(1, abs(raw_notches)))
        self.pause = max(0.35, float(self.settings.get("scroll_pause", 0.5) or 0.5))
        self.settle = max(0.45, float(self.settings.get("scroll_settle", 0.7) or 0.7))
        self.tmp_dir = None
        self.frames = []          # [{"index": 1, "path": "..."}]
        self.hwnd = None
        self.region = None
        self.phase = "idle"       # idle / capturing / recognizing / manual / done / aborted
        self.manual = False       # 没有在线模型：只截屏，交给用户手动发给千问
        self.manual_dir = ""
        self.stop_scroll = threading.Event()
        self.stop_recognize = threading.Event()
        self.aborted = threading.Event()
        self.reached_bottom = False
        self.conflicts = []
        self.uncertain = []
        self.done_frames = 0
        self._line_keys = set()
        self._thread = None

    # ---------- 生命周期 ----------
    def start(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="wf_auto_")
        self.phase = "capturing"
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def request_stop(self):
        """用户点击停止 / 再按 F7：停止滚动但继续识别已截屏幕；识别中则提前整理结果。"""
        phase = self.phase
        if phase == "capturing":
            self.stop_scroll.set()
        elif phase == "recognizing":
            self.stop_scroll.set()
            self.stop_recognize.set()
        return phase

    def abort(self):
        """彻底取消（例如用户改用框选识别）：丢弃本次截屏，不填任何结果。"""
        self.aborted.set()
        self.stop_scroll.set()
        self.stop_recognize.set()
        self.phase = "aborted"

    # ---------- 主流程（后台线程） ----------
    def _run(self):
        try:
            self._capture_phase()
            if self.aborted.is_set():
                return
            if not self.frames:
                self._post(lambda: self._finish_error("没有截取到任何屏幕，自动滚动已结束"))
                return
            self._recognize_phase()
            if self.aborted.is_set():
                return
            if self.manual:
                self._post(self._handoff_manual)
                return
            self._post(self._finalize)
        except Exception as exc:
            logutil.log_exception("自动滚动会话异常", exc)
            self._post(lambda e=exc: self._finish_error(f"自动滚动识别失败：{e}"))
        finally:
            if self.tmp_dir:
                shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # ---------- 第 1 步：滚动 + 逐屏截屏 ----------
    def _capture_phase(self):
        region, hwnd = capture.target_region(self.settings)
        if not region:
            raise RuntimeError("未找到游戏窗口，请先切到游戏窗口化全屏")
        if not hwnd:
            hwnd = capture.find_game_window(self.settings.get("capture_window_title") or "Warframe")
        if not hwnd:
            raise RuntimeError("未找到游戏窗口，无法自动滚动")
        self.region, self.hwnd = region, hwnd
        logutil.log(f"自动滚动截屏开始：mode={self.mode} hwnd={hwnd} method={self.method} "
                    f"notches={self.notches}")

        # 点击开始后先等 2 秒再截屏/滚动：留时间给玩家点击游戏窗口把它切到前台
        self._ui_capture("2 秒后开始截屏，请点击游戏窗口把它前置…")
        deadline = time.monotonic() + 2.0
        last_shown = 2
        while True:
            if self.aborted.is_set() or self.stop_scroll.is_set():
                return
            remain = deadline - time.monotonic()
            if remain <= 0:
                break
            sec = max(1, int(remain + 0.999))
            if sec != last_shown:
                last_shown = sec
                self._ui_capture(f"{sec} 秒后开始截屏，请点击游戏窗口把它前置…")
            time.sleep(min(0.1, max(0.01, remain)))

        # 仓库模式先把列表滚回顶部，避免上次停在中间漏掉上半部分；
        # 精通模式（个人档案 → 配备）不做这一步，否则会在该界面疯狂向上滚轮。
        if self.mode == "inventory":
            self._ui_capture("正在把仓库列表滚回顶部…")
            try:
                for _ in range(14):
                    if self.aborted.is_set() or self.stop_scroll.is_set():
                        return
                    auto_scroll.wheel_cursor(hwnd, 2, 0.05)
            except Exception as exc:
                logutil.log_exception("滚回顶部失败，忽略并继续", exc)
            time.sleep(self.settle)

        image = capture.grab(region)
        prev_repr = self._screen_repr(image)
        self._save_frame(image)
        self._ui_capture(f"已截取第 1 屏，开始自动滚动…")
        method = self.method
        tried_cursor = (method == "wheel_cursor")
        empty_streak = 0 if self._repr_count(prev_repr) else 1

        while (not self.aborted.is_set() and not self.stop_scroll.is_set()
               and len(self.frames) < MAX_FRAMES):
            time.sleep(self.pause)
            if not auto_scroll.advance(hwnd, method, self.notches):
                raise RuntimeError("滚动发送失败，已停止自动滚动")
            time.sleep(self.settle)
            image = capture.grab(region)
            cur_repr = self._screen_repr(image)
            same = self._same_repr(cur_repr, prev_repr)

            if same:
                # 可能刚好在动画中，或者 PostMessage 滚轮没生效：再确认一次
                time.sleep(0.5)
                image2 = capture.grab(region)
                cur_repr2 = self._screen_repr(image2)
                if self._same_repr(cur_repr2, prev_repr):
                    if not tried_cursor and method != "wheel_cursor":
                        # 后台滚轮可能被游戏忽略，改用前台真实滚轮再试一次
                        tried_cursor = True
                        method = "wheel_cursor"
                        logutil.log("自动滚动：画面未变化，改用前台滚轮重试")
                        auto_scroll.advance(hwnd, method, self.notches)
                        time.sleep(self.settle)
                        image3 = capture.grab(region)
                        cur_repr3 = self._screen_repr(image3)
                        if not self._same_repr(cur_repr3, prev_repr):
                            image, cur_repr = image3, cur_repr3
                            same = False
                    if same:
                        self.reached_bottom = True
                        logutil.log(f"自动滚动到底：共截取 {len(self.frames)} 屏（mode={self.mode}）")
                        self._ui_capture(f"已滚动到底（共 {len(self.frames)} 屏），开始后台识别…")
                        break
                else:
                    image, cur_repr = image2, cur_repr2
                    same = False

            if self.mode == "mastery" and not self._repr_count(cur_repr):
                # 连续多屏都读不到卡片文字：可能是界面不对，别一直滚下去
                empty_streak += 1
                if empty_streak >= 3:
                    raise RuntimeError("连续多屏未识别到卡片文字，请确认游戏停在配备 / 仓库界面")
            else:
                empty_streak = 0

            self._save_frame(image)
            prev_repr = cur_repr
            self._ui_capture(f"自动滚动截屏中：已截取 {len(self.frames)} 屏…")

        if self.aborted.is_set():
            return
        if not self.reached_bottom:
            reason = "已手动停止滚动" if self.stop_scroll.is_set() else "达到最大截屏数"
            logutil.log(f"自动滚动截屏结束（{reason}）：共截取 {len(self.frames)} 屏（mode={self.mode}）")
            self._ui_capture(f"{reason}（共 {len(self.frames)} 屏），开始后台识别…")

    def _save_frame(self, image):
        index = len(self.frames) + 1
        path = os.path.join(self.tmp_dir, f"frame_{index:03d}.png")
        try:
            image.save(path, "PNG")
        except Exception:
            # 磁盘异常时退回 JPEG，保证画面仍可识别
            path = os.path.join(self.tmp_dir, f"frame_{index:03d}.jpg")
            image.convert("RGB").save(path, "JPEG", quality=95)
        self.frames.append({"index": index, "path": path})

    # ---------- 停止判定 ----------
    def _screen_repr(self, image):
        """当前屏的“是否同一屏”表示：仓库用像素指纹，精通用卡片文字行。"""
        if self.mode == "inventory":
            return RecognitionEngine._signature(image)
        return self._mastery_text_rows(image)

    @staticmethod
    def _repr_count(rep):
        if rep is None:
            return 0
        try:
            return len(rep)
        except Exception:
            return 1

    def _same_repr(self, a, b):
        if self.mode == "inventory":
            return RecognitionEngine._similar(a, b)
        return self._same_text_rows(a, b)

    def _mastery_text_rows(self, image):
        """快速读出当前屏的卡片文字行（每行按从左到右排列），用来和上一屏比较。

        精通模式背景一直在变，不能看画面像素；只要卡片名称那几行的文字不变，
        就说明已经滚不动了。
        """
        from .mastery_scan import UI_NOISE_WORDS, drop_overlay_labels

        ratio = self.settings.get("mastery_region_ratio")
        scan_image, _offset = self.engine._crop_for_scan(image, ratio)
        try:
            lines = self.engine.ocr.recognize(scan_image, include_quantities=False)
        except Exception as exc:
            logutil.log_exception("自动滚动文字判定失败", exc)
            return ()
        lines = drop_overlay_labels(lines)
        noise_words = set(UI_NOISE_WORDS) | {"仓库", "出售", "名称", "搜索", "全部", "返回",
                                             "总计", "圣装部件"}
        items = []
        for line in lines:
            if line.get("quantity_zone"):
                continue
            box = line.get("box")
            text = "".join((line.get("text") or "").split())
            if not box or len(text) < 2:
                continue
            if any(word in text for word in noise_words):
                continue
            if all(ch.isdigit() or ch in "x×.,%" for ch in text):
                continue
            items.append((box[1] + box[3] / 2.0, box[0], text))
        if not items:
            return ()
        items.sort(key=lambda it: it[0])
        band_gap = max(14.0, image.height * 0.018)
        bands = []
        for cy, cx, text in items:
            if bands and abs(cy - bands[-1]["cy"]) <= band_gap:
                bands[-1]["items"].append((cx, text))
            else:
                bands.append({"cy": cy, "items": [(cx, text)]})
        rows = []
        for band in bands:
            band["items"].sort(key=lambda it: it[0])
            rows.append(tuple(text for _cx, text in band["items"]))
        return tuple(rows)

    @staticmethod
    def _same_text_rows(a, b):
        if not a or not b:
            return False
        sa = {text for row in a for text in row}
        sb = {text for row in b for text in row}
        if not sa or not sb:
            return False
        inter = len(sa & sb)
        if inter == 0:
            return False
        ratio = inter / float(len(sa | sb))
        return ratio >= SAME_TEXT_RATIO and abs(len(sa) - len(sb)) <= max(2, len(sa) // 5)

    # ---------- 第 2 步：后台深识别 ----------
    def _prepare_manual(self):
        """没有在线模型：把截图另存到固定目录，交给用户手动发给千问等网页 / 桌面端。"""
        self.phase = "manual"
        self.manual = True
        dest = os.path.join(config.DATA_DIR, "manual_capture")
        try:
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest, exist_ok=True)
            for frame in self.frames:
                shutil.copy2(frame["path"], os.path.join(dest, os.path.basename(frame["path"])))
            self.manual_dir = dest
        except Exception as exc:
            logutil.log_exception("保存手动识别截图失败", exc)
            self.manual_dir = self.tmp_dir or ""
        self._ui_progress(28, f"未配置在线模型：已保存 {len(self.frames)} 张截图，"
                              f"请在弹窗里复制提示词并手动发给千问（{self.manual_dir}）")
        logutil.log(f"后台识别改为手动模式：{len(self.frames)} 屏 -> {self.manual_dir}")

    def _handoff_manual(self):
        """主线程：收拾界面状态，弹出「手动导入」窗口。"""
        panel = self.panel
        panel.capture_running = False
        panel.session = None
        try:
            panel._set_capture_hide(False)
        except Exception:
            pass
        self._set_button("▶ 滚动截屏识别")
        try:
            self.app.overlay.hide()
        except Exception:
            pass
        try:
            panel.open_manual_import(self.manual_dir, len(self.frames), self.mode)
        except Exception as exc:
            logutil.log_exception("打开手动导入窗口失败", exc)

    def _recognize_phase(self):
        if not self.engine.ocr.cloud_ready():
            self._prepare_manual()
            return
        self.phase = "recognizing"
        total = len(self.frames)
        self.engine.screen_mode = self.mode
        conflict_keys, uncertain_keys = set(), set()
        self._ui_progress(28, f"后台识别中（整屏交给在线模型）：0/{total} 屏，请稍候…",
                          "停止后台识别")
        logutil.log(f"后台识别开始：{total} 屏，mode={self.mode}（每屏整张发给在线模型）")

        for index, frame in enumerate(list(self.frames), start=1):
            if self.aborted.is_set() or self.stop_recognize.is_set():
                break
            try:
                from PIL import Image
                image = Image.open(frame["path"]).convert("RGB")
                result = ScanResult()
                result.timestamp = time.time()
                t0 = time.perf_counter()
                t1 = time.perf_counter()
                base_percent = 28.0
                span_percent = 67.0 / max(1, total)

                def on_progress(fraction, idx=index, base=base_percent, span=span_percent):
                    frac = max(0.0, min(1.0, float(fraction or 0.0)))
                    percent = int(base + span * (idx - 1 + frac))
                    text = (f"后台识别中（在线模型）：第 {idx}/{total} 屏"
                            f"（{int(frac * 100)}%）…")
                    self._ui_progress(percent, text)

                self._ui_progress(int(base_percent + span_percent * (index - 1)),
                                  f"后台识别中（在线模型）：正在识别第 {index}/{total} 屏…")
                # 后台逐屏识别：整屏交给在线模型（本地只做文字定位）；没配在线模型时无法使用本功能
                self.engine._scan_mastery(result, image, t0, t1, background=True,
                                          progress=on_progress)
            except Exception as exc:
                logutil.log_exception(f"后台识别第 {index} 屏失败", exc)
                continue
            rows = list(result.matches or [])
            for conflict in (result.conflicts or []):
                key = tuple(sorted({
                    (cand.get("item") or {}).get("id")
                    for cand in (conflict.get("candidates") or []) if cand.get("item")
                }))
                if key and key not in conflict_keys:
                    conflict_keys.add(key)
                    self.conflicts.append(conflict)
            for row in (result.uncertain or []):
                key = ((row.get("text") or "").strip(),
                       (row.get("item") or {}).get("id"))
                if key not in uncertain_keys:
                    uncertain_keys.add(key)
                    self.uncertain.append(row)
            self.done_frames = index
            elapsed = time.perf_counter() - t0
            logutil.log(f"后台识别 {index}/{total} 屏：确定 {len(rows)} 项，"
                        f"冲突 {len(result.conflicts or [])}，不确定 {len(result.uncertain or [])}，"
                        f"耗时 {elapsed:.1f}s")
            percent = 28 + int(67 * index / max(1, total))
            text = f"后台识别中：{index}/{total} 屏，本屏确定 {len(rows)} 项…"
            self._post(lambda rows=rows, p=percent, t=text:
                       self._apply_screen_rows(rows, p, t))

        logutil.log(f"后台识别结束：已识别 {self.done_frames}/{total} 屏，"
                    f"冲突 {len(self.conflicts)} 处，不确定 {len(self.uncertain)} 条")

    # ---------- 第 3 步：回填核对窗（界面线程） ----------
    def _apply_screen_rows(self, rows, percent, text):
        if self.aborted.is_set():
            return
        if rows:
            self.panel.add_results(rows)
            self._append_review_lines(rows)
            self.panel._refresh()
        review = getattr(self.app, "review", None)
        if review is not None:
            try:
                review.set_progress(percent, text)
            except Exception:
                pass
        try:
            self.panel.status.configure(text=text)
        except Exception:
            pass

    def _append_review_lines(self, rows):
        """把本屏确定的结果按行加入逐行核对队列，保持从上到下、从左到右。"""
        try:
            from .mastery_scan import dedupe_card_grid, sort_screen_rows
            ordered = sort_screen_rows(dedupe_card_grid(list(rows or [])))
            groups = []
            for row in ordered:
                box = row.get("box") or (0, 0, 0, 0)
                if groups and abs(box[1] - groups[-1][0][0]) <= max(8, box[3] * 1.8):
                    groups[-1].append((box[1], box[0], row))
                else:
                    groups.append([(box[1], box[0], row)])
            lines = []
            for group in groups:
                group.sort(key=lambda item: item[1])
                ids = [item[2]["item"]["id"] for item in group if item[2].get("item")]
                if ids:
                    lines.append(ids)
            for ids in lines:
                key = tuple(ids)
                if key in self._line_keys:
                    continue
                self._line_keys.add(key)
                self.panel.lines.append(ids)
        except Exception:
            pass

    def _finalize(self):
        if self.aborted.is_set():
            return
        self.engine.screen_mode = self.mode
        panel = self.panel
        review = getattr(self.app, "review", None)
        chosen, picked = [], []
        if self.conflicts:
            try:
                from .ui_collect import ask_conflict_choices
                chosen = ask_conflict_choices(self.app, self.conflicts)
            except Exception as exc:
                logutil.log_exception("冲突选择弹窗失败", exc)
        if self.uncertain:
            try:
                from .ui_collect import ask_uncertain_choices
                picked = ask_uncertain_choices(self.app, self.uncertain)
            except Exception as exc:
                logutil.log_exception("不确定结果确认弹窗失败", exc)
        if chosen:
            panel.add_results(chosen)
            self._append_review_lines(chosen)
        if picked:
            panel.add_results(picked)
            self._append_review_lines(picked)
        # 仓库模式：无论滚到底还是手动停止，都按整轮快照处理，写入时未识别到的按 0 覆盖
        panel.full_scan = (self.mode == "inventory")
        panel._refresh()
        if self.app.review is None:
            try:
                from .ui_collect import ReviewWindow
                self.app.review = ReviewWindow(self.app)
            except Exception:
                pass
        self.app.review_visible = True
        if self.app.review is not None:
            try:
                self.app.review.show()
            except Exception:
                pass
        total_items = len(panel.pending)
        state_text = "已滚动到底" if self.reached_bottom else "已手动停止"
        message = (f"后台识别完成（{state_text}）：共 {len(self.frames)} 屏，清单共 {total_items} 项；"
                   f"请核对后确认是否写入图鉴。")
        if self.mode == "inventory":
            message += " 仓库模式写入时，本次没识别到的部件/遗物/赋能按 0 覆盖。"
        logutil.log(f"自动滚动会话完成：{len(self.frames)} 屏，状态={state_text}，"
                    f"清单={total_items} 项，模式={self.mode}")
        self.phase = "done"
        panel.capture_running = False
        panel.session = None
        try:
            panel._set_capture_hide(False)
        except Exception:
            pass
        self._set_button("▶ 滚动截屏识别")
        try:
            self.app.overlay.hide()
        except Exception:
            pass
        if review is not None:
            try:
                review.set_progress(100, message)
            except Exception:
                pass
        try:
            self.panel.status.configure(text=message)
        except Exception:
            pass
        try:
            self.app.status_var.set(message)
        except Exception:
            pass

    def _finish_error(self, message):
        logutil.log(message)
        panel = self.panel
        self.phase = "done"
        panel.capture_running = False
        panel.session = None
        try:
            panel._set_capture_hide(False)
        except Exception:
            pass
        # 没有完成一轮有效截屏/识别，不做仓库快照覆盖
        panel.full_scan = False
        self._set_button("▶ 滚动截屏识别")
        review = getattr(self.app, "review", None)
        if review is not None:
            try:
                review.set_progress(0, message)
            except Exception:
                pass
        try:
            panel.status.configure(text=message)
        except Exception:
            pass
        try:
            self.app.status_var.set(message)
        except Exception:
            pass

    # ---------- 界面更新辅助 ----------
    def _post(self, fn):
        try:
            self.app.root.after(0, fn)
        except Exception:
            pass

    def _set_button(self, text):
        """只更新「滚动截屏识别」按钮文字，不动旧的「自动滚动识别」按钮。"""
        review = getattr(self.app, "review", None)
        btn = getattr(review, "capture_btn", None)
        if btn is not None:
            try:
                btn.configure(text=text)
            except Exception:
                pass

    def _ui_capture(self, text):
        count = max(1, len(self.frames))
        percent = min(25, 6 + count * 2)

        def apply():
            if self.aborted.is_set():
                return
            review = getattr(self.app, "review", None)
            if review is not None:
                try:
                    review.set_progress(percent, text)
                except Exception:
                    pass
            try:
                self.panel.status.configure(text=text)
            except Exception:
                pass
            try:
                self.app.status_var.set(text)
            except Exception:
                pass

        self._post(apply)

    def _ui_progress(self, percent, text, button_text=None):
        def apply():
            if self.aborted.is_set():
                return
            review = getattr(self.app, "review", None)
            if review is not None:
                try:
                    review.set_progress(percent, text)
                except Exception:
                    pass
            if button_text:
                self._set_button(button_text)
            try:
                self.panel.status.configure(text=text)
            except Exception:
                pass

        self._post(apply)
