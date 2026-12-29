"""OCR 识别封装（RapidOCR / ONNXRuntime，纯本地 CPU 推理，不占用显存）。

针对游戏仓库界面做了三点优化：
1. 只保留“宽扁”文本框，跳过右上角数量标签，减少约 25% 识别量；
2. 使用默认小批次识别，实测比大批次更快；
3. 暗卡用 PP-OCRv5 server 识别模型单独强化（只对这些卡片生效，不影响整体速度）。
"""

import os
import threading
import time

import numpy as np

from . import config

# 暗卡专用识别模型：先用快的 PP-OCRv6 small，认不出来再用 PP-OCRv5 server 兜底
STRONG_FAST_PATH = os.path.join(config.ASSET_DIR, "models", "PP-OCRv6_rec_small.onnx")
STRONG_REC_PATH = os.path.join(config.ASSET_DIR, "models", "ch_PP-OCRv5_rec_server.onnx")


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
        self._lock = threading.Lock()
        self.last_elapse = 0.0

    def _ensure(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR
            # 识别模型统一用 PP-OCRv6 small：比自带的 mobile 模型又快又准（实测整屏 0.5s vs 1.2s）
            kwargs = {"intra_op_num_threads": 8, "inter_op_num_threads": 1}
            if os.path.exists(STRONG_FAST_PATH):
                kwargs["rec_model_path"] = STRONG_FAST_PATH
            self._engine = RapidOCR(**kwargs)
        return self._engine

    def use_strong_rec(self):
        """主识别是否已经在用 PP-OCRv6 模型。"""
        return os.path.exists(STRONG_FAST_PATH)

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

    def recognize(self, image, scale=1.0, min_ratio=2.0, include_quantities=False):
        """返回 [{'text','score','box':(x,y,w,h)}]，坐标相对传入图像。"""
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
            rec, _ = engine.text_rec(crops)
            if quantity_crops:
                quantity_rec, _ = engine.text_rec(quantity_crops)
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
        return os.path.exists(STRONG_FAST_PATH)

    def deep_available(self):
        """可选的超大模型（PP-OCRv5 server，约 1.5~2 秒一张），只有放了模型文件才有。"""
        return os.path.exists(STRONG_REC_PATH)

    def _ensure(self, tier="fast"):
        if tier in self._engines:
            return self._engines[tier]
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

    def recognize_line(self, image, tier="fast"):
        """暗卡名称条专用单行识别，返回 (text, score)。

        主识别已经用 PP-OCRv6 模型时直接复用它，省一份内存；只有装了可选超大模型
        且要求 tier="strong" 时才走另一份引擎。
        """
        if tier == "fast" and self.rapid.use_strong_rec():
            return self.rapid.recognize_line(image)
        return self.strong.recognize(image, tier=tier)

    def recognize(self, image, include_quantities=False, scale=None):
        scale = float(scale if scale is not None else self.settings.get("ocr_scale", 1.0) or 1.0)
        with self._lock:
            return self.rapid.recognize(image, scale=scale, include_quantities=include_quantities)
