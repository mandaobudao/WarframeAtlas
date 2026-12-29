"""卡片亮暗判定：用“名称条是不是白底”区分已获得 / 未获得。

配备界面的物品卡片是这样画的：
    已获得：名称所在的一整条是白色底、黑色文字
    未获得：没有白条，只有灰色文字直接压在卡片上
白条是不透明的，所以背景怎么动都不影响判断，比统计图标亮度稳定得多。
全程只读屏幕像素，不接触游戏内存或游戏数据。
"""

import numpy as np

WHITE_V = 175      # 白色底的最低亮度
WHITE_S = 70       # 白色的最高饱和度
LIGHT_MIN = 0.30   # 白色占比高于此值 → 已获得
DARK_MAX = 0.10    # 白色占比低于此值 → 未获得


def _group_rows(boxes):
    """按 y 坐标把名称框分行。"""
    rows = []
    for box in sorted(boxes, key=lambda b: b[1]):
        if rows and abs(box[1] - rows[-1][0][1]) <= max(6.0, box[3] * 0.7):
            rows[-1].append(box)
        else:
            rows.append([box])
    return rows


def column_width(boxes):
    """用同一行相邻名称框的中心间距推断卡片列宽。"""
    gaps = []
    for row in _group_rows(boxes):
        row = sorted(row, key=lambda b: b[0])
        for left, right in zip(row, row[1:]):
            gap = right[0] - left[0]
            if gap > 24:
                gaps.append(gap)
    if not gaps:
        return None
    gaps.sort()
    return gaps[len(gaps) // 2]


def band_rect(box, width, height):
    """名称条区域：名称框稍微外扩，覆盖整条白底。"""
    x, y, w, h = box
    pad_x = max(4.0, w * 0.04)
    pad_y = max(3.0, h * 0.8)
    return (int(max(0, x - pad_x)), int(max(0, y - pad_y)),
            int(min(width, x + w + pad_x)), int(min(height, y + h + pad_y)))


def score(image, box, column_width_hint=None):
    """返回名称条的白色像素占比（0-1）；无法判断返回 None。"""
    import cv2

    arr = np.asarray(image.convert("RGB"), dtype=np.uint8)
    height, width = arr.shape[:2]
    x0, y0, x1, y1 = band_rect(box, width, height)
    if x1 - x0 < 6 or y1 - y0 < 6:
        return None
    crop = arr[y0:y1, x0:x1]
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    white = (hsv[:, :, 2] > WHITE_V) & (hsv[:, :, 1] < WHITE_S)
    return round(float(white.mean()), 4)


def score_many(image, boxes):
    """一次转换整图，批量计算多条名称框的白色占比，避免重复转换拖慢识别。"""
    import cv2

    arr = np.asarray(image.convert("RGB"), dtype=np.uint8)
    height, width = arr.shape[:2]
    hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV)
    out = []
    for box in boxes:
        x0, y0, x1, y1 = band_rect(box, width, height)
        if x1 - x0 < 6 or y1 - y0 < 6:
            out.append(None)
            continue
        crop = hsv[y0:y1, x0:x1]
        white = (crop[:, :, 2] > WHITE_V) & (crop[:, :, 1] < WHITE_S)
        out.append(round(float(white.mean()), 4))
    return out


def classify(image, boxes, sensitivity=1.0):
    """返回与 boxes 等长的列表：True 暗（未获得）、False 亮（已获得）、None 不确定。"""
    result = []
    for box in boxes:
        value = score(image, box)
        if value is None:
            result.append(None)
        elif value >= LIGHT_MIN / max(0.2, sensitivity):
            result.append(False)
        elif value <= DARK_MAX:
            result.append(True)
        else:
            result.append(None)  # 处在中间地带就不下结论，避免误判
    return result
