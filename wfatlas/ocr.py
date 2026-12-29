"""OCR 识别封装（RapidOCR / ONNXRuntime，纯本地 CPU 推理，不占用显存）。

针对游戏仓库界面做了三点优化：
1. 只保留“宽扁”文本框，跳过右上角数量标签，减少约 25% 识别量；
2. 使用默认小批次识别，实测比大批次更快；
3. 暗卡 / 失败卡片可用 PP-OCRv5 server 识别模型单独精修；后台整屏识别（deep=True）
   则整屏全部文字（含数量标签）直接使用 PP-OCRv5 server 模型。
"""

import os
import threading
import time

import numpy as np

from . import config

# 识别模型：有 PP-OCRv5 server 就直接用最好的；没有时才退回 PP-OCRv6 small
STRONG_FAST_PATH = os.path.join(config.ASSET_DIR, "models", "PP-OCRv6_rec_small.onnx")
STRONG_REC_PATH = os.path.join(config.ASSET_DIR, "models", "ch_PP-OCRv5_rec_server.onnx")


def primary_rec_path():
    """普通识别用的模型：PP-OCRv6 small（快，保证能用）；没有时才回退 v5 server。

    更准但很慢的 PP-OCRv5 server 用于：自动滚动识别里的失败卡片/暗卡精修（见 StrongRec），
    以及后台逐屏识别里的整屏识别（deep=True，全部文字都用 server 模型）。
    """
    if os.path.exists(STRONG_FAST_PATH):
        return STRONG_FAST_PATH
    if os.path.exists(STRONG_REC_PATH):
        return STRONG_REC_PATH
    return None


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
        self._deep_engine = None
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

    def _ensure_deep(self):
        """后台整屏识别用的整图引擎：检测 + PP-OCRv5 server 识别（慢但最准）。"""
        if self._deep_engine is None:
            from rapidocr_onnxruntime import RapidOCR
            kwargs = {"intra_op_num_threads": 8, "inter_op_num_threads": 1,
                      "rec_batch_num": 8}
            if os.path.exists(STRONG_REC_PATH):
                kwargs["rec_model_path"] = STRONG_REC_PATH
            self._deep_engine = RapidOCR(**kwargs)
        return self._deep_engine

    def use_strong_rec(self):
        """主识别是否已经在用专门的强识别模型（v5 server 或 v6 small）。"""
        return primary_rec_path() is not None

    def deep_primary(self):
        """主识别是否已被迫用 PP-OCRv5 server（只有缺 v6 small 时才这样）。"""
        return primary_rec_path() == STRONG_REC_PATH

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

    def recognize(self, image, scale=1.0, min_ratio=2.0, include_quantities=False, deep=False,
                  progress=None):
        """返回 [{'text','score','box':(x,y,w,h)}]，坐标相对传入图像。

        deep=True 时整屏文字（含数量标签）全部直接使用 PP-OCRv5 server 模型识别，
        不再先用快模型分流；progress 为可选回调 function(0~1)。
        """
        use_deep = bool(deep) and os.path.exists(STRONG_REC_PATH)
        engine = self._ensure_deep() if use_deep else self._ensure()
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
            if use_deep:
                # 后台识别：所有文字行（名称、等级文字、数量标签）全部直接用 PP-OCRv5 server 模型，
                # 不再先用快模型分流；分块识别以便反馈进度。
                all_crops = list(crops) + list(quantity_crops)
                all_rec = []
                chunk = 8
                done = 0
                for start in range(0, len(all_crops), chunk):
                    part = all_crops[start:start + chunk]
                    try:
                        part_rec, _ = engine.text_rec(part)
                    except Exception:
                        part_rec = []
                    for i in range(len(part)):
                        try:
                            all_rec.append(part_rec[i])
                        except Exception:
                            all_rec.append(["", 0.0])
                    done += len(part)
                    if progress is not None:
                        try:
                            progress(done / float(max(1, len(all_crops))))
                        except Exception:
                            pass
                rec = all_rec[:len(crops)]
                quantity_rec = all_rec[len(crops):]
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


class OcrRunner:
    """串行执行 OCR，避免并发识别拖慢游戏。全程 CPU，不使用显卡。"""

    def __init__(self, settings):
        self.settings = settings
        self.rapid = OcrEngine()
        self.strong = StrongRec()
        self.engine_used = "RapidOCR"
        self.last_ms = 0.0
        self._lock = threading.Lock()

    def warmup(self):
        with self._lock:
            self.rapid.warmup()

    def warmup_strong(self):
        # 主识别已经用强模型时不需要再加载一份
        if self.rapid.use_strong_rec():
            return
        self.strong.warmup()

    def uses_deep_primary(self):
        """主识别是否已经是 PP-OCRv5 server（此时单行识别无需再换模型）。"""
        try:
            return bool(self.rapid.deep_primary())
        except Exception:
            return False

    def recognize_line(self, image, tier="fast"):
        """单行识别，返回 (text, score)。

        tier="fast" 用主识别同一份 PP-OCRv6 small（约 0.1 秒）；
        tier="strong" 用 PP-OCRv5 server 深识别（约 2~3 秒，只在精修/兜底时调用）。
        """
        if tier == "fast" and self.rapid.use_strong_rec():
            return self.rapid.recognize_line(image)
        return self.strong.recognize(image, tier=tier)

    def recognize(self, image, include_quantities=False, scale=None, deep=False, progress=None):
        scale = float(scale if scale is not None else self.settings.get("ocr_scale", 1.0) or 1.0)
        with self._lock:
            return self.rapid.recognize(image, scale=scale, include_quantities=include_quantities,
                                        deep=deep, progress=progress)
