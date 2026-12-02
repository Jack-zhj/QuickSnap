# -*- coding: utf-8 -*-
"""生成 PyInstaller 使用的 app.ico（图标绘制逻辑与主程序共用）。"""
import os
import sys

from PyQt5.QtWidgets import QApplication

from screenshot_tool import make_app_icon

app = QApplication(sys.argv)
icon = make_app_icon()
path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico")
pixmap = icon.pixmap(256, 256)
if not pixmap.save(path, "ICO"):
    raise SystemExit("图标生成失败: " + path)
print("图标已生成:", path, os.path.getsize(path), "bytes")
