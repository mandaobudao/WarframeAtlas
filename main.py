"""启动入口。

安全边界：
1. 只通过屏幕像素截图获取信息，不读取游戏内存、不注入进程、不修改游戏文件；
2. 不向游戏发送任何输入事件（快捷键由系统注册，标注层点击穿透）；
3. 所有状态数据保存在本地 userdata 目录。
"""

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from wfatlas import capture, config, logutil

capture.set_dpi_aware()
logutil.install_excepthooks()
logutil.log("===== 程序启动 =====")

import tkinter as tk


def main():
    from wfatlas.ui_main import App

    root = tk.Tk()
    root.title(f"Warframe 图鉴收集助手 v{config.APP_VERSION} · 纯截图识别")
    root.geometry("1320x840")
    root.minsize(1100, 700)
    root.configure(bg="#0f131b")

    def _tk_callback_error(exc, val, tb):
        try:
            logutil.log("Tk 回调异常：" + "".join(traceback.format_exception(exc, val, tb)))
        except Exception:
            pass

    root.report_callback_exception = _tk_callback_error
    try:
        App(root)
    except Exception as exc:
        from tkinter import messagebox
        logutil.log_exception("界面初始化失败", exc)
        messagebox.showerror("启动失败", traceback.format_exc())
        raise
    logutil.log("界面初始化完成，进入主循环")
    root.mainloop()
    logutil.log("===== 程序退出 =====")


if __name__ == "__main__":
    main()
