"""本地运行日志：只记录程序自身行为（快捷键、滚动、异常），便于排查问题。

日志只写入 userdata 目录，不包含任何游戏数据，也不读取游戏进程。
"""

import datetime
import os
import sys
import threading
import traceback

from . import config

_lock = threading.Lock()
LOG_PATH = os.path.join(config.DATA_DIR, "app.log")


def log(message):
    try:
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {message}\n"
        with _lock:
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2 * 1024 * 1024:
                try:
                    os.replace(LOG_PATH, LOG_PATH + ".old")
                except OSError:
                    open(LOG_PATH, "w", encoding="utf-8").close()
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


def log_exception(tag, exc):
    log(f"{tag}: {exc.__class__.__name__}: {exc}")
    try:
        log("  " + " | ".join(
            line.strip() for line in traceback.format_exception(
                exc.__class__, exc, exc.__traceback__) if line.strip()))
    except Exception:
        pass


def install_excepthooks():
    """未捕获异常也写进日志，避免打包成窗口程序后异常被完全吞掉。"""
    def hook(exc_type, exc, tb):
        text = " | ".join(line.strip() for line in
                          traceback.format_exception(exc_type, exc, tb) if line.strip())
        log(f"未捕获异常: {text}")

    sys.excepthook = hook

    def thread_hook(args):
        text = " | ".join(line.strip() for line in traceback.format_exception(
            args.exc_type, args.exc_value, args.exc_traceback) if line.strip())
        log(f"线程异常({getattr(args.thread, 'name', '?')}): {text}")

    threading.excepthook = thread_hook
