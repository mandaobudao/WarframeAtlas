"""OCR 识别封装（RapidOCR / ONNXRuntime，纯本地 CPU 推理，不占用显存）。

针对游戏仓库界面做了三点优化：
1. 只保留“宽扁”文本框，跳过右上角数量标签，减少约 25% 识别量；
2. 使用默认小批次识别，实测比大批次更快；
3. 配了在线模型时本地只做文字检测，认字全部交给在线模型；没配时用本地模型，
   暗卡 / 失败卡片可用 PP-OCRv5 server 单独精修。
"""

import os
import re
import threading
import time

import numpy as np

from . import config
from .ocr_cloud import CLOUD_SCORE, CloudOcr

# 识别模型：有 PP-OCRv5 server 就直接用最好的；没有时才退回 PP-OCRv6 small
STRONG_FAST_PATH = os.path.join(config.ASSET_DIR, "models", "PP-OCRv6_rec_small.onnx")
STRONG_REC_PATH = os.path.join(config.ASSET_DIR, "models", "ch_PP-OCRv5_rec_server.onnx")


def primary_rec_path():
    """普通识别用的模型：PP-OCRv6 small（快，保证能用）；没有时才回退 v5 server。

    更准但很慢的 PP-OCRv5 server 只用于没配在线模型时的失败卡片/暗卡精修（见 StrongRec）。
    """
    if os.path.exists(STRONG_FAST_PATH):
        return STRONG_FAST_PATH
    if os.path.exists(STRONG_REC_PATH):
        return STRONG_REC_PATH
    return None


def _consensus_quantity_records(engine, quantity_crops, base_rec):
    """数量标签多遍识别：原图 + 两种放大/锐化/对比度方案，数字多数一致才采用。"""
    if not quantity_crops or not base_rec or engine is None:
        return base_rec
    try:
        import re as _re
        from PIL import Image as _PILImage, ImageEnhance, ImageFilter, ImageOps

        def _variant(arr, mode):
            pil = _PILImage.fromarray(arr[:, :, ::-1])
            if mode == 1:
                img = ImageOps.autocontrast(pil.convert("L"), cutoff=1)
                img = ImageEnhance.Contrast(img).enhance(1.7)
                img = img.filter(ImageFilter.UnsharpMask(radius=1.5, percent=150, threshold=2))
                img = img.resize((max(1, img.width * 2), max(1, img.height * 2)), _PILImage.LANCZOS)
                img = img.convert("RGB")
            else:
                img = ImageOps.autocontrast(pil.convert("RGB"), cutoff=1)
                img = ImageEnhance.Contrast(img).enhance(1.5)
                img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=120, threshold=2))
                img = img.resize((max(1, int(img.width * 1.5)), max(1, int(img.height * 1.5))),
                                 _PILImage.LANCZOS)
            return np.array(img)[:, :, ::-1].copy()

        def _batch_rec(arrs):
            out = []
            for s in range(0, len(arrs), 8):
                chunk = arrs[s:s + 8]
                try:
                    part, _ = engine.text_rec(chunk)
                except Exception:
                    part = []
                for i in range(len(chunk)):
                    try:
                        out.append((str(part[i][0] or ""), float(part[i][1] or 0.0)))
                    except Exception:
                        out.append(("", 0.0))
            return out

        alt1 = _batch_rec([_variant(c, 1) for c in quantity_crops])
        alt2 = _batch_rec([_variant(c, 2) for c in quantity_crops])
        disagree = 0
        merged = []
        for i, (raw_text, raw_score) in enumerate(base_rec):
            raw_text = str(raw_text or "")
            raw_score = float(raw_score or 0.0)
            t1, s1 = alt1[i] if i < len(alt1) else ("", 0.0)
            t2, s2 = alt2[i] if i < len(alt2) else ("", 0.0)
            votes = []
            for text, score in ((raw_text, raw_score), (t1, s1), (t2, s2)):
                digits = "".join(_re.findall(r"\d+", str(text or "")))
                if digits:
                    votes.append((digits, score, str(text)))
            chosen = (raw_text, raw_score)
            if votes:
                counts = {}
                for digits, _score, _text in votes:
                    counts[digits] = counts.get(digits, 0) + 1
                best_digits, best_count = max(counts.items(), key=lambda kv: kv[1])
                if best_count >= 2:
                    same = [v for v in votes if v[0] == best_digits]
                    same.sort(key=lambda v: v[1], reverse=True)
                    chosen = (best_digits, same[0][1])
                else:
                    disagree += 1
                    votes.sort(key=lambda v: v[1], reverse=True)
                    chosen = (votes[0][0], votes[0][1])
            merged.append(chosen)
        if disagree:
            try:
                from . import logutil
                logutil.log(f"数量像素复读：{disagree} 条三遍结果不一致，已按高置信度选择")
            except Exception:
                pass
        return merged
    except Exception:
        return base_rec


def _prepare_line(image, upscale=3.0):
    """暗卡 / 小字单行预处理：拉直方图 + 加对比度 + 锐化 + 放大，返回 BGR 数组。"""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    crop = image.convert("RGB")
    gray = ImageOps.autocontrast(crop.convert("L"), cutoff=1)
    gray = ImageEnhance.Contrast(gray).enhance(1.8)
    gray = gray.filter(ImageFilter.UnsharpMask(radius=2, percent=160, threshold=2))
    gray = gray.convert("RGB")
    if upscale and upscale != 1.0:
        gray = gray.resize((max(1, int(gray.width * upscale)),
                            max(1, int(gray.height * upscale))), Image.LANCZOS)
    return np.array(gray)[:, :, ::-1].copy()


class OcrEngine:
    def __init__(self):
        self._engine = None
        self._fast_engine = None
        self._lock = threading.Lock()
        self.last_elapse = 0.0

    def _ensure(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR
            # 主识别直接使用当前可用的最好模型（PP-OCRv5 server > PP-OCRv6 small > 自带）
            kwargs = {"intra_op_num_threads": 8, "inter_op_num_threads": 1}
            path = primary_rec_path()
            if path:
                kwargs["rec_model_path"] = path
            self._engine = RapidOCR(**kwargs)
        return self._engine

    def _ensure_fast(self):
        """数量标签用的小模型（PP-OCRv6 small），只读短数字，不拖慢主识别。"""
        if self._fast_engine is None:
            from rapidocr_onnxruntime import RapidOCR
            kwargs = {"intra_op_num_threads": 8, "inter_op_num_threads": 1}
            if os.path.exists(STRONG_FAST_PATH):
                kwargs["rec_model_path"] = STRONG_FAST_PATH
            self._fast_engine = RapidOCR(**kwargs)
        return self._fast_engine

    def use_strong_rec(self):
        """主识别是否已经在用专门的强识别模型（v5 server 或 v6 small）。"""
        return primary_rec_path() is not None

    def recognize_line(self, image, upscale=3.0):
        """单行小字识别（暗卡名称条）：返回 (text, score)。"""
        arr = _prepare_line(image, upscale)
        start = time.perf_counter()
        try:
            with self._lock:
                rec, _ = self._ensure().text_rec([arr])
        except Exception:
            return "", 0.0
        self.last_elapse = (time.perf_counter() - start) * 1000
        if not rec:
            return "", 0.0
        return str(rec[0][0] or ""), float(rec[0][1])

    def warmup(self):
        """预热模型，避免第一次识别过慢。"""
        try:
            img = np.full((96, 320, 3), 255, dtype=np.uint8)
            engine = self._ensure()
            boxes, _ = engine.text_det(img)
            if boxes is not None and len(boxes):
                engine.text_rec(engine.get_crop_img_list(img, engine.sorted_boxes(boxes)))
        except Exception:
            pass

    def recognize(self, image, scale=1.0, min_ratio=2.0, include_quantities=False,
                  progress=None, cloud=False):
        """返回 [{'text','score','box':(x,y,w,h)}]，坐标相对传入图像。

        本地模型负责文字检测（定位）；cloud=True 时认字整屏交给在线模型，
        不指定 cloud 时全部用本地模型。progress 为可选回调 function(0~1)。
        """
        engine = self._ensure()
        if scale and abs(scale - 1.0) > 0.01:
            w, h = image.size
            image = image.resize((max(1, int(w * scale)), max(1, int(h * scale))))
        arr = np.array(image.convert("RGB"))[:, :, ::-1].copy()

        start = time.perf_counter()
        with self._lock:
            dt_boxes, _ = engine.text_det(arr)
            if dt_boxes is None:
                self.last_elapse = (time.perf_counter() - start) * 1000
                return []
            boxes = engine.sorted_boxes(dt_boxes)
            kept = []
            for b in boxes:
                xs = [p[0] for p in b]
                ys = [p[1] for p in b]
                w = max(xs) - min(xs)
                h = max(ys) - min(ys)
                if w < (8 if include_quantities else 40) or h <= 0:
                    continue
                # 精通扫描跳过窄高小框；仓库扫描保留它们以读取部件数量。
                if not include_quantities and w / h < min_ratio and w < 90:
                    continue
                kept.append(b)
            if not kept:
                self.last_elapse = (time.perf_counter() - start) * 1000
                return []
            crops = engine.get_crop_img_list(arr, kept)
            rec_boxes = list(kept)
            quantity_crops = []
            if include_quantities:
                # 整屏检测会漏掉卡片左上角的小数字；把名称上方的小区域放大后直接识别。
                for b in kept:
                    xs = [p[0] for p in b]
                    ys = [p[1] for p in b]
                    if max(xs) - min(xs) < 100:
                        continue
                    unit = scale or 1.0
                    x0 = max(0, int(min(xs) - 5 * unit))
                    x1 = min(arr.shape[1], int(min(xs) + 110 * unit))
                    y1 = int(min(ys) - 120 * unit)
                    y0 = max(0, int(y1 - 70 * unit))
                    if x1 <= x0 or y1 - y0 < 30:
                        continue
                    crop = arr[y0:y1, x0:x1]
                    if not crop.size:
                        continue
                    crop = np.repeat(np.repeat(crop, 2, axis=0), 2, axis=1)
                    quantity_crops.append(crop)
                    rec_boxes.append(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                                              dtype=np.float32))
            if cloud and self.cloud.ready():
                # 后台整屏识别：整张截图发一次；行数对不齐时再按文字块批量发，仍然只用在线模型
                from PIL import Image as _PILImage
                pillars = [_PILImage.fromarray(np.ascontiguousarray(c[:, :, ::-1]))
                           for c in crops]
                texts = self.cloud.recognize_screen(image, len(crops))
                if texts is None:
                    texts = self.cloud.recognize_many(pillars)
                rec = [[t, CLOUD_SCORE] if t else ["", 0.0] for t in texts]
                quantity_rec = []
                if quantity_crops:
                    q_pillars = [_PILImage.fromarray(np.ascontiguousarray(c[:, :, ::-1]))
                                 for c in quantity_crops]
                    q_texts = self.cloud.recognize_many(q_pillars)
                    quantity_rec = [[t, CLOUD_SCORE] if t else ["", 0.0] for t in q_texts]
                if progress is not None:
                    try:
                        progress(1.0)
                    except Exception:
                        pass
            else:
                rec, _ = engine.text_rec(crops)
                quantity_rec = []
                if quantity_crops:
                    # 数量标签都是短数字；主识别已是 v6 small 时直接复用同一引擎
                    try:
                        if primary_rec_path() == STRONG_FAST_PATH:
                            quantity_rec, _ = engine.text_rec(quantity_crops)
                        else:
                            quantity_rec, _ = self._ensure_fast().text_rec(quantity_crops)
                    except Exception:
                        quantity_rec, _ = engine.text_rec(quantity_crops)
                    # 前端识别同样对数量做多遍复核，减少 3/8、4/9 这类误读
                    try:
                        q_engine = engine if primary_rec_path() == STRONG_FAST_PATH else self._ensure_fast()
                        quantity_rec = _consensus_quantity_records(q_engine, quantity_crops, quantity_rec)
                    except Exception:
                        pass
            if quantity_rec:
                rec.extend(quantity_rec or [])
        self.last_elapse = (time.perf_counter() - start) * 1000

        factor = scale or 1.0
        lines = []
        for index, (box, item) in enumerate(zip(rec_boxes, rec)):
            try:
                text, score = item[0], item[1]
            except Exception:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            if not text:
                continue
            line = {
                "text": str(text),
                "score": float(score),
                "box": (min(xs) / factor, min(ys) / factor,
                        (max(xs) - min(xs)) / factor, (max(ys) - min(ys)) / factor),
            }
            if index >= len(kept):
                line["quantity_zone"] = True
            lines.append(line)
        return lines


class StrongRec:
    """暗卡专用的强识别：PP-OCRv5 server 识别模型，只跑识别不跑检测。

    只对已经定位到的卡片名称条做一次放大识别，所以不会拖慢整屏识别；
    模型文件缺失时自动退回普通识别，程序照常可用。
    """

    def __init__(self):
        self._engines = {}
        self._lock = threading.Lock()
        self.last_ms = 0.0

    def available(self):
        return primary_rec_path() is not None

    def deep_available(self):
        """PP-OCRv5 server 深识别模型是否存在（约 1.5~2 秒一张）。"""
        return os.path.exists(STRONG_REC_PATH)

    def _ensure(self, tier="fast"):
        if tier in self._engines:
            return self._engines[tier]
        # fast = PP-OCRv6 small（约 0.1 秒/行）；strong = PP-OCRv5 server（约 1.5~3 秒/行，更准）
        path = STRONG_FAST_PATH if tier == "fast" else STRONG_REC_PATH
        if not os.path.exists(path):
            return None
        from rapidocr_onnxruntime import RapidOCR
        engine = RapidOCR(use_det=False, use_cls=False, rec_model_path=path,
                          rec_batch_num=8, intra_op_num_threads=8,
                          inter_op_num_threads=1)
        self._engines[tier] = engine
        return engine

    def warmup(self):
        """后台预热快模型，避免第一次遇到暗卡时卡一下。"""
        if not self.available():
            return
        try:
            engine = self._ensure("fast")
            if engine is not None:
                engine.text_rec([np.full((48, 320, 3), 255, dtype=np.uint8)])
        except Exception:
            pass

    def recognize(self, image, upscale=3.0, tier="fast"):
        """单行识别：image 为 PIL 裁剪块，返回 (text, score)。

        tier="fast" 用 PP-OCRv6 small（约 0.1 秒），tier="strong" 用可选的 PP-OCRv5 server
        （约 1.5~2 秒，只在装了该模型并显式开启时才用）。
        """
        if not self.available():
            return "", 0.0
        arr = _prepare_line(image, upscale)
        start = time.perf_counter()
        try:
            with self._lock:
                engine = self._ensure(tier)
                if engine is None:
                    return "", 0.0
                rec, _ = engine.text_rec([arr])
        except Exception:
            return "", 0.0
        self.last_ms = (time.perf_counter() - start) * 1000
        if not rec:
            return "", 0.0
        text, score = rec[0][0], rec[0][1]
        return str(text or ""), float(score)

    def recognize_many(self, images, tier="strong", upscale=3.0):
        """批量放大锐化后单行识别，用于后台全量二次校验。"""
        if not images or not self.available():
            return [("", 0.0)] * len(images)
        arrs = [_prepare_line(im, upscale) for im in images]
        out = []
        for start in range(0, len(arrs), 8):
            chunk = arrs[start:start + 8]
            try:
                with self._lock:
                    engine = self._ensure(tier)
                    if engine is None:
                        rec = []
                    else:
                        rec, _ = engine.text_rec(chunk)
            except Exception:
                rec = []
            for i in range(len(chunk)):
                try:
                    out.append((str(rec[i][0] or ""), float(rec[i][1] or 0.0)))
                except Exception:
                    out.append(("", 0.0))
        return out


class OcrRunner:
    """串行执行 OCR，避免并发识别拖慢游戏。全程 CPU，不使用显卡。"""

    def __init__(self, settings):
        self.settings = settings
        self.rapid = OcrEngine()
        self.strong = StrongRec()
        self.cloud = CloudOcr(settings)
        self.engine_used = "RapidOCR"
        self.last_ms = 0.0
        self._lock = threading.Lock()

    def cloud_ready(self):
        """用户是否已完整配置在线模型（地址 + 模型 + Key，且已启用）。"""
        try:
            return bool(self.cloud.ready())
        except Exception:
            return False

    def warmup(self):
        with self._lock:
            self.rapid.warmup()

    def warmup_strong(self):
        # 主识别已经用强模型时不需要再加载一份
        if self.rapid.use_strong_rec():
            return
        self.strong.warmup()

    def recognize_line(self, image, tier="fast"):
        """单行识别，返回 (text, score)。前端实时识别始终用本地模型。

        tier="fast" 用 PP-OCRv6 small；tier="strong" 用 PP-OCRv5 server。
        """
        if tier == "fast" and self.rapid.use_strong_rec():
            return self.rapid.recognize_line(image)
        return self.strong.recognize(image, tier=tier)

    def recognize_lines_many(self, images, tier="strong"):
        """批量本地识别（后台像素级校验用），返回 [(text, score)]。"""
        return self.strong.recognize_many(images, tier=tier)

    def recognize(self, image, include_quantities=False, scale=None, progress=None, cloud=False):
        """cloud=True 表示后台整屏识别：本地只做文字定位，认字整屏交给在线模型。"""
        scale = float(scale if scale is not None else self.settings.get("ocr_scale", 1.0) or 1.0)
        with self._lock:
            return self.rapid.recognize(image, scale=scale, include_quantities=include_quantities,
                                        progress=progress, cloud=cloud)
