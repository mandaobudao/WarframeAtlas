"""精通图标模板匹配：用于识别游戏画面上“已精通”图标（不是文字）。

完全基于用户自己截取的屏幕像素，不读取游戏资源文件。
"""

import glob
import os

import numpy as np

from . import config

TEMPLATE_PREFIX = "mastery_"
SCALES = (0.3, 0.35, 0.4, 0.45, 0.5, 0.6)


def _imread_gray(path):
    """兼容中文路径读取图片（cv2.imread 在非 ASCII 路径下会失败）。"""
    import cv2

    try:
        data = np.fromfile(path, dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    except Exception:
        return None


class IconTemplates:
    def __init__(self):
        config.ensure_dirs()
        self.templates = []
        self._seed_defaults()
        self.reload()

    def _seed_defaults(self):
        """首次运行把程序内置的精通图标模板复制到用户目录。"""
        if glob.glob(os.path.join(config.TEMPLATE_DIR, TEMPLATE_PREFIX + "*.png")):
            return
        src = os.path.join(config.ASSET_DIR, "templates")
        if not os.path.isdir(src):
            return
        import shutil
        for path in glob.glob(os.path.join(src, TEMPLATE_PREFIX + "*.png")):
            try:
                shutil.copy2(path, os.path.join(config.TEMPLATE_DIR, os.path.basename(path)))
            except OSError:
                pass

    def reload(self):
        self.templates = []
        for path in sorted(glob.glob(os.path.join(config.TEMPLATE_DIR, TEMPLATE_PREFIX + "*.png"))):
            img = _imread_gray(path)
            if img is not None and img.size > 0:
                self.templates.append((path, img))

    @property
    def ready(self):
        return bool(self.templates)

    def save(self, pil_image, bbox):
        """bbox 为 (x0, y0, x1, y1)，从截图中裁出图标保存为模板。"""
        x0, y0, x1, y1 = [int(v) for v in bbox]
        x0, x1 = sorted((max(0, x0), min(pil_image.width, x1)))
        y0, y1 = sorted((max(0, y0), min(pil_image.height, y1)))
        if x1 - x0 < 6 or y1 - y0 < 6:
            raise ValueError("选择区域太小，请重新框选图标")
        crop = pil_image.crop((x0, y0, x1, y1))
        existing = glob.glob(os.path.join(config.TEMPLATE_DIR, TEMPLATE_PREFIX + "*.png"))
        path = os.path.join(config.TEMPLATE_DIR, f"{TEMPLATE_PREFIX}{len(existing) + 1}.png")
        crop.save(path)
        self.reload()
        return path

    def clear(self):
        for path in glob.glob(os.path.join(config.TEMPLATE_DIR, TEMPLATE_PREFIX + "*.png")):
            try:
                os.remove(path)
            except OSError:
                pass
        self.reload()

    def match(self, pil_image, threshold=0.8):
        """返回 [{'box':(x,y,w,h), 'score':float}]，坐标为相对传入图像。"""
        if not self.templates:
            return []
        import cv2

        gray = np.array(pil_image.convert("L"))
        results = []
        for _path, tpl in self.templates:
            th, tw = tpl.shape[:2]
            if th >= gray.shape[0] or tw >= gray.shape[1]:
                continue
            for scale in SCALES:
                sw, sh = int(tw * scale), int(th * scale)
                if sw < 6 or sh < 6 or sw >= gray.shape[1] or sh >= gray.shape[0]:
                    continue
                scaled = cv2.resize(tpl, (sw, sh), interpolation=cv2.INTER_AREA)
                res = cv2.matchTemplate(gray, scaled, cv2.TM_CCOEFF_NORMED)
                ys, xs = np.where(res >= threshold)
                for y, x in zip(ys, xs):
                    results.append((float(res[y, x]), int(x), int(y), sw, sh))
        if not results:
            return []
        results.sort(key=lambda r: -r[0])
        kept = []
        for score, x, y, w, h in results:
            cx, cy = x + w / 2, y + h / 2
            if any(abs(cx - kx) < w * 0.6 and abs(cy - ky) < h * 0.6 for _s, kx, ky, _w, _h in kept):
                continue
            kept.append((score, cx, cy, w, h))
            if len(kept) >= 60:
                break
        return [{"box": (int(cx - w / 2), int(cy - h / 2), int(w), int(h)), "score": round(score, 3)}
                for score, cx, cy, w, h in kept]
