"""赋能卡片等级识别：读取卡片名称下方 5 个等级点的点亮数量（0~5 级）。

真实界面（2560×1600 截图校准）：
    名称正下方一排 5 个菱形点，点亮 = 亮蓝白实心菱形，未点亮 = 暗蓝空心菱形；
    点亮几个就是几级，5 个全亮 = 5 级；name 框中心即点排的中心。
    整排点的高度约为画面高度的 1.5%，纵向位于名称顶部下方约 2.2%~4.5% 处。

只读取屏幕截图像素，不接触游戏内存或游戏数据。
"""

import numpy as np

# 以 1600 像素画面高度为基准，按画面高度等比缩放
BASE_HEIGHT = 1600.0


def fill_arcane_ranks(image, rows):
    """给仓库识别出的赋能行补上 arcane_rank；看不见点排时保持 None。"""
    arcane_rows = [row for row in rows
                   if (row.get("item") or {}).get("cat") == "赋能"]
    if not arcane_rows:
        return
    try:
        arr = np.asarray(image.convert("RGB"), dtype=np.int16)
    except Exception:
        return
    height, width = arr.shape[:2]
    scale = height / BASE_HEIGHT
    for row in arcane_rows:
        rank = detect_rank(arr, row.get("box"), scale)
        if rank is not None:
            row["arcane_rank"] = rank


def _groups(cols, gap=1):
    out, cur = [], []
    for col in cols:
        if cur and col - cur[-1] > gap:
            out.append(cur)
            cur = []
        cur.append(col)
    if cur:
        out.append(cur)
    return out


def detect_rank(arr, box, scale=1.0):
    """返回 0~5 的等级；找不到完整 5 个点排时返回 None。"""
    if not box:
        return None
    height, width = arr.shape[:2]
    nx, ny, nw, _nh = box
    cx = nx + nw / 2.0
    half = 110 * scale
    x0 = int(max(0, cx - half))
    x1 = int(min(width, cx + half))
    y0 = int(max(0, ny + 26 * scale))
    y1 = int(min(height, ny + 78 * scale))
    if x1 - x0 < int(60 * scale) or y1 - y0 < int(20 * scale):
        return None
    reg = arr[y0:y1, x0:x1]
    r, g, b = reg[:, :, 0], reg[:, :, 1], reg[:, :, 2]
    # 点排是蓝青色，背景是深蓝，用蓝色差和亮度区分
    mask = (b > 85) & ((b - r) > 20) & (g > 45)
    rowsum = mask.sum(axis=1)
    segments = []
    start = None
    for i, value in enumerate(rowsum):
        if value >= 4 and start is None:
            start = i
        elif value < 4 and start is not None:
            segments.append((start, i))
            start = None
    if start is not None:
        segments.append((start, len(rowsum)))
    # 点排是一整条高度约 23px（按 1600 高）的连续段；名称文字残影贴着上边界且很矮
    min_height = max(8, int(round(16 * scale)))
    candidates = [(s, e) for s, e in segments if e - s >= min_height and s > 0]
    if not candidates:
        return None
    sy0, sy1 = max(candidates, key=lambda seg: int(rowsum[seg[0]:seg[1]].sum()))
    sub = mask[sy0:sy1]
    colsum = sub.sum(axis=0)
    cols = [i for i, value in enumerate(colsum) if value >= 2]
    min_width = max(6, int(round(10 * scale)))
    clusters = [c for c in _groups(cols, gap=1) if len(c) >= min_width]
    if len(clusters) != 5:
        return None

    radius = max(2, int(round(4 * scale)))
    filled = 0
    yc = int(round((sy0 + sy1) / 2.0)) + y0
    for cluster in clusters:
        xc = int(round((cluster[0] + cluster[-1]) / 2.0)) + x0
        patch = arr[yc - radius:yc + radius + 1, xc - radius:xc + radius + 1]
        if patch.size == 0:
            continue
        pr, pg, pb = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        bright = ((pb > 160) & (pg > 110) & (pr < 180)).mean()
        if bright >= 0.18:
            filled += 1
    return filled
