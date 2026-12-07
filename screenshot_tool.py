# -*- coding: utf-8 -*-
"""
QuickSnap - 轻量截图工具
- 启动后驻留系统托盘，关闭/最小化不退出
- F1 / fn+F1 截图进编辑页；自定义热键截图直接进剪贴板
- 全局热键唤出矩形框选截图（自动选择可用组合，支持多显示器）
- 截图后可标注：文字、直线、箭头、矩形框、椭圆框，支持撤销/保存/复制
- OCR：工具栏 OCR 工具，在截图上框选区域，调用 Windows 系统 OCR 离线识别（零模型、轻量）
"""

import bisect
import ctypes
import gc
import math
import os
import sys
import time
from ctypes import wintypes
from datetime import datetime

from PyQt5.QtCore import (
    QObject, QPoint, QPointF, QRect, QRectF, QSettings, QSize, QStandardPaths,
    QThread, QTimer, Qt, pyqtSignal,
)
from PyQt5.QtGui import (
    QBrush, QColor, QCursor, QFont, QGuiApplication, QIcon, QImage,
    QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPixmapCache, QPolygonF,
    QRegion, QTextCharFormat, QTextCursor, QTextDocument,
)
from PyQt5.QtWidgets import (
    QAction, QApplication, QButtonGroup, QCheckBox, QColorDialog,
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSpinBox, QSystemTrayIcon, QTextEdit,
    QVBoxLayout, QWidget, QMainWindow,
)


APP_NAME = "QuickSnap"
HOTKEY_ID = 1
F1_HOTKEY_ID = 10
ALT_CLIP_BASE = 20
VK_F1 = 0x70
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_S = 0x53

# 按优先级尝试，避开被其它软件占用的热键
HOTKEY_CANDIDATES = [
    ("Ctrl+Alt+A", MOD_CONTROL | MOD_ALT, 0x41),
    ("Ctrl+Alt+X", MOD_CONTROL | MOD_ALT, 0x58),
    ("Ctrl+Shift+S", MOD_CONTROL | MOD_SHIFT, VK_S),
    ("Ctrl+Alt+Q", MOD_CONTROL | MOD_ALT, 0x51),
]
DEFAULT_CLIP_MODS = MOD_ALT
DEFAULT_CLIP_VK = 0x41  # A

DEFAULT_LONG_MODS = MOD_CONTROL | MOD_ALT
DEFAULT_LONG_VK = 0x4C  # L


# 长截图专用热键（按优先级尝试）
LONG_HOTKEY_ID = 30
LONG_HOTKEY_CANDIDATES = [
    ("Ctrl+Alt+L", MOD_CONTROL | MOD_ALT, 0x4C),
    ("Ctrl+Alt+K", MOD_CONTROL | MOD_ALT, 0x4B),
    ("Ctrl+Shift+L", MOD_CONTROL | MOD_SHIFT, 0x4C),
]
HANDLE_HIT = 12        # 手柄命中半径（像素），放大以便拖动
TEXT_MIN_W = 60        # 文本框最小宽高
TEXT_MIN_H = 32

# 各方向手柄对应的鼠标指针
RESIZE_CURSORS = {
    "left": Qt.SizeHorCursor, "right": Qt.SizeHorCursor,
    "top": Qt.SizeVerCursor, "bottom": Qt.SizeVerCursor,
    "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
    "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
}

# 各工具的上下文提示（随工具切换显示在状态栏）
TOOL_HINTS = {
    "text": "文字：单击新建 · 双击编辑 · 拖动手柄缩放 · 选中后可改颜色字号",
    "line": "直线：按住左键拖动绘制，颜色 / 线宽在上方设置",
    "arrow": "箭头：拖动绘制，箭头指向松开处",
    "rect": "矩形框：按住左键拖出矩形",
    "ellipse": "椭圆框：按住左键拖出椭圆",
    "mosaic": "马赛克：拖出矩形区域打码，线宽越大颗粒越粗",
    "stamp": "图章：拖框取样 → 点击粘贴(可连续) → 拖动/拉手柄移动缩放覆盖 · Esc 取消",
    "pen": "画笔：按住左键自由绘制，颜色 / 线宽在上方设置",
    "eraser": "橡皮擦：按住左键擦除标注露出原图，线宽越大橡皮越粗",
    "ocr": "OCR 识别：在图片上拖框选中文字区域，松开即离线识别（0 或 Ctrl+Shift+O 切换）",
}
SHORTCUTS = "1文字 2直线 3矩形 4椭圆 5箭头 6马赛克 7图章 8画笔 9橡皮 0OCR · Ctrl+Z撤销 Ctrl+S保存 Ctrl+C只复制 Ctrl+Shift+C复制并关闭"

# 编辑器工具栏：图标键 / 名称 / 数字快捷键（按钮上只显示图标，名称与说明放 tooltip）
TOOL_SPECS = [
    ("text", "文字", "1"),
    ("line", "直线", "2"),
    ("arrow", "箭头", "5"),
    ("rect", "矩形框", "3"),
    ("ellipse", "椭圆框", "4"),
    ("mosaic", "马赛克", "6"),
    ("stamp", "图章", "7"),
    ("pen", "画笔", "8"),
    ("eraser", "橡皮擦", "9"),
    ("ocr", "OCR 识别", "0"),
]


# ---------------------------------------------------------------- 矢量图标
# 工具栏按钮全部改为图标按钮：图标用 QPainter 现场绘制，不依赖任何外部
# png/svg 资源（打包体积不变），并带 2x 超采样，高分屏下依然锐利。
# 绘制坐标系固定为 22×22，实际输出尺寸由 size 参数决定。
ICON_UNIT = 22.0
_ICON_CACHE = {}


def _paint_icon(p, key, c, bg):
    """在 22×22 坐标系内绘制图标。c 为线条色，bg 为按钮底色（用于镂空）。"""
    pen = QPen(c, 1.9)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if key == "text":
        f = QFont("Arial")
        f.setPixelSize(15)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 22, 17), Qt.AlignCenter, "T")
        p.setPen(QPen(c, 1.7))
        p.drawLine(QPointF(5.2, 19.2), QPointF(16.8, 19.2))

    elif key == "line":
        p.drawLine(QPointF(4.6, 17.4), QPointF(17.4, 4.6))
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(4.6, 17.4), 1.5, 1.5)
        p.drawEllipse(QPointF(17.4, 4.6), 1.5, 1.5)

    elif key == "arrow":
        p.drawLine(QPointF(4.6, 17.4), QPointF(16.6, 5.4))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(18.2, 3.8), QPointF(17.6, 10.0),
                                 QPointF(12.0, 4.4)]))

    elif key == "rect":
        p.drawRoundedRect(QRectF(4.0, 5.6, 14.0, 10.8), 2.2, 2.2)

    elif key == "ellipse":
        p.drawEllipse(QRectF(3.4, 6.0, 15.2, 10.0))

    elif key == "mosaic":
        cell, gap = 4.0, 1.2
        for gy in range(3):
            for gx in range(3):
                col = QColor(c)
                col.setAlpha(235 if (gx + gy) % 2 == 0 else 95)
                p.fillRect(QRectF(4.0 + gx * (cell + gap),
                                  4.6 + gy * (cell + gap), cell, cell), col)

    elif key == "stamp":
        p.drawRoundedRect(QRectF(8.8, 3.2, 4.4, 4.2), 1.4, 1.4)
        p.drawLine(QPointF(11.0, 7.4), QPointF(11.0, 9.6))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(7.2, 9.8), QPointF(14.8, 9.8),
                                 QPointF(16.8, 15.0), QPointF(5.2, 15.0)]))
        p.setPen(QPen(c, 2.2))
        p.drawLine(QPointF(3.6, 18.6), QPointF(18.4, 18.6))

    elif key == "pen":
        thick = QPen(c, 4.4)
        thick.setCapStyle(Qt.RoundCap)
        p.setPen(thick)
        p.drawLine(QPointF(8.6, 13.4), QPointF(15.2, 6.8))
        p.setPen(QPen(c, 1.8))
        p.drawLine(QPointF(6.6, 15.4), QPointF(4.4, 17.6))
        p.setPen(QPen(c, 1.2))
        p.drawLine(QPointF(11.0, 5.4), QPointF(16.6, 11.0))

    elif key == "eraser":
        p.drawPolygon(QPolygonF([QPointF(6.4, 13.0), QPointF(11.8, 7.6),
                                 QPointF(18.0, 13.8), QPointF(12.6, 19.2)]))
        p.setPen(QPen(c, 1.5))
        p.drawLine(QPointF(9.1, 10.3), QPointF(15.3, 16.5))
        light = QColor(c)
        light.setAlpha(110)
        p.setPen(QPen(light, 1.4))
        p.drawLine(QPointF(2.6, 19.4), QPointF(9.4, 19.4))

    elif key == "ocr":
        L = 4.4
        for (x, y, dx, dy) in ((3.2, 3.6, 1, 1), (18.8, 3.6, -1, 1),
                               (3.2, 18.4, 1, -1), (18.8, 18.4, -1, -1)):
            p.drawLine(QPointF(x, y), QPointF(x + dx * L, y))
            p.drawLine(QPointF(x, y), QPointF(x, y + dy * L))
        p.setPen(QPen(c, 1.5))
        p.drawLine(QPointF(7.0, 9.0), QPointF(15.0, 9.0))
        p.drawLine(QPointF(7.0, 12.6), QPointF(12.6, 12.6))

    elif key == "undo":
        # 回旋箭头：顶部横线 + 右侧下弯，箭头指向左侧（经典“撤销”造型）
        path = QPainterPath()
        path.moveTo(6.4, 8.2)
        path.lineTo(12.4, 8.2)
        path.cubicTo(17.2, 8.2, 18.2, 12.8, 16.2, 15.6)
        path.cubicTo(14.8, 17.6, 12.6, 18.4, 10.6, 18.4)
        p.drawPath(path)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(4.4, 8.2), QPointF(8.6, 5.2),
                                 QPointF(8.6, 11.2)]))

    elif key == "copy":
        p.drawRoundedRect(QRectF(3.6, 3.6, 9.6, 11.0), 1.8, 1.8)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(8.8, 7.4, 9.6, 11.0), 1.8, 1.8)

    elif key == "copyClose":
        p.drawRoundedRect(QRectF(2.4, 2.4, 8.4, 9.8), 1.7, 1.7)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(6.8, 6.0, 8.4, 9.8), 1.7, 1.7)
        # 右下角“关闭”角标（底色描边把角标与前页分开）
        p.setPen(QPen(bg, 1.8))
        p.setBrush(QColor("#15803D"))
        p.drawEllipse(QPointF(17.0, 17.0), 4.3, 4.3)
        p.setPen(QPen(QColor("#FFFFFF"), 1.8))
        p.drawLine(QPointF(15.4, 15.4), QPointF(18.6, 18.6))
        p.drawLine(QPointF(18.6, 15.4), QPointF(15.4, 18.6))

    elif key == "save":
        p.drawLine(QPointF(11.0, 3.4), QPointF(11.0, 12.6))
        p.drawLine(QPointF(11.0, 13.4), QPointF(7.2, 9.6))
        p.drawLine(QPointF(11.0, 13.4), QPointF(14.8, 9.6))
        p.setPen(QPen(c, 1.9))
        p.drawPolyline(QPolygonF([QPointF(4.4, 14.8), QPointF(4.4, 18.2),
                                  QPointF(17.6, 18.2), QPointF(17.6, 14.8)]))

    elif key == "play":
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(7.6, 4.8), QPointF(17.4, 11.0),
                                 QPointF(7.6, 17.2)]))

    elif key == "stop":
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(6.2, 6.2, 9.6, 9.6), 2.2, 2.2)

    elif key == "close":
        p.setPen(QPen(c, 2.1))
        p.drawLine(QPointF(6.2, 6.2), QPointF(15.8, 15.8))
        p.drawLine(QPointF(15.8, 6.2), QPointF(6.2, 15.8))

    elif key == "longshot":
        # 长截图：上下箭头 + 中间两条横线，表示“连续向下拼接”
        p.drawLine(QPointF(11.0, 3.2), QPointF(11.0, 8.4))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(11.0, 3.0), QPointF(7.6, 6.6),
                                 QPointF(14.4, 6.6)]))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(c, 1.9))
        p.drawLine(QPointF(5.0, 11.0), QPointF(17.0, 11.0))
        p.drawLine(QPointF(5.0, 14.6), QPointF(17.0, 14.6))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(11.0, 19.4), QPointF(7.6, 15.8),
                                 QPointF(14.4, 15.8)]))


def _icon_pixmap(key, size=20, color="#166534", bg="#FFF8E7", dpr=2):
    # 位图按 size*dpr 设备像素创建，并声明 DPR：QPainter 随即以逻辑坐标作画，
    # 因此这里只需把 22 单位的绘制坐标系缩放到 size，不能再乘 dpr。
    pm = QPixmap(int(round(size * dpr)), int(round(size * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(size / ICON_UNIT, size / ICON_UNIT)
    _paint_icon(p, key, QColor(color), QColor(bg))
    p.end()
    return pm


def make_icon(key, size=20, color="#166534", bg="#FFF8E7"):
    """普通图标（浅底深色线条）。"""
    cache_key = (key, size, color, bg)
    if cache_key not in _ICON_CACHE:
        _ICON_CACHE[cache_key] = QIcon(_icon_pixmap(key, size, color, bg))
    return _ICON_CACHE[cache_key]


def make_toggle_icon(key, size=20, color="#166534", active="#0F5132", bg="#FFF8E7"):
    """可选中按钮的图标：选中态用更深更浓的颜色，配合边框突出当前工具。"""
    cache_key = (key, size, color, active, bg, "toggle")
    if cache_key not in _ICON_CACHE:
        icon = QIcon()
        icon.addPixmap(_icon_pixmap(key, size, color, bg), QIcon.Normal, QIcon.Off)
        icon.addPixmap(_icon_pixmap(key, size, active, bg), QIcon.Normal, QIcon.On)
        _ICON_CACHE[cache_key] = icon
    return _ICON_CACHE[cache_key]


def tool_tooltip(key, title, keycap):
    hint = TOOL_HINTS.get(key, "")
    hint = hint.split("：", 1)[-1] if "：" in hint else hint
    return "%s（快捷键 %s）\n%s" % (title, keycap, hint)



def hit_resize_handle(rect, pos, radius=HANDLE_HIT):
    """判断 pos 落在 rect 的哪个手柄上，命中返回手柄名，否则 None。"""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    near_l = abs(pos.x() - x) <= radius
    near_r = abs(pos.x() - (x + w)) <= radius
    near_t = abs(pos.y() - y) <= radius
    near_b = abs(pos.y() - (y + h)) <= radius
    # 角优先
    if near_t and near_l:
        return "tl"
    if near_t and near_r:
        return "tr"
    if near_b and near_l:
        return "bl"
    if near_b and near_r:
        return "br"
    if near_l:
        return "left"
    if near_r:
        return "right"
    if near_t:
        return "top"
    if near_b:
        return "bottom"
    return None


def resize_rect(rect, handle, dx, dy, min_w=TEXT_MIN_W, min_h=TEXT_MIN_H):
    """按手柄和位移缩放矩形，保持最小尺寸。"""
    r = QRect(rect)
    if handle in ("left", "tl", "bl"):
        r.setLeft(min(r.right() - min_w, r.left() + dx))
    if handle in ("right", "tr", "br"):
        r.setRight(max(r.left() + min_w, r.right() + dx))
    if handle in ("top", "tl", "tr"):
        r.setTop(min(r.bottom() - min_h, r.top() + dy))
    if handle in ("bottom", "bl", "br"):
        r.setBottom(max(r.top() + min_h, r.bottom() + dy))
    return r


def hotkey_text(mods, vk):
    parts = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & MOD_SHIFT:
        parts.append("Shift")
    parts.append(chr(vk) if 0x41 <= vk <= 0x5A else "VK%d" % vk)
    return "+".join(parts)


def settings_file():
    base = os.environ.get("APPDATA") or QStandardPaths.writableLocation(QStandardPaths.ConfigLocation)
    folder = os.path.join(base, APP_NAME)
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "settings.ini")


def load_clip_hotkey():
    s = QSettings(settings_file(), QSettings.IniFormat)
    return (s.value("clip/mods", DEFAULT_CLIP_MODS, type=int),
            s.value("clip/vk", DEFAULT_CLIP_VK, type=int))


def save_clip_hotkey(mods, vk):
    s = QSettings(settings_file(), QSettings.IniFormat)
    s.setValue("clip/mods", int(mods))
    s.setValue("clip/vk", int(vk))
    s.sync()


def load_long_hotkey():
    s = QSettings(settings_file(), QSettings.IniFormat)
    return (s.value("long/mods", DEFAULT_LONG_MODS, type=int),
            s.value("long/vk", DEFAULT_LONG_VK, type=int))


def save_long_hotkey(mods, vk):
    s = QSettings(settings_file(), QSettings.IniFormat)
    s.setValue("long/mods", int(mods))
    s.setValue("long/vk", int(vk))
    s.sync()


# ---------------------------------------------------------------- 图标
def make_app_icon():
    """纯代码绘制图标，打包后的 exe 不依赖外部图标文件。"""
    size = 256
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#4F8DF7"))
    grad.setColorAt(1.0, QColor("#1B4FD8"))
    p.setBrush(QBrush(grad))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(8, 8, size - 16, size - 16, 56, 56)

    pen = QPen(QColor("white"))
    pen.setWidth(13)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    m, seg, end = 58, 48, size - 58
    # 取景框四个角
    p.drawLine(m, m + seg, m, m)
    p.drawLine(m, m, m + seg, m)
    p.drawLine(end - seg, m, end, m)
    p.drawLine(end, m, end, m + seg)
    p.drawLine(m, end - seg, m, end)
    p.drawLine(m, end, m + seg, end)
    p.drawLine(end - seg, end, end, end)
    p.drawLine(end, end, end, end - seg)
    # 中央镜头
    p.drawEllipse(QPoint(size // 2, size // 2), 33, 33)
    p.end()

    icon = QIcon(QPixmap.fromImage(img))
    for s in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(img).scaled(s, s, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    return icon


# ---------------------------------------------------------------- 内存回收
class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_psapi.GetProcessMemoryInfo.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wintypes.DWORD]
_psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
_psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
_psapi.EmptyWorkingSet.restype = wintypes.BOOL

MEM_TARGET = 8 * 1024 * 1024    # 工作集高于此值就回收（含 OCR 引擎这类常驻页）
MEM_MIN_INTERVAL = 8.0          # 两次回收的最小间隔（秒）
_last_trim_at = [0.0]


def working_set_bytes():
    """当前进程工作集大小（任务管理器「内存」列看到的就是它）。"""
    pmc = _ProcessMemoryCounters()
    pmc.cb = ctypes.sizeof(pmc)
    if _psapi.GetProcessMemoryInfo(_kernel32.GetCurrentProcess(),
                                   ctypes.byref(pmc), pmc.cb):
        return int(pmc.WorkingSetSize)
    return 0


def trim_working_set(force=False):
    """把已用不上的物理页交还系统，压住常驻工作集。

    PyInstaller + Qt 的代码页和位图缓冲区会长期占着工作集，空闲时也不放手。
    EmptyWorkingSet 会把它们退回系统的备用链表（内容仍有效，下次用到时由系统
    重新换入），任务管理器里的内存占用因此明显回落，功能与响应速度不受影响。
    """
    now = time.monotonic()
    if not force and now - _last_trim_at[0] < MEM_MIN_INTERVAL:
        return False
    if not force and working_set_bytes() < MEM_TARGET:
        return False
    _last_trim_at[0] = now
    try:
        return bool(_psapi.EmptyWorkingSet(_kernel32.GetCurrentProcess()))
    except Exception:
        return False


def release_memory(force_trim=True):
    """清掉 Qt 位图缓存并回收 Python 垃圾，再压低工作集。"""
    try:
        QPixmapCache.clear()
    except Exception:
        pass
    gc.collect()
    if force_trim:
        trim_working_set(force=True)


# ---------------------------------------------------------------- 屏幕抓取
def grab_screens():
    """抓取所有显示器并拼成一张虚拟桌面图，返回 (QPixmap, 虚拟桌面 QRect)。"""
    screens = QGuiApplication.screens()
    if not screens:
        return QPixmap(), QRect()

    virtual = QRect()
    for s in screens:
        virtual = virtual.united(s.geometry())

    canvas = QPixmap(virtual.size())
    canvas.fill(Qt.black)
    painter = QPainter(canvas)
    for s in screens:
        pm = s.grabWindow(0)
        ratio = pm.devicePixelRatio()
        if ratio and abs(ratio - 1.0) > 0.001:
            pm = pm.scaled(int(pm.width() / ratio), int(pm.height() / ratio),
                           Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if pm.size() == virtual.size():
            g = s.geometry()
            pm = pm.copy(QRect(g.x() - virtual.x(), g.y() - virtual.y(), g.width(), g.height()))
        g = s.geometry()
        painter.drawPixmap(g.x() - virtual.x(), g.y() - virtual.y(), pm)
    painter.end()
    return canvas, virtual


# ---------------------------------------------------------------- 长截图（滚动拼接）
def grab_region(rect):
    """抓取虚拟桌面坐标下的一块区域。

    直接抓该矩形（不是先全屏拼接再裁剪），在 130ms 级的连续采集下开销小得多；
    跨屏或抓取异常时回退到全屏拼图裁剪，保证结果尺寸与 rect 一致。
    """
    if rect is None or rect.width() <= 0 or rect.height() <= 0:
        return QPixmap()
    center = rect.center()
    for s in QGuiApplication.screens():
        g = s.geometry()
        if not g.contains(center):
            continue
        pm = s.grabWindow(0, rect.x() - g.x(), rect.y() - g.y(),
                          rect.width(), rect.height())
        if pm.isNull():
            break
        ratio = pm.devicePixelRatio()
        if ratio and abs(ratio - 1.0) > 0.001:
            pm = pm.scaled(int(round(pm.width() / ratio)),
                           int(round(pm.height() / ratio)),
                           Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if pm.width() == rect.width() and pm.height() == rect.height():
            return pm
        break
    full, _ = grab_screens()
    if full.isNull():
        return QPixmap()
    return full.copy(rect)


def _rgb32_bytes(img):
    """QImage 转 RGB32 原始字节（4 字节/像素，无行对齐问题），返回 (bytes, w, h)。"""
    img = img.convertToFormat(QImage.Format_RGB32)
    w, h = img.width(), img.height()
    ptr = img.bits()
    if ptr is None or w == 0 or h == 0:
        return b"", 0, 0
    ptr.setsize(w * h * 4)
    return bytes(ptr), w, h


def _row_bands(img, bands=16):
    """把每行压成若干横向分带的平均灰度，作为该行的特征向量（原始分辨率）。

    返回 (sigs, inks)：
      sigs[y] —— 第 y 行各横向分带的平均灰度；
      inks[y] —— 该行的横向对比度，用来判断这一行"有没有内容"。
    用"行特征"而不是逐像素比：既能抵抗截图渲染的细微抖动，又保留文字行、
    色块、边框等垂直纹理差异。原始分辨率计算，重叠高度即精确像素数。
    """
    data, w, h = _rgb32_bytes(img)
    if not data or w < bands or h < 2:
        return None, None
    row = w * 4
    step = max(1, w // bands) * 4
    sigs, inks = [], []
    for y in range(h):
        base = y * row
        vals = []
        for k in range(bands):
            start = base + 1 + k * step          # +1：取 G 通道
            end = min(base + row, start + step)
            seg = data[start:end:4]
            vals.append(sum(seg) // len(seg) if seg else 0)
        sigs.append(vals)
        inks.append(max(vals) - min(vals))
    return sigs, inks


# 行内对比度低于此值视为空白行：空白行两侧都"一样"，不提供有效证据
INK_MIN = 6


def _match_overlap(prev, cur, max_ov, hint=0):
    """在上一帧底部与当前帧顶部之间找最佳重叠高度（单位：像素）。

    返回 r：prev 底部 r 行与 cur 顶部 r 行内容相同，拼接时应跳过这 r 行。
    只统计"有内容且确实变动过"的行（文字、色块、边框），空白行和固定不动的
    区域（窗口标题栏、工具栏、水印）不参与打分——否则会让任意偏移都显得
    "匹配"，把真实内容当成重复裁掉。匹配几乎等价时（重复排版会造成这种
    歧义）优先选最接近上次滚动量（hint）的候选，贴合人手滚动的连续性。
    找不到可信重叠（快速跳转 / 整屏留白）时返回 0，由调用方兜底。
    """
    if prev.size() != cur.size() or prev.height() < 8 or prev.width() < 24:
        return 0
    h = prev.height()
    max_ov = int(min(max_ov, h - 1))
    r_min = int(min(24, max_ov))     # 重叠不足 24 行时结果不可信
    if max_ov < r_min + 1:
        return 0

    sp, ip = _row_bands(prev.toImage())
    sc, ic = _row_bands(cur.toImage())
    if not sp or not sc or len(sp) != len(sc):
        return 0
    bands = len(sp[0])

    # 只拿"有内容且确实变动过"的行当采样点：
    #  · 有内容：空白行两侧都长得一样，不能作为证据；
    #  · 变动过：选区里固定不动的部分（窗口标题栏、工具栏、水印、静止光标）
    #    在原位始终相同，一旦参与比对就会把匹配带偏，必须排除。
    # 另外等距采样会和文字行间距共振、偶尔整批落进空白，所以按内容行挑选。
    info = []
    for y in range(h):
        if ic[y] < INK_MIN:
            continue
        a, b = sp[y], sc[y]
        d = 0
        for k in range(bands):
            d += abs(a[k] - b[k])
        if d / float(bands) > 1.2:
            info.append(y)
    if len(info) < 5:
        # 几乎整屏都没变动（极小的滚动量）：退回"有内容"的判断
        info = [y for y in range(h) if ic[y] >= INK_MIN]
    if len(info) < 3:
        return 0

    scored = []
    for r in range(r_min, max_ov + 1):
        cut = bisect.bisect_left(info, r)
        if cut < 3:
            continue                          # 重叠区里的有效行太少，不可信
        samples = min(12, cut)
        total, used = 0.0, 0
        for s in range(samples):
            y = info[min(int((s + 0.5) * cut / samples), cut - 1)]
            pa = h - r + y
            if ip[pa] < INK_MIN:
                continue                      # 对侧同位置是空白：不构成证据
            a, b = sp[pa], sc[y]
            d = 0
            for k in range(bands):
                d += abs(a[k] - b[k])
            total += d / float(bands)
            used += 1
        if used < 3:
            continue
        scored.append((total / used, r))
    if not scored:
        return 0

    scored.sort()
    best_mad = scored[0][0]
    if best_mad > 8.0:
        return 0
    if best_mad > 1.5:
        # 弱匹配：必须和"远离该峰的其他候选"拉开明显差距才可信，
        # 否则多半是重复排版的误命中（宁可当作无重叠，也不乱裁内容）
        runner = None
        for mad, r in scored[1:]:
            if abs(r - scored[0][1]) > 30:
                runner = mad
                break
        if runner is None or runner < best_mad * 2.0 + 2.0:
            return 0

    # 重复排版（表格、代码）常出现多个几乎等价的候选：这时用上次的滚动量
    # 做连续性判定，避免每隔几屏错位拼接一次。
    best_r = scored[0][1]
    limit = best_mad + 0.2
    close = [(mad, r) for mad, r in scored if mad <= limit]
    if hint and len(close) > 1:
        close.sort(key=lambda mr: (abs((h - mr[1]) - hint), mr[0]))
        best_r = close[0][1]
    return best_r


def _blank_ratio(pixmap):
    """估算图片中"空白行"的占比，用来判断这一帧是不是整屏留白。"""
    if pixmap is None or pixmap.isNull():
        return 1.0
    sigs, inks = _row_bands(pixmap.toImage())
    if not inks:
        return 1.0
    blank = sum(1 for v in inks if v < INK_MIN)
    return blank / float(len(inks))


def _frames_identical(a, b):
    """判断两帧是否几乎完全相同（画面静止：用户停顿或已到底）。"""
    if a is None or b is None or a.size() != b.size():
        return False
    sw = max(8, min(240, a.width()))
    sh = max(2, int(a.height() * sw / a.width()))
    ia = a.toImage().scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    ib = b.toImage().scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    ba, w, h = _rgb32_bytes(ia)
    bb, w2, h2 = _rgb32_bytes(ib)
    if not ba or not bb or w != w2 or h != h2:
        return False
    row = w * 4
    total = 0.0
    for y in range(h):
        sa = ba[y * row:(y + 1) * row]
        sb = bb[y * row:(y + 1) * row]
        d = 0
        for i in range(1, row, 4):  # 取 G 通道
            d += abs(sa[i] - sb[i])
        total += d / w
    return (total / h) < 3.0


class LongCapture(QObject):
    """手动滚动长截图：用户自己滚动目标窗口，程序定时抓帧并自动拼接。

    与"由程序自动发滚轮"的模式不同，采集期间不控制目标窗口，只按固定间隔抓取
    取景区域，检测相邻两帧的重叠部分后把新增内容追加到长图。因此滚动快慢、
    停顿、回看、连续翻很多页都由用户掌握，更适合截文档、聊天记录、长网页。
    """

    finished = pyqtSignal(QPixmap)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)
    occluder_moved = pyqtSignal()   # 控制条与取景区重叠、被隐藏（让托盘提示用户）

    INTERVAL = 130           # 抓帧间隔（毫秒）
    START_DELAY = 320        # 首帧前等待，确保取景浮层完全消失
    MAX_PIXELS = 36_000_000  # 长图总像素上限（约 144MB RGB32），避免内存被一张图撑爆

    def __init__(self, rect):
        super().__init__()
        self.rect = QRect(rect)  # 屏幕坐标的取景区域
        self.parts = []          # 已拼片段，按顺序；结束时才合成，避免反复整体拷贝
        self.total_h = 0
        self.frames = 0
        self.prev = None
        self.last_new = 0        # 上一次确认的滚动量，留白帧兜底用
        self.last_scroll = 0     # 最近一次确认的滚动量，用于消除重复排版的歧义
        self.stopped = False
        self.truncated = False   # 是否因达到像素上限而提前结束
        self.occluder = None     # 可能落在取景区域内的控件（悬浮控制条），抓帧前隐藏
        self.occluder_hidden = False  # 已隐藏且保持隐藏，避免每帧来回闪
        self.timer = QTimer(self)
        self.timer.setInterval(self.INTERVAL)
        self.timer.timeout.connect(self._step)

    def set_occluder(self, widget):
        self.occluder = widget

    def start(self):
        QTimer.singleShot(self.START_DELAY, self._first)

    def stop(self):
        """用户点「停止」：结束采集，把已拼接内容合成一张长图返回。"""
        if self.stopped:
            return
        self.stopped = True
        self.timer.stop()
        pix = self.compose()
        if pix.isNull():
            self.cancelled.emit()
        else:
            self.finished.emit(pix)

    def cancel(self):
        """用户点「取消」：丢弃已采集内容。"""
        if self.stopped:
            return
        self.stopped = True
        self.timer.stop()
        self.parts = []
        self.cancelled.emit()

    def compose(self):
        """把已采集的片段按顺序合成为一张长图。"""
        if not self.parts:
            # 一帧都没采到（例如刚开启就点停止）：直接抓当前画面兜底
            return self._grab()
        # 先摘出片段列表：合成完即释放，避免长图交付后这些整帧仍挂在内存里
        parts = self.parts
        self.parts = []
        w = parts[0].width()
        h = sum(p.height() for p in parts)
        if h <= 0 or w <= 0:
            return QPixmap()
        out = QPixmap(w, h)
        out.fill(Qt.white)
        p = QPainter(out)
        y = 0
        for part in parts:
            p.drawPixmap(0, y, part)
            y += part.height()
        p.end()
        parts.clear()
        return out

    def _grab(self):
        occ = self.occluder
        # 控制条若与取景区域相交会把自己拍进长图。只隐藏一次并保持隐藏：
        # 旧写法每帧 hide → 抓屏 → show，等于以 7.7Hz 让控制条反复消失又出现，
        # 这就是"停止按钮那一栏不停闪烁"的另一个来源。
        if (occ is not None and not self.occluder_hidden and occ.isVisible()
                and occ.geometry().intersects(self.rect)):
            occ.hide()
            self.occluder_hidden = True
            QApplication.processEvents()
            self.occluder_moved.emit()
        pm = grab_region(self.rect)
        # 高 DPI 下抓取结果可能相差 1 像素：统一尺寸，否则重叠匹配会失效
        if not pm.isNull() and pm.size() != self.rect.size():
            pm = pm.scaled(self.rect.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        return pm

    def _first(self):
        if self.stopped:
            return
        cur = self._grab()
        if cur.isNull():
            self.failed.emit("抓取屏幕失败，请确认取景区域可见")
            return
        self.parts.append(cur)
        self.total_h = cur.height()
        self.prev = cur
        self.frames = 1
        self.progress.emit(self.total_h)
        self.timer.start()

    def _step(self):
        """定时抓一帧，与上一帧比对后把新增内容追加到长图。"""
        if self.stopped:
            return
        cur = self._grab()
        if cur.isNull() or cur.height() < 2:
            return  # 偶发抓取失败：跳过这一帧，不中断采集
        if self.prev is not None and _frames_identical(self.prev, cur):
            return  # 画面没变（用户在停顿或没在滚动），继续等待
        if self.prev is None:
            self.parts.append(cur)
            self.total_h = cur.height()
            self.prev = cur
            self.progress.emit(self.total_h)
            return

        max_ov = int(cur.height() * 0.95)
        down = _match_overlap(self.prev, cur, max_ov, self.last_scroll)
        if down > 0:
            new_h = cur.height() - down
            if new_h > 3:      # 小于 3 像素视为渲染噪声（光标闪烁等），不追加
                self.last_new = new_h
                self.last_scroll = new_h
                self._append(cur.copy(QRect(0, down, cur.width(), new_h)))
        elif _match_overlap(cur, self.prev, max_ov) > 0:
            pass  # 用户向上翻阅（回看）：本次忽略，不追加
        elif _blank_ratio(cur) > 0.9:
            # 整屏基本是留白、无法判断滚动量：沿用上次的滚动距离，避免空白反复堆叠
            guess = self.last_new if 4 <= self.last_new < cur.height() - 24 else cur.height() // 3
            self._append(cur.copy(QRect(0, cur.height() - guess, cur.width(), guess)))
        else:
            # 滚动跨度过大（快速拖动滚动条）或页面整体切换：整帧追加，宁可重复也不丢内容
            self._append(cur)
        self.prev = cur
        self.frames += 1

    def _max_height(self):
        w = max(1, self.rect.width())
        return max(2000, min(60000, self.MAX_PIXELS // w))

    def _append(self, part):
        if part.isNull() or part.height() <= 0:
            return
        if self.total_h + part.height() > self._max_height():
            # 达到长图上限：停止采集并把已有内容交付，避免内存被撑爆
            self.truncated = True
            self.stop()
            return
        self.parts.append(part)
        self.total_h += part.height()
        self.progress.emit(self.total_h)


class _HintButton(QPushButton):
    """悬浮条上的图标按钮：用内置提示行代替 QToolTip。

    置顶无边框窗口里 QToolTip 弹出会反复抢走 hover，导致按钮底色不停闪烁，
    这里改成悬停时把说明写到旁边的 hint 标签上。
    """

    def __init__(self, hint, on_hint, parent=None):
        super().__init__(parent)
        self._hint_text = hint
        self._on_hint = on_hint

    def enterEvent(self, event):
        self._on_hint(self._hint_text)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._on_hint("")
        super().leaveEvent(event)


class LongCaptureBar(QWidget):
    """长截图悬浮控制条（手动滚动模式）：实时进度 + 停止并编辑 / 直接保存 / 取消。

    位置自动停靠在取景区域外侧，避免被拍进长图；实在避不开时由 LongCapture
    在抓帧瞬间临时隐藏。
    """

    stop_edit_requested = pyqtSignal()
    stop_save_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    BAR_H = 60
    BAR_W = 500
    RADIUS = 12
    TEXT_W = 300            # 文案区固定宽度：悬停提示换文案时不能挤动右侧按钮
    PROGRESS_MIN_DT = 0.2    # 进度文字最小刷新间隔（秒）

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        # 关键：不能用 WA_TranslucentBackground。半透明窗口每次子控件刷新都要把
        # 整窗重新合成一遍，连续刷进度时会被抓屏抓到"透明中间帧"——表现就是
        # 按钮底色与图标一起发虚闪烁。改成不透明窗口 + 圆角遮罩，由 GDI 直接
        # 绘制到窗口 DC，不存在合成中间态，进度怎么刷都不会闪。
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._default_hint = "缓慢滚动 · ■ 停止并编辑 / ↓ 直接保存"
        self._last_progress_at = 0.0

        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 9, 14, 9)
        lay.setSpacing(10)

        col = QVBoxLayout()
        col.setSpacing(1)
        self.status = QLabel("已拼接 0 像素")
        self.status.setFixedWidth(self.TEXT_W)
        self.status.setStyleSheet(
            "color:#EAF7EE; font-size:13px; font-weight:700; background:transparent;")
        self.hint = QLabel(self._default_hint)
        self.hint.setFixedWidth(self.TEXT_W)
        self.hint.setStyleSheet(
            "color:rgba(234,247,238,0.72); font-size:11px; background:transparent;")
        col.addWidget(self.status)
        col.addWidget(self.hint)
        lay.addLayout(col)
        lay.addSpacing(14)

        self.btn_stop = self._mk_button(
            "stop", "停止并编辑（长图进入标注窗口）", "#16A34A", "#15803D")
        self.btn_stop.clicked.connect(self.stop_edit_requested.emit)
        lay.addWidget(self.btn_stop)

        self.btn_save = self._mk_button(
            "save", "停止并直接保存到截图文件夹", "#475569", "#334155")
        self.btn_save.clicked.connect(self.stop_save_requested.emit)
        lay.addWidget(self.btn_save)

        self.btn_cancel = self._mk_button(
            "close", "取消本次长截图（不保存）", "transparent",
            "rgba(255,255,255,0.10)", border=True)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)
        lay.addWidget(self.btn_cancel)

        # 尺寸固定：进度数字变长、悬停提示换文案都不会引起布局重排
        self.setFixedSize(self.BAR_W, self.BAR_H)
        self._apply_round_mask()
        self.status.setText("正在准备采集…")

    def set_progress(self, height):
        text = "已拼接 %d 像素" % int(height)
        if text == self.status.text():
            return
        now = time.monotonic()
        if now - self._last_progress_at < self.PROGRESS_MIN_DT:
            return
        self._last_progress_at = now
        self.status.setText(text)

    def _show_hint(self, text):
        """按钮悬停时把说明写进提示行，代替会引发闪烁的 QToolTip。"""
        self.hint.setText(text or self._default_hint)

    def _mk_button(self, icon_key, tip, bg, hover, border=False, width=38):
        b = _HintButton(tip, self._show_hint)
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedSize(width, 32)
        b.setIcon(make_icon(icon_key, 18, "#FFFFFF", bg if bg != "transparent" else "#161E1A"))
        b.setIconSize(QSize(18, 18))
        outline = "border:1px solid rgba(255,255,255,0.35);" if border else "border:none;"
        b.setStyleSheet(
            "QPushButton{background:%s;%sborder-radius:6px;padding:0;}"
            "QPushButton:hover{background:%s;}" % (bg, outline, hover)
        )
        return b

    def _apply_round_mask(self):
        """用圆角区域遮罩代替半透明背景，圆角外观保留、窗口本身不透明。"""
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self.width(), self.height()),
                            self.RADIUS, self.RADIUS)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 一律画成全不透明：任何一次重绘都是完整的最终画面
        p.fillRect(self.rect(), QColor(22, 30, 26))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(110, 231, 165, 130), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0),
                          self.RADIUS, self.RADIUS)
        p.end()

    def move_beside(self, rect):
        """停靠在取景区域外侧（右→左→下→上），返回是否与取景区域相交。"""
        virt = QRect()
        for s in QGuiApplication.screens():
            virt = virt.united(s.geometry())
        w, h, gap = self.width(), self.BAR_H, 12
        spots = [
            (rect.right() + gap + 1, rect.top()),
            (rect.left() - gap - w, rect.top()),
            (rect.left(), rect.bottom() + gap + 1),
            (rect.left(), rect.top() - gap - h),
            (rect.right() - w, rect.bottom() + gap + 1),
            (rect.right() - w, rect.top() - gap - h),
        ]
        for x, y in spots:
            if virt.contains(QRect(x, y, w, h)):
                self.move(x, y)
                return False
        self.move(virt.left() + gap, virt.top() + gap)
        return self.geometry().intersects(rect)


class LongSelectOverlay(QWidget):
    """长截图取景窗口（全屏模式）。

    冻结当前桌面并整体压暗，拖动时四边实时高亮（光晕 + 粗边 + 四角直角），
    松手后右下弹出操作面板，点面板上的 ▶ 才真正开始采集；这样用户可以先
    确认取景范围，避免像旧版一样一松手就直接开滚。
    """

    confirmed = pyqtSignal(QRect)  # 取景区域（屏幕坐标）
    closed = pyqtSignal()

    MIN_W = 60
    MIN_H = 60

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        # 整个窗口都由 paintEvent 画满，声明不透明可省掉背景擦除，避免重绘闪白
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

        self.fullpix, self.desktop_rect = grab_screens()
        self.setGeometry(self.desktop_rect)
        self.start = QPoint()
        self.end = QPoint()
        self.dragging = False
        self.done = False
        self.sel = QRect()
        self._cursor = QPoint()   # 当前鼠标位置，用于十字准线
        self._last_repaint = 0.0
        self._build_panel()

    # ---------- 操作面板 ----------
    def _build_panel(self):
        self.panel = QFrame(self)
        self.panel.setObjectName("longPanel")
        self.panel.setStyleSheet(
            "QFrame#longPanel{background:rgba(22,30,26,244);"
            "border:1px solid rgba(110,231,165,0.45);border-radius:12px;}")
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(6)

        self.info = QLabel("取景区域")
        self.info.setStyleSheet(
            "color:#EAF7EE;font-size:13px;font-weight:700;background:transparent;")
        lay.addWidget(self.info)

        tip = QLabel("宽度 = 长图宽度，高度 = 每屏可见高度")
        tip.setStyleSheet("color:rgba(234,247,238,0.66);font-size:11px;background:transparent;")
        lay.addWidget(tip)

        tip2 = QLabel("▶ 开始采集 · 滚轮 / 滚动条向下滚动 · Esc 取消")
        tip2.setStyleSheet("color:rgba(134,239,172,0.86);font-size:11px;background:transparent;")
        lay.addWidget(tip2)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.btn_cancel = QPushButton()
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setFixedSize(36, 32)
        self.btn_cancel.setIcon(make_icon("close", 18, "#EAF7EE", "#161E1A"))
        self.btn_cancel.setIconSize(QSize(18, 18))
        # 注意：这个窗口是置顶无边框的全屏窗口，按钮上不能挂 tooltip。
        # QToolTip 会弹在光标处触发按钮 Leave/Enter 反复切换，导致按钮底色不停闪烁。
        # 用法说明写进面板正文，不再依赖悬停提示。
        self.btn_cancel.setStyleSheet(
            "QPushButton{background:transparent;"
            "border:1px solid rgba(255,255,255,0.35);border-radius:6px;padding:0;}"
            "QPushButton:hover{background:rgba(255,255,255,0.10);}")
        self.btn_cancel.clicked.connect(self.cancel)
        row.addWidget(self.btn_cancel)

        self.btn_start = QPushButton()
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.setFixedSize(46, 32)
        self.btn_start.setIcon(make_icon("play", 18, "#FFFFFF", "#16A34A"))
        self.btn_start.setIconSize(QSize(18, 18))
        self.btn_start.setStyleSheet(
            "QPushButton{background:#16A34A;border:none;border-radius:6px;padding:0;}"
            "QPushButton:hover{background:#15803D;}"
            "QPushButton:disabled{background:#3F5B4A;}")
        self.btn_start.clicked.connect(self._confirm)
        row.addWidget(self.btn_start)
        lay.addLayout(row)

        self.panel.hide()

    def _place_panel(self):
        self.panel.adjustSize()
        if self.panel.width() < 330:
            self.panel.setFixedWidth(330)
        w, h = self.panel.width(), self.panel.height()
        sel = self.sel
        gap = 10
        spots = [
            (sel.right() + gap + 1, sel.bottom() - h),
            (sel.left() - gap - w, sel.bottom() - h),
            (sel.left(), sel.bottom() + gap + 1),
            (sel.left(), sel.top() - gap - h),
            (sel.right() - w, sel.bottom() + gap + 1),
            (sel.right() - w, sel.top() - gap - h),
        ]
        screen = QRect(0, 0, self.width(), self.height())
        # 松手时光标就停在选区角上，面板若紧贴光标会压住按钮，
        # 悬停态在边界上反复抖动（按钮底色闪），因此留出一圈安全距离。
        cur = self.mapFromGlobal(QCursor.pos())
        clearance = 30
        fallback = None
        for x, y in spots:
            g = QRect(x, y, w, h)
            if not screen.contains(g):
                continue
            if fallback is None:
                fallback = g
            if not g.adjusted(-clearance, -clearance, clearance, clearance).contains(cur):
                self.panel.move(x, y)
                return
        if fallback is not None:
            self.panel.move(fallback.topLeft())
            return
        self.panel.move(max(8, sel.right() - w - 8), max(8, sel.top() + 8))

    # ---------- 绘制 ----------
    def _live_rect(self):
        """拖动中返回实时矩形；松手后返回已确认的取景矩形。"""
        if self.dragging:
            r = QRect(self.start, self.end).normalized()
            return r.intersected(QRect(0, 0, self.width(), self.height()))
        return QRect(self.sel)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self.fullpix.isNull():
            p.fillRect(self.rect(), Qt.black)
        else:
            p.drawPixmap(0, 0, self.fullpix)

        cur = self._live_rect()
        if cur.width() < 2 or cur.height() < 2:
            p.fillRect(self.rect(), QColor(0, 0, 0, 120))
            p.setPen(QColor(255, 255, 255))
            font = QFont("Microsoft YaHei", 15)
            font.setBold(True)
            p.setFont(font)
            p.drawText(self.rect().adjusted(0, -40, 0, -40), Qt.AlignCenter,
                       "拖动鼠标选择长截图取景区域\n宽度 = 长图宽度    高度 = 每屏可见高度")
            p.setFont(QFont("Microsoft YaHei", 11))
            p.setPen(QColor(200, 245, 215))
            p.drawText(self.rect().adjusted(0, 40, 0, 40), Qt.AlignCenter,
                       "Esc 取消    可反复拖动重新框选")
            # 十字准线：按下前就能看清鼠标所在位置
            self._paint_crosshair(p)
        else:
            # 选区之外压暗，选区之内保持原亮度，形成清晰对比
            p.setClipRegion(QRegion(self.rect()).subtracted(QRegion(cur)))
            p.fillRect(self.rect(), QColor(0, 0, 0, 150))
            p.setClipping(False)
            self._paint_frame(p, cur)
            self._paint_badge(p, cur)
        p.end()

    def _paint_frame(self, p, r):
        """上下左右四条边框高亮：外发光 + 亮绿实线 + 内侧提亮 + 四角加粗。

        拖动过程中同样实时绘制，所以用户随时能看到自己当前框住的区域。
        """
        frame = QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5)

        # 1) 外侧光晕：由外向内加亮，只落在选区之外，浅色/深色背景都能凸显
        p.setBrush(Qt.NoBrush)
        for band, alpha in ((14, 18), (9, 34), (5, 62)):
            p.setPen(QPen(QColor(34, 197, 94, alpha), band))
            p.drawRect(frame.adjusted(-band / 2.0, -band / 2.0,
                                      band / 2.0, band / 2.0))

        # 2) 四条边分别画实线（不用 drawRect，便于逐边加粗与后续扩展）
        l, t, rr, b = frame.left(), frame.top(), frame.right(), frame.bottom()
        p.setPen(QPen(QColor("#22C55E"), 3))
        p.drawLine(QPointF(l, t), QPointF(rr, t))    # 上
        p.drawLine(QPointF(l, b), QPointF(rr, b))    # 下
        p.drawLine(QPointF(l, t), QPointF(l, b))     # 左
        p.drawLine(QPointF(rr, t), QPointF(rr, b))   # 右

        # 3) 内侧 1px 浅绿描边：浅色背景（白底网页）上也能分辨边界
        p.setPen(QPen(QColor(190, 255, 214, 120), 1))
        p.drawRect(frame.adjusted(2.5, 2.5, -2.5, -2.5))

        # 4) 四角加粗直角，落点一眼可辨
        p.setPen(QPen(QColor("#86EFAC"), 4))
        L = 24
        for (cx, cy, dx, dy) in ((l, t, 1, 1), (rr, t, -1, 1),
                                 (l, b, 1, -1), (rr, b, -1, -1)):
            p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))

    def _paint_badge(self, p, r):
        """尺寸标签：显示当前取景宽高，拖动时实时刷新。"""
        label = "%d × %d" % (r.width(), r.height())
        p.setFont(QFont("Microsoft YaHei", 10))
        tw = p.fontMetrics().width(label) + 16
        ty = r.top() - 26
        if ty < 2:
            ty = r.top() + 6
        tx = r.left()
        if tx < 2:
            tx = 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(22, 30, 26, 235))
        p.drawRoundedRect(QRectF(tx, ty, tw, 21), 4, 4)
        p.setPen(QColor("#BBF7D0"))
        p.drawText(QRectF(tx, ty, tw, 21), Qt.AlignCenter, label)

    def _paint_crosshair(self, p):
        """未开始框选时的十字准线 + 坐标，帮助用户对准起始位置。"""
        pos = self._cursor
        if pos.isNull():
            return
        p.setPen(QPen(QColor(134, 239, 172, 130), 1, Qt.DashLine))
        p.drawLine(QPointF(0, pos.y()), QPointF(self.width(), pos.y()))
        p.drawLine(QPointF(pos.x(), 0), QPointF(pos.x(), self.height()))
        # 坐标固定显示在左下角：跟随鼠标会和居中的提示文字打架
        label = "鼠标位置  %d, %d" % (pos.x(), pos.y())
        p.setFont(QFont("Microsoft YaHei", 9))
        tw = p.fontMetrics().width(label) + 16
        bx, by = 14, self.height() - 34
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(22, 30, 26, 210))
        p.drawRoundedRect(QRectF(bx, by, tw, 19), 4, 4)
        p.setPen(QColor("#BBF7D0"))
        p.drawText(QRectF(bx, by, tw, 19), Qt.AlignCenter, label)

    # ---------- 鼠标 / 键盘 ----------
    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.cancel()
            return
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.start = event.pos()
            self.end = event.pos()
            self.sel = QRect()
            self.panel.hide()
            self.update()

    def mouseMoveEvent(self, event):
        pos = event.pos()
        changed = pos != self._cursor
        self._cursor = pos
        if self.dragging:
            self.end = pos
            self.update()
            return
        if not self.sel.isEmpty():
            # 取景已确认、面板已显示：画面不再随鼠标变化，不再重绘。
            # 旧版这里每次都整屏重绘，会把操作面板一起重刷，看起来像在闪。
            return
        if not changed:
            return
        now = time.monotonic()
        if now - self._last_repaint < 0.03:   # 限制在 ~33fps，十字准线跟随足够顺滑
            return
        self._last_repaint = now
        self.update()

    def leaveEvent(self, event):
        if not self.sel.isEmpty():
            super().leaveEvent(event)
            return
        self._cursor = QPoint()
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.dragging:
            return
        self.dragging = False
        self.end = event.pos()
        sel = QRect(self.start, self.end).normalized()
        # 限制在窗口范围内（多屏虚拟桌面）
        sel = sel.intersected(QRect(0, 0, self.width(), self.height()))
        if sel.width() >= self.MIN_W and sel.height() >= self.MIN_H:
            self.sel = sel
            self.info.setText("取景区域：%d × %d 像素" % (sel.width(), sel.height()))
            self._place_panel()
            self.panel.show()
            self.panel.raise_()
        else:
            self.sel = QRect()
            self.panel.hide()
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.cancel()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._confirm()

    def _confirm(self):
        if self.sel.isEmpty() or self.done:
            return
        self.done = True
        self.panel.hide()
        self.confirmed.emit(self.sel.translated(self.desktop_rect.topLeft()))
        self.hide()

    def cancel(self):
        if self.done:
            return
        self.done = True
        self.closed.emit()
        self.close()


# ---------------------------------------------------------------- 全局热键
# Windows 热键消息必须由本线程的消息循环接收，故使用独立的 Win32 消息线程。
WNDPROC = ctypes.WINFUNCTYPE(wintypes.LPARAM, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)
WM_APP_QUIT = 0x8001
WM_APP_REBIND = 0x8002
WM_APP_REBIND_LONG = 0x8003
WM_APP_ACTIVATE = 0x8004          # 第二个实例唤醒已运行实例
ERROR_CLASS_ALREADY_EXISTS = 1410


# ---------------------------------------------------------------- 单实例保护
# 每台设备只允许运行一个 QuickSnap：用命名互斥体做硬性互斥（进程退出自动释放），
# 再靠一个隐藏顶层窗口把「重复启动」转成「唤醒已有实例」，避免第二个进程静默无反应。
SINGLE_MUTEX_NAME = "Local\\QuickSnap.SingleInstance.v1"
IPC_CLASS_NAME = "QuickSnapIPC"
IPC_WINDOW_TITLE = "QuickSnap.Main"
ERROR_ALREADY_EXISTS = 183

_single_mutex = None


def acquire_single_instance():
    """取得单实例锁；返回 False 表示本机已有实例在运行。"""
    global _single_mutex
    if sys.platform != "win32":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    handle = k32.CreateMutexW(None, True, SINGLE_MUTEX_NAME)
    if not handle:
        return True                      # 互斥体都建不出来时不阻止启动
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return False
    _single_mutex = handle               # 句柄随进程存活，退出时系统自动释放
    return True


def notify_running_instance():
    """唤醒已运行实例（弹出托盘菜单），返回是否找到目标窗口。"""
    if sys.platform != "win32":
        return False
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    u.FindWindowW.restype = wintypes.HWND
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                               wintypes.WPARAM, wintypes.LPARAM]
    u.PostMessageW.restype = wintypes.BOOL
    hwnd = u.FindWindowW(IPC_CLASS_NAME, None)
    if not hwnd:
        hwnd = u.FindWindowW(None, IPC_WINDOW_TITLE)
    if not hwnd:
        return False
    u.PostMessageW(hwnd, WM_APP_ACTIVATE, 0, 0)
    return True


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


class HotKeyWorker(QObject):
    triggered = pyqtSignal()          # 原候选热键：截图进编辑
    editor_triggered = pyqtSignal()   # F1：截图进编辑
    clipboard_triggered = pyqtSignal()  # Alt+A~L：截图直接进剪贴板
    long_triggered = pyqtSignal()     # Ctrl+Alt+L：长截图
    activate_requested = pyqtSignal()  # 第二个实例重复启动：唤醒本实例
    status = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        u = ctypes.WinDLL("user32", use_last_error=True)
        self.user32 = u
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = wintypes.LPARAM
        u.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND,
                                  wintypes.UINT, wintypes.UINT]
        self.hwnd = None
        self.ipc_hwnd = None
        self.registered_ids = []
        self.states = {"editor": "", "f1": False, "clip": "", "long": ""}
        self._wndproc = WNDPROC(self._on_message)
        self._ipc_wndproc = WNDPROC(self._on_ipc_message)

    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_HOTKEY:
            if wparam == F1_HOTKEY_ID:
                self.editor_triggered.emit()
            elif wparam == ALT_CLIP_BASE:
                self.clipboard_triggered.emit()
            elif wparam == LONG_HOTKEY_ID:
                self.long_triggered.emit()
            else:
                self.triggered.emit()
        elif msg == WM_APP_QUIT:
            self.user32.PostQuitMessage(0)
        elif msg == WM_APP_REBIND:
            self._do_rebind(int(wparam), int(lparam))
        elif msg == WM_APP_REBIND_LONG:
            self._do_rebind_long(int(wparam), int(lparam))
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_ipc_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_APP_ACTIVATE:
            self.activate_requested.emit()
            return 0
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _create_ipc_window(self, hinst):
        """创建一个隐藏的顶层窗口，供重复启动的进程 FindWindowW 找到并唤醒。"""
        u = self.user32
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._ipc_wndproc
        wc.hInstance = hinst
        wc.lpszClassName = IPC_CLASS_NAME
        if not u.RegisterClassW(ctypes.byref(wc)):
            if ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
                return
        # 不带 WS_VISIBLE：窗口存在但不显示、不占任务栏，FindWindowW 仍可按类名查到
        self.ipc_hwnd = u.CreateWindowExW(0, IPC_CLASS_NAME, IPC_WINDOW_TITLE,
                                          0, 0, 0, 0, 0, None, None, hinst, None)

    def run(self):
        try:
            u = self.user32
            hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
            class_name = "QuickSnapHotKey_%d" % os.getpid()
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            if not u.RegisterClassW(ctypes.byref(wc)):
                if ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
                    self.status.emit(dict(self.states))
                    return
            # HWND_MESSAGE：消息专用窗口，不显示、不占任务栏
            self.hwnd = u.CreateWindowExW(0, class_name, "QuickSnap", 0, 0, 0, 0, 0,
                                          wintypes.HWND(-3), None, hinst, None)
            self._create_ipc_window(hinst)
            states = self.states
            for i, (text, mods, vk) in enumerate(HOTKEY_CANDIDATES):
                if u.RegisterHotKey(self.hwnd, HOTKEY_ID + i, mods, vk):
                    self.registered_ids.append(HOTKEY_ID + i)
                    states["editor"] = text
                    break
            # F1（笔记本上 fn+F1 若映射为 F1 扫描码同样有效）
            if u.RegisterHotKey(self.hwnd, F1_HOTKEY_ID, 0, VK_F1):
                self.registered_ids.append(F1_HOTKEY_ID)
                states["f1"] = True
            # 用户自定义的剪贴板热键（只注册这一个）
            mods, vk = load_clip_hotkey()
            if u.RegisterHotKey(self.hwnd, ALT_CLIP_BASE, mods, vk):
                self.registered_ids.append(ALT_CLIP_BASE)
                states["clip"] = hotkey_text(mods, vk)
            # 长截图热键：优先用户自定义，失败则依次尝试默认候选
            lmods, lvk = load_long_hotkey()
            if lmods and lvk and u.RegisterHotKey(self.hwnd, LONG_HOTKEY_ID, lmods, lvk):
                self.registered_ids.append(LONG_HOTKEY_ID)
                states["long"] = hotkey_text(lmods, lvk)
            else:
                for text, cmods, cvk in LONG_HOTKEY_CANDIDATES:
                    if u.RegisterHotKey(self.hwnd, LONG_HOTKEY_ID, cmods, cvk):
                        self.registered_ids.append(LONG_HOTKEY_ID)
                        states["long"] = text
                        break
            self.status.emit(dict(states))
            msg = MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self.status.emit(dict(self.states))

    def _do_rebind(self, mods, vk):
        """在工作线程内注销旧热键并注册新热键，仅保留用户保存的这一个组合。"""
        if not self.hwnd:
            return
        u = self.user32
        if ALT_CLIP_BASE in self.registered_ids:
            u.UnregisterHotKey(self.hwnd, ALT_CLIP_BASE)
            self.registered_ids.remove(ALT_CLIP_BASE)
        label = ""
        if mods and vk and u.RegisterHotKey(self.hwnd, ALT_CLIP_BASE, mods, vk):
            self.registered_ids.append(ALT_CLIP_BASE)
            label = hotkey_text(mods, vk)
        self.states["clip"] = label
        self.status.emit(dict(self.states))

    def _do_rebind_long(self, mods, vk):
        """在工作线程内注销并重注册长截图热键。"""
        if not self.hwnd:
            return
        u = self.user32
        if LONG_HOTKEY_ID in self.registered_ids:
            u.UnregisterHotKey(self.hwnd, LONG_HOTKEY_ID)
            self.registered_ids.remove(LONG_HOTKEY_ID)
        label = ""
        if mods and vk and u.RegisterHotKey(self.hwnd, LONG_HOTKEY_ID, mods, vk):
            self.registered_ids.append(LONG_HOTKEY_ID)
            label = hotkey_text(mods, vk)
        self.states["long"] = label
        self.status.emit(dict(self.states))

    def stop(self):
        if self.hwnd:
            for hid in self.registered_ids:
                self.user32.UnregisterHotKey(self.hwnd, hid)
            self.user32.PostMessageW(self.hwnd, WM_APP_QUIT, 0, 0)


# ---------------------------------------------------------------- OCR（Windows 系统内置引擎，纯离线）
# Windows.Media.Ocr：系统自带引擎，零模型、零推理引擎、完全离线。
# 稳定性要点：WinRT 是 COM 组件，引擎/图片/结果对象必须在同一个协程内创建、
# 使用、解析为纯字符串后即释放；不要在协程外持有或访问这些 COM 对象，也不要
# 用 gc.collect() 强制回收（会与 Qt 消息循环争用导致崩溃/空结果）。


_OCR_CN_RE = __import__("re").compile(r"[\u4e00-\u9fff]")
_OCR_VALID_RE = __import__("re").compile(r"[\u4e00-\u9fffA-Za-z0-9]")


def _tidy_ocr_text(text):
    """系统 OCR 会在中文字符间插入空格，并可能产生噪声碎片。这里按规则清理。"""
    import re
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[A-Za-z0-9])", "", text)
    text = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff])", "", text)
    # 合并多余空白（保留英文单词间的单空格）
    text = re.sub(r"\s{2,}", " ", text)
    # 去除行首/行尾的孤立标点噪声
    text = text.strip(" \t·•.,;:、，。；：")
    return text.strip()


def _score_ocr_lines(lines):
    """对一组识别结果评分，用于多策略择优。越高越好，-1 表示无有效内容。"""
    if not lines:
        return -1.0
    joined = "".join(lines)
    if not _OCR_VALID_RE.search(joined):
        return -1.0
    cn = len(_OCR_CN_RE.findall(joined))
    valid = len(_OCR_VALID_RE.findall(joined))
    total = len(joined)
    noise = total - valid
    # 有效字符越多越好；中文加权；噪声（非有效字符）惩罚
    score = valid + cn * 0.6 - noise * 0.4
    # 行数适中（结构化内容）适度加分
    if 1 <= len(lines) <= 40:
        score += min(len(lines), 8) * 0.3
    # 过短的单行（疑似噪声碎片）惩罚
    if len(lines) == 1 and valid < 3:
        score -= 5
    return score


def qimage_to_bgra_bytes(img):
    """QImage 转 BGRA 原始字节，供 WinRT SoftwareBitmap 使用。"""
    if img.isNull():
        raise ValueError("图片为空，无法识别")
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    ptr = img.bits()
    if ptr is None:
        raise ValueError("图片像素数据不可用")
    ptr.setsize(h * w * 4)
    buf = bytes(ptr)
    # Qt ARGB32 内存布局为 BGRA（小端），恰好匹配 BitmapPixelFormat.BGRA8
    return buf, w, h


def _ocr_once(pixmap):
    """单次识别：新建引擎与位图，识别完成即释放。返回 (行文本列表, 错误信息)。"""
    engine = None
    try:
        import asyncio
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.graphics.imaging import (
            SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode)
        from winrt.windows.storage.streams import DataWriter

        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            return [], "系统未安装中文 OCR 语言包（设置 → 时间和语言 → 语言 → 添加中文）"

        raw, w, h = qimage_to_bgra_bytes(pixmap.toImage())

        async def _recognize():
            writer = DataWriter()
            writer.write_bytes(raw)
            bitmap = SoftwareBitmap(BitmapPixelFormat.BGRA8, w, h,
                                    BitmapAlphaMode.PREMULTIPLIED)
            bitmap.copy_from_buffer(writer.detach_buffer())
            return await engine.recognize_async(bitmap)

        result = asyncio.run(_recognize())
        lines = []
        if result and getattr(result, "lines", None):
            for line in result.lines:
                txt = _tidy_ocr_text(line.text)
                if txt:
                    lines.append(txt)
        return lines, ""
    except Exception as exc:
        return [], str(exc)
    finally:
        engine = None  # 依赖引用计数释放，不做 gc.collect（避免与 Qt 消息循环争用）


def _ocr_upscale(pixmap, scale, pad):
    """放大图片并加白边。Windows OCR 对文字像素高度敏感，小图放大后识别率显著提升。"""
    img = pixmap
    if scale != 1:
        img = img.scaled(max(1, img.width() * scale), max(1, img.height() * scale),
                         Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    if pad:
        canvas = QPixmap(img.width() + pad * 2, img.height() + pad * 2)
        canvas.fill(Qt.white)
        p = QPainter(canvas)
        p.drawPixmap(pad, pad, img)
        p.end()
        img = canvas
    return img


def _ocr_to_grayscale(pixmap):
    """转灰度图像。对低对比度背景上的浅色文字有时能提升识别率。"""
    img = pixmap.toImage().convertToFormat(QImage.Format_Grayscale8)
    return QPixmap.fromImage(img.convertToFormat(QImage.Format_ARGB32))


def recognize_pixmap(pixmap):
    """调用系统 OCR 识别图片，返回 (行文本列表, 错误信息)。

    Windows.Media.Ocr 对文字像素高度敏感，且单次识别可能漏字/错字。
    这里对多个候选策略（原图 / 放大 / 灰度增强）分别识别，对结果评分，
    选信息最全（有效字符最多、中文占比高、噪声少）的那个返回，而非
    "原图命中即返回"。这能显著提升识别准确度。
    """
    if pixmap is None or pixmap.isNull():
        return [], "图片为空，无法识别"

    last_error = ""
    best_lines, best_score = [], -1.0
    # 候选策略：(放大倍数, 白边像素, 是否灰度增强)。原图优先，择优而非命中即返回。
    strategies = [
        (1, 0, False),   # 原图
        (2, 8, False),   # 放大 2x + 白边（小区域主战场）
        (3, 0, False),   # 放大 3x
        (4, 12, False),  # 放大 4x + 白边（极小区域兜底）
        (2, 0, True),    # 灰度增强 + 放大 2x（低对比度文字）
    ]
    seen = set()
    for scale, pad, gray in strategies:
        key = (scale, pad, gray)
        if key in seen:
            continue
        seen.add(key)
        candidate = _ocr_upscale(pixmap, scale, pad)
        if gray:
            candidate = _ocr_to_grayscale(candidate)
        lines, error = _ocr_once(candidate)
        if lines:
            score = _score_ocr_lines(lines)
            if score > best_score:
                best_lines, best_score = lines, score
            # 结果已足够好（有效字符多），提前结束，避免无谓多次识别拖慢响应
            if best_score >= 20:
                break
        if error:
            last_error = error

    if best_lines:
        return best_lines, ""
    if last_error:
        return [], "识别失败：" + last_error
    # 所有策略都没识别出文字：多半是框选区域本身没有文字
    return [], "未识别到文字，请框选包含清晰文字的区域（框选大一些更易识别）"


class OCRResultDialog(QDialog):
    """展示 OCR 识别结果，支持一键复制与保存为 txt。"""

    def __init__(self, lines, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OCR 识别结果 - " + APP_NAME)
        self.setWindowIcon(parent.windowIcon() if parent and parent.windowIcon() else QIcon())
        self.resize(520, 380)
        self.lines = lines
        self.setStyleSheet("""
            QDialog { background: #EEF2F7; }
            QTextEdit { background: #FFFFFF; border: 1px solid #D3DEEB;
                        border-radius: 6px; padding: 8px; font-size: 13px; color: #1E293B; }
            QPushButton { background: #F4F7FB; border: 1px solid #D3DEEB; border-radius: 6px;
                          padding: 6px 14px; color: #334155; }
            QPushButton:hover { background: #E6F0FF; border-color: #93C5FD; }
            QLabel { color: #475569; font-size: 12px; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        if lines:
            text = "\n".join(lines)
            tip = "识别到 %d 行文字" % len(lines)
        else:
            text = ""
            tip = "未识别到文字"
        layout.addWidget(QLabel(tip))

        self.text_edit = QTextEdit()
        self.text_edit.setPlainText(text)
        self.text_edit.setReadOnly(True)
        layout.addWidget(self.text_edit)

        row = QHBoxLayout()
        row.addStretch(1)
        copy_btn = QPushButton("复制文字")
        copy_btn.clicked.connect(self._copy)
        row.addWidget(copy_btn)
        save_btn = QPushButton("保存 TXT")
        save_btn.clicked.connect(self._save)
        row.addWidget(save_btn)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

    def _copy(self):
        QApplication.clipboard().setText(self.text_edit.toPlainText())

    def _save(self):
        folder = screenshot_dir()
        default = os.path.join(folder, "OCR_%s.txt" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        path, _ = QFileDialog.getSaveFileName(self, "保存识别文字", default, "文本文件 (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.text_edit.toPlainText())
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))


# ---------------------------------------------------------------- 快捷键设置
class HotkeyRow(QWidget):
    """一行热键设置：修饰键勾选 + 字母键下拉 + 实时预览。"""

    def __init__(self, title, mods, vk, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(7)

        head = QHBoxLayout()
        name = QLabel(title)
        name.setStyleSheet("color:#1E293B; font-size:13px; font-weight:600;")
        head.addWidget(name)
        head.addStretch(1)
        self.preview = QLabel()
        self.preview.setStyleSheet(
            "color:#FFFFFF; background:#15803D; border-radius:4px;"
            "padding:3px 10px; font-size:12px; font-weight:600;")
        head.addWidget(self.preview)
        box.addLayout(head)

        row = QHBoxLayout()
        self.cb_ctrl = QCheckBox("Ctrl")
        self.cb_alt = QCheckBox("Alt")
        self.cb_shift = QCheckBox("Shift")
        for cb in (self.cb_ctrl, self.cb_alt, self.cb_shift):
            row.addWidget(cb)
        row.addSpacing(8)
        row.addWidget(QLabel("字母键"))
        self.key_combo = QComboBox()
        self.key_combo.addItems([chr(c) for c in range(0x41, 0x5B)])
        row.addWidget(self.key_combo)
        row.addStretch(1)
        box.addLayout(row)

        self.cb_ctrl.setChecked(bool(mods & MOD_CONTROL))
        self.cb_alt.setChecked(bool(mods & MOD_ALT))
        self.cb_shift.setChecked(bool(mods & MOD_SHIFT))
        self.key_combo.setCurrentIndex(vk - 0x41 if 0x41 <= vk <= 0x5A else 0)
        for cb in (self.cb_ctrl, self.cb_alt, self.cb_shift):
            cb.stateChanged.connect(self._update_preview)
        self.key_combo.currentIndexChanged.connect(self._update_preview)
        self._update_preview()

    def mods(self):
        m = 0
        if self.cb_ctrl.isChecked():
            m |= MOD_CONTROL
        if self.cb_alt.isChecked():
            m |= MOD_ALT
        if self.cb_shift.isChecked():
            m |= MOD_SHIFT
        return m

    def vk(self):
        return 0x41 + self.key_combo.currentIndex()

    def _update_preview(self):
        self.preview.setText(hotkey_text(self.mods(), self.vk()))


class HotkeySettingsDialog(QDialog):
    """同时设置「长截图」与「截图到剪贴板」两个热键。"""

    def __init__(self, clip_mods, clip_vk, long_mods, long_vk, parent=None):
        super().__init__(parent)
        self.setWindowTitle("快捷键设置 - " + APP_NAME)
        if parent is not None and not parent.windowIcon().isNull():
            self.setWindowIcon(parent.windowIcon())
        self.setStyleSheet("""
            QDialog { background: #F7FAF8; }
            QLabel { color: #475569; font-size: 12px; }
            QCheckBox { color: #334155; font-size: 12px; }
            QComboBox {
                background: #FFFFFF; border: 1px solid #BBF7D0; border-radius: 5px;
                padding: 3px 8px; color: #166534; min-width: 56px;
            }
            QComboBox:focus { border-color: #4ADE80; }
            QFrame[frameShape="4"] { color: #D7E9DC; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        self.long_row = HotkeyRow("长截图（滚动拼接）", long_mods, long_vk)
        self.clip_row = HotkeyRow("截图到剪贴板", clip_mods, clip_vk)
        layout.addWidget(self.long_row)
        layout.addWidget(self._hline())
        layout.addWidget(self.clip_row)

        hint = QLabel("截图进编辑固定为 F1 / Ctrl+Alt+A，无需设置。"
                      "两个热键不能相同；若被其它软件占用，保存后会自动失效并提示。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#64748B; font-size:11px;")
        layout.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(460, 240)

    def _hline(self):
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        return line

    def long_mods(self):
        return self.long_row.mods()

    def long_vk(self):
        return self.long_row.vk()

    def clip_mods(self):
        return self.clip_row.mods()

    def clip_vk(self):
        return self.clip_row.vk()

    def _accept(self):
        rows = [("长截图", self.long_row), ("截图到剪贴板", self.clip_row)]
        seen = {}
        for name, row in rows:
            mods, vk = row.mods(), row.vk()
            if mods == 0:
                QMessageBox.warning(self, "快捷键设置",
                                    "「%s」请至少选择一个修饰键（Ctrl / Alt / Shift）。" % name)
                return
            if any(mods == m and vk == v for _, m, v in HOTKEY_CANDIDATES):
                QMessageBox.warning(
                    self, "快捷键设置",
                    "「%s」%s 与截图进编辑热键冲突，请换一个。"
                    % (name, hotkey_text(mods, vk)))
                return
            key = (mods, vk)
            if key in seen:
                QMessageBox.warning(self, "快捷键设置",
                                    "「%s」与「%s」不能使用同一个组合。" % (name, seen[key]))
                return
            seen[key] = name
        self.accept()


# ---------------------------------------------------------------- 框选窗口
class CaptureOverlay(QWidget):
    captured = pyqtSignal(QPixmap)
    closed = pyqtSignal()

    def __init__(self, hint=None):
        super().__init__(None)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

        self.hint = hint or "拖动鼠标框选区域   |   Esc 取消"
        self.fullpix, self.desktop_rect = grab_screens()
        self.setGeometry(self.desktop_rect)
        self.start = QPoint()
        self.end = QPoint()
        self.selecting = False
        self.done = False

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.fullpix)
        if not self.selecting:
            painter.fillRect(self.rect(), QColor(0, 0, 0, 55))
            painter.setPen(QColor(255, 255, 255))
            font = QFont("Microsoft YaHei", 16)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignCenter, self.hint)
        else:
            sel = QRect(self.start, self.end).normalized()
            region = QRegion(self.rect())
            region = region.subtracted(QRegion(sel))
            painter.setClipRegion(region)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 145))
            painter.setClipping(False)
            painter.setPen(QPen(QColor("#38BDF8"), 1, Qt.DashLine))
            painter.drawRect(sel.adjusted(0, 0, -1, -1))
            label = "%d x %d" % (sel.width(), sel.height())
            p = sel.topLeft()
            if p.y() < 22:
                p.setY(p.y() + sel.height())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#1E293B"))
            painter.drawRect(p.x(), p.y() - 20, 88, 20)
            painter.setPen(QColor("white"))
            painter.setFont(QFont("Microsoft YaHei", 9))
            painter.drawText(p.x() + 5, p.y() - 4, label)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.cancel()
            return
        if event.button() == Qt.LeftButton:
            self.selecting = True
            self.start = event.pos()
            self.end = event.pos()
            self.update()

    def mouseMoveEvent(self, event):
        if self.selecting:
            self.end = event.pos()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.selecting:
            return
        self.end = event.pos()
        sel = QRect(self.start, self.end).normalized()
        if sel.width() >= 3 and sel.height() >= 3:
            self.done = True
            self.captured.emit(self.fullpix.copy(sel))
        else:
            self.cancel()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.cancel()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.selecting:
            sel = QRect(self.start, self.end).normalized()
            if sel.width() >= 3 and sel.height() >= 3:
                self.done = True
                self.captured.emit(self.fullpix.copy(sel))
            else:
                self.cancel()

    def cancel(self):
        if not self.done:
            self.done = True
            self.closed.emit()
        self.close()


# ---------------------------------------------------------------- 画板
class Canvas(QLabel):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setAlignment(Qt.AlignTop | Qt.AlignLeft)

    def mousePressEvent(self, event):
        self.editor.on_press(event.pos(), event.button())

    def mouseMoveEvent(self, event):
        self.editor.on_move(event.pos())

    def mouseReleaseEvent(self, event):
        self.editor.on_release(event.pos(), event.button())

    def mouseDoubleClickEvent(self, event):
        self.editor.on_double_click(event.pos())


class TextEditor(QTextEdit):
    """覆盖在画板上的就地富文本编辑器。

    - 鼠标移到四边/四角时显示方向光标，可直接拖动缩放（输入文字时也能拉伸）
    - 输入内容变多时自动向下增高；失焦或 Esc 后自动提交
    """

    def __init__(self, op, editor):
        super().__init__(editor.canvas)
        self.op = op
        self.editor = editor
        x, y, w, h = op["rect"]
        self.setGeometry(x, y, w, h)
        self.document().setDocumentMargin(2)
        self.setHtml(op["html"])
        self.setStyleSheet(
            "QTextEdit{background:rgba(255,255,255,235);border:1px dashed #38BDF8;"
            "selection-background-color:#93C5FD;}"
        )
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self._resize_start = None
        # 手动 setGeometry 添加的子控件不会自动显示，必须显式 show()
        self.show()
        self.raise_()
        self.setFocus()
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.setTextCursor(cursor)
        self.textChanged.connect(self._auto_grow)

    def _sync_rect(self):
        self.op["rect"] = (self.x(), self.y(), self.width(), self.height())

    def _auto_grow(self):
        """内容增多时自动增高，不覆盖用户手动缩小的尺寸。"""
        if self._resize_start is not None:
            return
        needed = int(self.document().size().height()) + 8
        if needed <= self.height():
            return
        max_h = self.editor.original.height() - self.y()
        new_h = min(needed, max_h)
        if new_h > self.height():
            self.resize(self.width(), new_h)
            self._sync_rect()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            handle = hit_resize_handle(self.rect(), event.pos())
            if handle:
                self._resize_start = (handle, QPoint(event.globalPos()), QRect(self.geometry()))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resize_start is not None:
            handle, start, geo = self._resize_start
            g = QPoint(event.globalPos())
            r = resize_rect(geo, handle, g.x() - start.x(), g.y() - start.y())
            bounds = QRect(0, 0, self.editor.original.width(), self.editor.original.height())
            r = r.intersected(bounds)
            if r.width() >= TEXT_MIN_W and r.height() >= TEXT_MIN_H:
                self.setGeometry(r)
                self._sync_rect()
                self.op["manual"] = True
            event.accept()
            return
        handle = hit_resize_handle(self.rect(), event.pos())
        self.setCursor(RESIZE_CURSORS.get(handle, Qt.IBeamCursor))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resize_start is not None:
            self._resize_start = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event):
        self.editor.commit_text_editor()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape or (
                event.modifiers() & Qt.ControlModifier and event.key() == Qt.Key_Return):
            self.editor.commit_text_editor()
            return
        super().keyPressEvent(event)


# ---------------------------------------------------------------- 标注窗口
class EditorWindow(QMainWindow):
    closed = pyqtSignal()   # 窗口已关闭：让 TrayApp 立刻断引用，否则整图位图会一直挂着

    def __init__(self, pixmap, icon):
        super().__init__()
        # 关闭即销毁 C++ 对象，避免窗口树和整图缓冲常驻
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.icon = icon
        self.setWindowIcon(icon)
        self.setWindowTitle("截图标注 - " + APP_NAME)
        self.original = pixmap
        self.ops = []
        self.preview = None
        # 记住上次使用的工具；首次打开默认 OCR（不再总是回到直线）
        s = QSettings(settings_file(), QSettings.IniFormat)
        saved_tool = s.value("editor/last_tool", "", type=str)
        self.tool = saved_tool if saved_tool in TOOL_HINTS else "ocr"
        self.color = QColor("#EF4444")
        self.pen_width = 3
        self.font_size = 20
        self.pressing = False
        self.text_editor = None
        self.selected_op = None
        self.drag_op = None
        self.drag_handle = None
        self.drag_start = QPoint()
        self.drag_rect = QRect()
        # 图章（区域克隆）状态
        self.stamp_src = None            # 已取样的源区域 (x, y, w, h)
        self.stamp_sampling = False      # 正在框选源区域
        self.stamp_sample_start = QPoint()
        self.stamp_sample_rect = QRect()
        self.stamp_preview_pos = None    # 待粘贴时跟随鼠标的位置
        self.stamp_drag_op = None        # 正在拖动的图章块
        self.stamp_drag_orig = None
        self.stamp_resize_op = None      # 正在缩放的图章块
        self.stamp_resize_handle = None
        self.stamp_resize_orig = None
        self.ocr_busy = False
        dpi = self.logicalDpiX() or 96
        self.text_w = max(40, int(round(3.0 * dpi / 2.54)))
        self.text_h = max(24, int(round(1.0 * dpi / 2.54)))
        self.status_label = QLabel(TOOL_HINTS[self.tool] + "  |  " + SHORTCUTS)

        self._build_ui()
        self.refresh()
        screen = QApplication.primaryScreen().availableGeometry()
        # 长图：高度明显超过一屏时给出滚动查看提示
        self.is_long = pixmap.height() > screen.height()
        w = min(pixmap.width() + 36, screen.width() - 80)
        h = min(pixmap.height() + 140, screen.height() - 80)
        self.resize(max(w, 560), max(h, 360))
        self.move(screen.center().x() - self.width() // 2, screen.top() + 40)
        if self.is_long:
            self.status_label.setText(
                "长图 %d × %d ｜ 滚轮或拖动右侧滚动条上下查看 ｜ %s"
                % (pixmap.width(), pixmap.height(), SHORTCUTS))

    STYLE_SHEET = """
        QMainWindow { background: #EEF2F7; }
        QWidget#toolbar {
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                        stop:0 #E8FAEE, stop:0.5 #C8F2D6, stop:1 #AEEAC2);
            border: 1px solid #86EFAC;
            border-radius: 8px;
            margin: 6px 8px 2px 8px;
        }
        QPushButton {
            background: #FFF8E7; color: #166534;
            border: 1px solid #C9E9D2; border-radius: 6px;
            padding: 5px 10px; font-size: 12px;
        }
        QPushButton:hover { background: #FFFDF5; border-color: #4ADE80; color: #14532D; }
        QPushButton:pressed { background: #FDF3DC; }
        QPushButton:checked {
            background: #FFF8E7; color: #15803D;
            border: 2px solid #15803D; padding: 4px 9px;
        }
        QPushButton:checked:hover { background: #FFFDF5; }
        QPushButton#iconBtn {
            background: #FFF8E7; border: 1px solid #C9E9D2;
            border-radius: 7px; padding: 0; min-width: 0;
        }
        QPushButton#iconBtn:hover { background: #FFFFFF; border-color: #4ADE80; }
        QPushButton#iconBtn:pressed { background: #EAF7EE; }
        QPushButton#iconBtn:checked {
            background: #FFFFFF; border: 2px solid #15803D;
            padding: 0;
        }
        QPushButton#colorBtn {
            background: #FFF8E7; border: 1px solid #C9E9D2;
            border-radius: 7px; padding: 0; min-width: 0;
        }
        QPushButton#colorBtn:hover { border-color: #4ADE80; }
        QToolTip {
            background: #FFFFFF; color: #14532D; border: 1px solid #86EFAC;
            padding: 5px 8px; font-size: 11px;
        }
        QLabel { color: #166534; font-size: 12px; }
        QLabel#section { color: #15803D; font-size: 11px; font-weight: bold; padding: 0 2px; }
        QSpinBox {
            background: #FFF8E7; border: 1px solid #C9E9D2; border-radius: 5px;
            padding: 3px 6px; color: #166534; min-width: 46px;
        }
        QSpinBox:focus { border-color: #4ADE80; }
        QFrame[frameShape="4"] { color: rgba(22,101,52,0.30); }  /* VLine 分隔 */
        QScrollArea { background: #E4EAF2; border: none; }
        QWidget#canvasWrap { background: #E4EAF2; }
        QLabel#hint {
            background: #FFFFFF; color: #475569; border: 1px solid #D8E1EC;
            border-radius: 6px; padding: 5px 10px; margin: 2px 8px 6px 8px; font-size: 11px;
        }
    """

    @staticmethod
    def _separator():
        line = QFrame()
        line.setFrameShape(QFrame.VLine)
        line.setFrameShadow(QFrame.Sunken)
        line.setFixedHeight(20)
        return line

    def _icon_button(self, key, tip, slot=None, toggle=False, checked=False,
                     size=30, gloss="#166534", bg="#FFF8E7"):
        """统一的图标按钮：固定方形、无文字、悬停提示说明用途与快捷键。"""
        btn = QPushButton()
        btn.setObjectName("iconBtn")
        btn.setCheckable(toggle)
        if toggle:
            btn.setChecked(checked)
            btn.setIcon(make_toggle_icon(key, 20, gloss, "#0F5132", bg))
        else:
            btn.setIcon(make_icon(key, 20, gloss, bg))
        btn.setIconSize(QSize(20, 20))
        btn.setFixedSize(size, size)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip(tip)
        if slot is not None:
            btn.clicked.connect(slot)
        return btn

    def _build_ui(self):
        self.setStyleSheet(self.STYLE_SHEET)

        tool_widget = QWidget()
        tool_widget.setObjectName("toolbar")
        rows = QVBoxLayout(tool_widget)
        rows.setContentsMargins(10, 8, 10, 8)
        rows.setSpacing(7)

        # 第一行：10 个绘制工具（仅图标，名称/快捷键/说明见 tooltip）
        row1 = QHBoxLayout()
        row1.setSpacing(5)
        lbl = QLabel("标注")
        lbl.setObjectName("section")
        row1.addWidget(lbl)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for key, title, cap in TOOL_SPECS:
            btn = self._icon_button(
                key, tool_tooltip(key, title, cap),
                toggle=True, checked=(key == self.tool))
            btn.setProperty("tool", key)
            self.group.addButton(btn)
            row1.addWidget(btn)
        row1.addStretch(1)
        self.group.buttonClicked.connect(self._on_tool_clicked)
        rows.addLayout(row1)

        # 第二行：样式设置 + 操作按钮（同样只显示图标）
        row2 = QHBoxLayout()
        row2.setSpacing(5)
        lbl2 = QLabel("样式")
        lbl2.setObjectName("section")
        row2.addWidget(lbl2)
        self.color_btn = QPushButton()
        self.color_btn.setObjectName("colorBtn")
        self.color_btn.setFixedSize(30, 30)
        self.color_btn.setCursor(Qt.PointingHandCursor)
        self.color_btn.clicked.connect(self._pick_color)
        self._update_color_btn()
        row2.addWidget(self.color_btn)

        row2.addWidget(QLabel("线宽"))
        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 30)
        self.width_spin.setValue(self.pen_width)
        self.width_spin.valueChanged.connect(self._on_setting_changed)
        row2.addWidget(self.width_spin)

        row2.addWidget(QLabel("字号"))
        self.font_spin = QSpinBox()
        self.font_spin.setRange(8, 96)
        self.font_spin.setValue(self.font_size)
        self.font_spin.valueChanged.connect(self._on_setting_changed)
        row2.addWidget(self.font_spin)

        row2.addWidget(self._separator())
        lbl3 = QLabel("操作")
        lbl3.setObjectName("section")
        row2.addWidget(lbl3)
        row2.addWidget(self._icon_button(
            "undo", "撤销（Ctrl+Z）", self.undo))
        row2.addWidget(self._icon_button(
            "copy", "只复制截图（Ctrl+C）\n复制到剪贴板，窗口保持打开",
            lambda: self.copy(False)))
        row2.addWidget(self._icon_button(
            "copyClose", "复制并关闭（Ctrl+Shift+C）\n复制到剪贴板并自动关闭窗口",
            lambda: self.copy(True)))
        row2.addWidget(self._icon_button(
            "save", "保存图片（Ctrl+S）", self.save))
        row2.addStretch(1)
        rows.addLayout(row2)

        self.canvas = Canvas(self)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.canvas)
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignCenter)

        self.status_label.setObjectName("hint")
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(tool_widget)
        layout.addWidget(self.scroll)
        layout.addWidget(self.status_label)
        self.setCentralWidget(central)

    def _on_tool_clicked(self, btn):
        self.tool = btn.property("tool")
        self.canvas.setCursor(Qt.IBeamCursor if self.tool == "text" else Qt.CrossCursor)
        self.status_label.setText(TOOL_HINTS[self.tool] + "  |  " + SHORTCUTS)
        s = QSettings(settings_file(), QSettings.IniFormat)
        s.setValue("editor/last_tool", self.tool)
        s.sync()

    def _pick_color(self):
        c = QColorDialog.getColor(self.color, self, "选择标注颜色")
        if c.isValid():
            self.color = c
            self._update_color_btn()
            self._apply_text_format(color=c)

    def _update_color_btn(self):
        """画一个调色板图标（含当前颜色指示点）作为按钮图标。"""
        pm = QPixmap(22, 22)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        # 调色板外圈（白底描边）
        p.setPen(QPen(QColor("#64748B"), 1.4))
        p.setBrush(QBrush(QColor("#FFFFFF")))
        p.drawEllipse(1, 1, 20, 20)
        # 调色板上的彩色斑点
        for (cx, cy, col) in ((7, 7, "#EF4444"), (14, 6, "#F59E0B"),
                              (17, 12, "#22C55E"), (6, 14, "#3B82F6")):
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(col)))
            p.drawEllipse(cx - 2, cy - 2, 4, 4)
        # 中央大圆点显示当前选中的颜色
        p.setPen(QPen(QColor("#334155"), 1.2))
        p.setBrush(QBrush(self.color))
        p.drawEllipse(8, 8, 7, 7)
        p.end()
        self.color_btn.setIcon(QIcon(pm))
        self.color_btn.setIconSize(QSize(20, 20))
        self.color_btn.setToolTip("标注颜色：" + self.color.name() + "（点击更换）")

    def _on_setting_changed(self):
        self.pen_width = self.width_spin.value()
        self.font_size = self.font_spin.value()
        self._apply_text_format(size=self.font_size)

    # ---------- 绘制 ----------
    def render(self):
        out = QPixmap(self.original.size())
        out.fill(Qt.white)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPixmap(0, 0, self.original)
        sequence = list(self.ops)
        if self.preview:
            sequence.append(self.preview)
        for op in sequence:
            if op["type"] == "mosaic":
                # 马赛克必须基于"此前已绘制的内容"取样，先结束 painter 再处理像素
                painter.end()
                self._apply_mosaic(out, op)
                painter.begin(out)
                painter.setRenderHint(QPainter.Antialiasing)
            elif op["type"] == "eraser":
                # 擦除已绘制内容并露出原图，同样需要重启 painter
                painter.end()
                out = self._apply_eraser(out, op)
                painter = QPainter(out)
                painter.setRenderHint(QPainter.Antialiasing)
            else:
                self._draw_op(painter, op)
        painter.end()
        return out

    def _apply_eraser(self, out, op):
        """画笔路径覆盖处恢复为原图，实现"擦除标注露出背景"。"""
        erased = QPixmap(out.size())
        erased.fill(Qt.transparent)  # 必须在带 alpha 的画布上擦除，否则 Clear 会变黑
        p = QPainter(erased)
        p.drawPixmap(0, 0, out)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.setPen(QPen(Qt.white, int(op["radius"] * 2), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        pts = self._stroke_points(op)
        if len(pts) == 1:
            p.drawPoint(pts[0])
        else:
            p.drawPolyline(pts)
        p.end()
        result = QPixmap(self.original)
        rp = QPainter(result)
        rp.drawPixmap(0, 0, erased)
        rp.end()
        return result

    @staticmethod
    def _stroke_points(op):
        return [QPoint(int(x), int(y)) for x, y in op["points"]]

    @staticmethod
    def _apply_mosaic(pixmap, op):
        """把矩形区域缩小再放大，形成块状马赛克；block 越大颗粒越粗。"""
        rect = QRect(QPoint(*op["start"]), QPoint(*op["end"])).normalized()
        rect = rect.intersected(pixmap.rect())
        if rect.width() < 2 or rect.height() < 2:
            return
        block = max(2, int(op.get("block", 12)))
        small = pixmap.copy(rect).scaled(
            max(1, rect.width() // block), max(1, rect.height() // block),
            Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        mosaic = small.scaled(rect.size(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
        p = QPainter(pixmap)
        p.drawPixmap(rect, mosaic)
        p.end()

    def _draw_op(self, painter, op):
        if op["type"] == "stamp":
            sx, sy, sw, sh = op["src"]
            px, py = op["pos"]
            tw, th = op.get("size", (sw, sh))
            piece = self.original.copy(int(sx), int(sy), int(sw), int(sh))
            if (tw, th) != (sw, sh):
                piece = piece.scaled(max(1, tw), max(1, th),
                                     Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            painter.drawPixmap(int(px), int(py), piece)
            return
        if op["type"] == "pen":
            pts = self._stroke_points(op)
            painter.setPen(QPen(op["color"], op["width"], Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            if len(pts) == 1:
                painter.drawPoint(pts[0])
            else:
                painter.drawPolyline(pts)
            return
        if op["type"] == "text":
            x, y, w, h = op["rect"]
            # 提交后只绘制文字本身，不画文本框底色（编辑期的底色由 TextEditor 负责）
            doc = QTextDocument()
            doc.setDocumentMargin(2)
            doc.setHtml(op["html"])
            doc.setTextWidth(max(20, w - 4))
            painter.save()
            painter.translate(x + 2, y + 2)
            doc.drawContents(painter)
            painter.restore()
            return

        color = op["color"]
        pen = QPen(color, op["width"], Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        s, e = op["start"], op["end"]
        p1 = QPoint(int(s[0]), int(s[1]))
        p2 = QPoint(int(e[0]), int(e[1]))
        if op["type"] in ("line", "arrow"):
            painter.drawLine(p1, p2)
            if op["type"] == "arrow":
                self._draw_arrow_head(painter, p1, p2, op["width"])
        else:
            rect = QRect(p1, p2).normalized()
            if op["type"] == "rect":
                painter.drawRect(rect)
            elif op["type"] == "ellipse":
                painter.drawEllipse(rect)

    @staticmethod
    def _draw_arrow_head(painter, start, end, width):
        """在 end 处绘制箭头头部，两条短线沿方向向后张开。"""
        dx = end.x() - start.x()
        dy = end.y() - start.y()
        length = math.hypot(dx, dy)
        if length < 4:
            return
        angle = math.atan2(dy, dx)
        head_len = min(max(12, width * 4), length * 0.8)
        spread = 0.42  # 约 24°
        for sign in (-1, 1):
            a = angle + math.pi + sign * spread
            hx = end.x() + head_len * math.cos(a)
            hy = end.y() + head_len * math.sin(a)
            painter.drawLine(end, QPoint(int(hx), int(hy)))

    def refresh(self):
        pix = self.render()
        overlay = QPainter(pix)
        if (self.selected_op is not None and self.selected_op["type"] == "text"
                and self.text_editor is None):
            overlay.setPen(QPen(QColor("#38BDF8"), 1, Qt.DashLine))
            overlay.setBrush(Qt.NoBrush)
            rect = QRect(*self.selected_op["rect"])
            overlay.drawRect(rect)
            overlay.setPen(QPen(QColor("#1D4ED8"), 1))
            for pt in self._handle_points(rect).values():
                overlay.setBrush(QBrush(QColor("white")))
                overlay.drawRect(QRect(pt.x() - 5, pt.y() - 5, 10, 10))
        if self.tool == "stamp":
            # 正在框选源区域
            if self.stamp_sampling and not self.stamp_sample_rect.isEmpty():
                overlay.setPen(QPen(QColor("#38BDF8"), 1, Qt.DashLine))
                overlay.setBrush(QBrush(QColor(56, 189, 248, 45)))
                overlay.drawRect(self.stamp_sample_rect)
            # 待粘贴：内容跟随鼠标，源区域用橙框标出
            if self.stamp_src is not None and self.stamp_preview_pos is not None:
                sx, sy, sw, sh = self.stamp_src
                px, py = self.stamp_preview_pos.x(), self.stamp_preview_pos.y()
                overlay.setOpacity(0.78)
                overlay.drawPixmap(px, py, self.original.copy(sx, sy, sw, sh))
                overlay.setOpacity(1.0)
                overlay.setPen(QPen(QColor("#38BDF8"), 1, Qt.DashLine))
                overlay.setBrush(Qt.NoBrush)
                overlay.drawRect(QRect(px, py, sw, sh))
                overlay.setPen(QPen(QColor("#F59E0B"), 1, Qt.DotLine))
                overlay.drawRect(QRect(sx, sy, sw, sh))
            # 已粘贴的图章块被选中：虚线框 + 四角/四边手柄，可直接拉伸覆盖面积
            if self.selected_op is not None and self.selected_op["type"] == "stamp":
                rect = self._stamp_rect(self.selected_op)
                overlay.setPen(QPen(QColor("#38BDF8"), 1, Qt.DashLine))
                overlay.setBrush(Qt.NoBrush)
                overlay.drawRect(rect)
                overlay.setPen(QPen(QColor("#1D4ED8"), 1))
                for pt in self._handle_points(rect).values():
                    overlay.setBrush(QBrush(QColor("white")))
                    overlay.drawRect(QRect(pt.x() - 5, pt.y() - 5, 10, 10))
        overlay.end()
        self.canvas.setPixmap(pix)
        self.canvas.resize(pix.size())

    @staticmethod
    def _handle_points(rect):
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        return {
            "left": QPoint(x, y + h // 2), "right": QPoint(x + w, y + h // 2),
            "top": QPoint(x + w // 2, y), "bottom": QPoint(x + w // 2, y + h),
            "tl": QPoint(x, y), "tr": QPoint(x + w, y),
            "bl": QPoint(x, y + h), "br": QPoint(x + w, y + h),
        }

    def _hit_text(self, pos):
        for op in reversed(self.ops):
            if op["type"] == "text" and QRect(*op["rect"]).contains(pos):
                return op
        return None

    def _hit_handle(self, op, pos):
        if op is None:
            return None
        return hit_resize_handle(QRect(*op["rect"]), pos)

    def _new_html(self):
        return ('<p style="margin:0;"><span style="font-family:Microsoft YaHei;'
                'font-size:%dpt;color:%s;"></span></p>' % (self.font_size, self.color.name()))

    def _open_text_editor(self, op):
        self.commit_text_editor()
        self.selected_op = op
        self.text_editor = TextEditor(op, self)
        self.refresh()

    def commit_text_editor(self):
        editor = self.text_editor
        if editor is None:
            return
        self.text_editor = None
        html = editor.toHtml()
        editor.setParent(None)
        editor.deleteLater()
        op = self.selected_op
        doc = QTextDocument()
        doc.setHtml(html)
        if not doc.toPlainText().strip():
            if op in self.ops:
                self.ops.remove(op)
            self.selected_op = None
            self.refresh()
            return
        x, y, cur_w, cur_h = op["rect"]
        if op.get("manual"):
            # 用户手动拉伸过：保留手动尺寸，仅夹到画布范围内
            w = min(cur_w, self.original.width() - x)
            h = min(cur_h, self.original.height() - y)
        else:
            doc.setDocumentMargin(2)
            doc.setTextWidth(-1)
            ideal = int(doc.idealWidth()) + 8
            doc.setTextWidth(max(ideal, self.text_w - 4))
            w = min(max(self.text_w, ideal), self.original.width() - x)
            h = min(max(self.text_h, int(doc.size().height()) + 6), self.original.height() - y)
        op["rect"] = (x, y, max(TEXT_MIN_W, w), max(TEXT_MIN_H, h))
        op["html"] = html
        # 提交后取消选中，避免虚线框残留——画面只保留文字本身
        self.selected_op = None
        self.refresh()

    def _apply_text_format(self, color=None, size=None):
        fmt = QTextCharFormat()
        if color is not None:
            fmt.setForeground(color)
        if size is not None:
            fmt.setFontPointSize(size)
        if fmt.isEmpty():
            return
        if self.text_editor is not None:
            cursor = self.text_editor.textCursor()
            if cursor.hasSelection():
                cursor.mergeCharFormat(fmt)
                self.text_editor.setTextCursor(cursor)
            else:
                self.text_editor.setCurrentCharFormat(fmt)
            return
        op = self.selected_op
        if op is not None and op["type"] == "text":
            doc = QTextDocument()
            doc.setHtml(op["html"])
            cursor = QTextCursor(doc)
            cursor.select(QTextCursor.Document)
            cursor.mergeCharFormat(fmt)
            op["html"] = doc.toHtml()
            self.refresh()

    def _make_op(self, kind, start, end=None):
        op = {"type": kind, "start": (start.x(), start.y()),
              "end": (end.x(), end.y()) if end else (start.x(), start.y()),
              "color": QColor(self.color), "width": self.pen_width}
        if kind == "mosaic":
            op["block"] = max(8, self.pen_width)  # 颗粒随线宽变化，保证打码效果
        elif kind in ("pen", "eraser"):
            op["points"] = [(start.x(), start.y())]
            if kind == "eraser":
                op["radius"] = max(6, self.pen_width * 2)  # 橡皮半径随线宽变化
        return op

    def on_press(self, pos, button):
        if button != Qt.LeftButton:
            return
        if self.tool == "stamp":
            # 先检测已有图章块的手柄（缩放），后粘贴的优先
            for op in reversed(self.ops):
                if op["type"] == "stamp":
                    handle = self._hit_stamp_handle(op, pos)
                    if handle:
                        self.selected_op = op
                        self.stamp_resize_op = op
                        self.stamp_resize_handle = handle
                        self.stamp_resize_orig = QRect(self._stamp_rect(op))
                        self.drag_start = QPoint(pos)
                        self.pressing = True
                        self.canvas.setCursor(RESIZE_CURSORS[handle])
                        self.refresh()
                        return
            if self.stamp_src is not None:
                # 已有取样：命中已有图章块则拖动，否则在点击处粘贴（可连续粘贴）
                hit = self._hit_stamp(pos)
                if hit is not None:
                    self.selected_op = hit
                    self.stamp_drag_op = hit
                    self.stamp_drag_orig = hit["pos"]
                    self.drag_start = QPoint(pos)
                    self.pressing = True
                    self.canvas.setCursor(Qt.SizeAllCursor)
                    self.refresh()
                    return
                sx, sy, sw, sh = self.stamp_src
                op = {"type": "stamp", "src": self.stamp_src,
                      "pos": (pos.x(), pos.y()), "size": (sw, sh)}
                self.ops.append(op)
                self.stamp_preview_pos = QPoint(pos)
                self.refresh()
                return
            # 尚无取样：开始框选源区域
            self.selected_op = None
            self.stamp_sampling = True
            self.stamp_sample_start = QPoint(pos)
            self.stamp_sample_rect = QRect(pos, pos)
            self.pressing = True
            self.refresh()
            return
        if self.tool == "text":
            if self.text_editor is not None:
                self.commit_text_editor()
            # 优先检测手柄（手柄可能落在框边界外侧）
            for op in reversed(self.ops):
                if op["type"] == "text":
                    handle = self._hit_handle(op, pos)
                    if handle:
                        self._begin_drag(op, pos, handle)
                        return
            hit = self._hit_text(pos)
            if hit is not None:
                self._begin_drag(hit, pos, "move")
                return
            op = {"type": "text", "rect": (pos.x(), pos.y(), self.text_w, self.text_h),
                  "html": self._new_html()}
            self.ops.append(op)
            self._open_text_editor(op)
            return
        self.selected_op = None
        if self.tool == "ocr":
            # OCR：在图片上拖框选区域，松开后识别（复用矩形预览）
            self.pressing = True
            self.preview = self._make_op("rect", pos)
            return
        self.pressing = True
        self.preview = self._make_op(self.tool, pos)

    def _begin_drag(self, op, pos, handle):
        self.selected_op = op
        self.drag_handle = handle
        self.drag_op = op
        self.drag_start = QPoint(pos)
        self.drag_rect = QRect(*op["rect"])
        self.pressing = True
        self.canvas.setCursor(RESIZE_CURSORS.get(handle, Qt.SizeAllCursor))
        self.refresh()

    @staticmethod
    def _stamp_rect(op):
        px, py = op["pos"]
        tw, th = op.get("size", (op["src"][2], op["src"][3]))
        return QRect(px, py, tw, th)

    def _hit_stamp_handle(self, op, pos):
        """图章手柄命中，容差与其它工具一致（12px）。"""
        return hit_resize_handle(self._stamp_rect(op), pos)

    def _hit_stamp(self, pos, margin=12):
        """命中已粘贴的图章块，后粘贴的优先；margin 提升点选灵敏度。"""
        for op in reversed(self.ops):
            if op["type"] == "stamp":
                if self._stamp_rect(op).adjusted(-margin, -margin, margin, margin).contains(pos):
                    return op
        return None

    def _reset_stamp(self):
        self.stamp_src = None
        self.stamp_sampling = False
        self.stamp_preview_pos = None
        self.stamp_drag_op = None
        self.stamp_drag_orig = None
        self.stamp_resize_op = None
        self.stamp_resize_handle = None
        self.stamp_resize_orig = None

    def on_double_click(self, pos):
        if self.tool != "text":
            return
        hit = self._hit_text(pos)
        if hit is not None:
            self._open_text_editor(hit)

    def on_move(self, pos):
        if self.tool == "stamp":
            if self.stamp_sampling and self.pressing:
                self.stamp_sample_rect = QRect(self.stamp_sample_start, pos).normalized()
                self.refresh()
                return
            if self.stamp_resize_op is not None and self.pressing:
                dx = pos.x() - self.drag_start.x()
                dy = pos.y() - self.drag_start.y()
                dst_rect = self.stamp_resize_orig
                new_rect = resize_rect(dst_rect, self.stamp_resize_handle, dx, dy,
                                       min_w=8, min_h=8)
                self.stamp_resize_op["pos"] = (new_rect.x(), new_rect.y())
                self.stamp_resize_op["size"] = (new_rect.width(), new_rect.height())
                self.refresh()
                return
            if self.stamp_drag_op is not None and self.pressing:
                dx = pos.x() - self.drag_start.x()
                dy = pos.y() - self.drag_start.y()
                ox, oy = self.stamp_drag_orig
                self.stamp_drag_op["pos"] = (ox + dx, oy + dy)
                self.refresh()
                return
            if self.stamp_src is not None:
                self.stamp_preview_pos = QPoint(pos)
                # 悬停手柄显示方向光标，命中块显示移动光标
                for op in reversed(self.ops):
                    if op["type"] == "stamp":
                        h = self._hit_stamp_handle(op, pos)
                        if h:
                            self.canvas.setCursor(RESIZE_CURSORS[h])
                            self.refresh()
                            return
                self.canvas.setCursor(Qt.SizeAllCursor if self._hit_stamp(pos) else Qt.CrossCursor)
                self.refresh()
                return
            return
        if self.tool == "text" and not self.pressing and self.text_editor is None:
            # 悬停反馈：靠近手柄显示方向光标，靠近文本框显示移动光标
            hit = None
            for op in reversed(self.ops):
                if op["type"] == "text":
                    handle = self._hit_handle(op, pos)
                    if handle:
                        self.canvas.setCursor(RESIZE_CURSORS[handle])
                        return
                    if hit is None and QRect(*op["rect"]).contains(pos):
                        hit = op
            self.canvas.setCursor(Qt.SizeAllCursor if hit else Qt.IBeamCursor)
            return
        if self.tool == "text" and self.drag_op is not None and self.pressing:
            dx = pos.x() - self.drag_start.x()
            dy = pos.y() - self.drag_start.y()
            r = QRect(self.drag_rect)
            handle = self.drag_handle
            if handle == "move":
                r.translate(dx, dy)
            else:
                r = resize_rect(r, handle, dx, dy)
            r = r.intersected(QRect(0, 0, self.original.width(), self.original.height()))
            if r.width() >= TEXT_MIN_W and r.height() >= TEXT_MIN_H:
                self.drag_op["rect"] = (r.x(), r.y(), r.width(), r.height())
            self.refresh()
            return
        if self.pressing and self.preview:
            if self.preview["type"] in ("pen", "eraser"):
                pts = self.preview["points"]
                if not pts or (abs(pts[-1][0] - pos.x()) + abs(pts[-1][1] - pos.y())) >= 1:
                    pts.append((pos.x(), pos.y()))
            else:
                self.preview["end"] = (pos.x(), pos.y())
            self.refresh()

    def on_release(self, pos, button):
        if self.tool == "stamp":
            if self.stamp_sampling:
                self.stamp_sampling = False
                self.pressing = False
                rect = self.stamp_sample_rect.intersected(
                    QRect(0, 0, self.original.width(), self.original.height()))
                if rect.width() >= 4 and rect.height() >= 4:
                    self.stamp_src = (rect.x(), rect.y(), rect.width(), rect.height())
                    self.stamp_preview_pos = QPoint(pos)
                self.stamp_sample_rect = QRect()
                self.canvas.setCursor(Qt.CrossCursor)
                self.refresh()
                return
            if self.stamp_resize_op is not None:
                self.stamp_resize_op = None
                self.stamp_resize_handle = None
                self.stamp_resize_orig = None
                self.selected_op = None
                self.pressing = False
                self.canvas.setCursor(Qt.CrossCursor)
                self.refresh()
                return
            if self.stamp_drag_op is not None:
                self.stamp_drag_op = None
                self.selected_op = None
                self.pressing = False
                self.canvas.setCursor(Qt.CrossCursor)
                self.refresh()
                return
            return
        if self.tool == "text" and self.drag_op is not None:
            self.drag_op = None
            self.drag_handle = None
            self.pressing = False
            self.canvas.setCursor(Qt.IBeamCursor)
            return
        if not self.pressing or button != Qt.LeftButton:
            return
        self.pressing = False
        self.preview["end"] = (pos.x(), pos.y())
        if self.tool == "ocr":
            # 裁出框选区域做 OCR，不写入标注操作
            sx, sy = self.preview["start"]
            ex, ey = self.preview["end"]
            rect = QRect(QPoint(sx, sy), QPoint(ex, ey)).normalized().intersected(
                QRect(0, 0, self.original.width(), self.original.height()))
            self.preview = None
            self.refresh()
            if rect.width() >= 4 and rect.height() >= 4 and not self.ocr_busy:
                self._start_ocr(self.render().copy(rect))
            return
        self.ops.append(self.preview)
        self.preview = None
        self.refresh()

    def undo(self):
        if self.text_editor is not None:
            self.text_editor.undo()
            return
        if self.ops:
            self.ops.pop()
            self.selected_op = None
            self.refresh()

    def copy(self, close_after=False):
        """复制到剪贴板；close_after=True 时复制完成后自动关闭窗口。"""
        self.commit_text_editor()
        QApplication.clipboard().setPixmap(self.render())
        if close_after:
            self.status_label.setText("已复制到剪贴板，窗口关闭")
            QTimer.singleShot(0, self.close)
        else:
            self.status_label.setText("已复制到剪贴板（窗口保持打开）")

    def save(self):
        self.commit_text_editor()
        folder = screenshot_dir()
        default = os.path.join(folder, "截图_%s.png" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        path, _ = QFileDialog.getSaveFileName(self, "保存截图", default,
                                              "PNG 图片 (*.png);;JPG 图片 (*.jpg);;BMP 图片 (*.bmp)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".png"
        if self.render().save(path):
            self.status_label.setText("已保存：" + path)
        else:
            QMessageBox.warning(self, "保存失败", "无法写入文件：" + path)

    def run_ocr(self):
        """切换到 OCR 工具：在图片上拖框选择区域，松开即识别。"""
        self._set_tool("ocr")

    def _start_ocr(self, pixmap):
        """对框选出的区域调用系统 OCR（主线程，先刷新提示再识别）。"""
        self.ocr_busy = True
        self.status_label.setText("OCR 识别中…")
        QApplication.processEvents()

        def _do():
            try:
                lines, error = recognize_pixmap(pixmap)
                self._on_ocr_done(lines, error)
            except Exception as exc:
                # 任何意外都不能让 busy 标志卡住，否则后续识别全部失效
                self.ocr_busy = False
                self.status_label.setText("OCR 异常：" + str(exc))
                QMessageBox.warning(self, "OCR 异常", str(exc))

        QTimer.singleShot(0, _do)

    def _on_ocr_done(self, lines, error):
        self.ocr_busy = False
        if error:
            # “未识别到文字”是常见情况（框选区域无文字），只提示不弹窗，避免打断连续识别
            self.status_label.setText(error)
            if not error.startswith("未识别到文字"):
                QMessageBox.warning(self, "OCR 识别失败", error)
            return
        self.status_label.setText("OCR 识别完成，共 %d 行" % len(lines))
        OCRResultDialog(lines, self).exec_()

    def keyPressEvent(self, event):
        mods = event.modifiers()
        key = event.key()
        if key == Qt.Key_Escape:
            if self.tool == "stamp" and (self.stamp_src is not None or self.stamp_sampling):
                self._reset_stamp()
                self.refresh()
                return
            if self.text_editor is not None:
                self.commit_text_editor()
            else:
                self.close()
        elif mods & Qt.ControlModifier and key == Qt.Key_Z:
            self.undo()
        elif mods & Qt.ControlModifier and key == Qt.Key_S:
            self.save()
        elif mods & Qt.ControlModifier and mods & Qt.ShiftModifier and key == Qt.Key_C:
            self.copy(True)   # 复制并关闭
        elif mods & Qt.ControlModifier and key == Qt.Key_C:
            self.copy(False)  # 只复制，窗口不关闭
        elif mods & Qt.ControlModifier and mods & Qt.ShiftModifier and key == Qt.Key_O:
            self.run_ocr()
        elif key == Qt.Key_1:
            self._set_tool("text")
        elif key == Qt.Key_2:
            self._set_tool("line")
        elif key == Qt.Key_3:
            self._set_tool("rect")
        elif key == Qt.Key_4:
            self._set_tool("ellipse")
        elif key == Qt.Key_5:
            self._set_tool("arrow")
        elif key == Qt.Key_6:
            self._set_tool("mosaic")
        elif key == Qt.Key_7:
            self._set_tool("stamp")
        elif key == Qt.Key_8:
            self._set_tool("pen")
        elif key == Qt.Key_9:
            self._set_tool("eraser")
        elif key == Qt.Key_0:
            self._set_tool("ocr")
        else:
            super().keyPressEvent(event)

    def _set_tool(self, key):
        self.commit_text_editor()
        self.selected_op = None
        self._reset_stamp()
        self.tool = key
        for btn in self.group.buttons():
            btn.setChecked(btn.property("tool") == key)
        self.canvas.setCursor(Qt.IBeamCursor if key == "text" else Qt.CrossCursor)
        self.status_label.setText(TOOL_HINTS[key] + "  |  " + SHORTCUTS)
        # 记住本次工具，下次打开标注窗口直接进入该工具
        s = QSettings(settings_file(), QSettings.IniFormat)
        s.setValue("editor/last_tool", key)
        s.sync()

    def closeEvent(self, event):
        self.commit_text_editor()
        self.closed.emit()
        # 主动断开整图引用：关闭后 original/preview/canvas 位图不再需要，
        # 留着等 GC 会让每次截图都白占几 MB 直到下次截图才回收
        self.original = QPixmap()
        self.preview = None
        self.ops = []
        self.stamp_src = None
        self.text_editor = None
        self.selected_op = None
        super().closeEvent(event)


# ---------------------------------------------------------------- 主程序
def screenshot_dir():
    folder = os.path.join(QStandardPaths.writableLocation(QStandardPaths.PicturesLocation), APP_NAME)
    os.makedirs(folder, exist_ok=True)
    return folder


class TrayApp(QObject):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.icon = make_app_icon()
        app.setWindowIcon(self.icon)

        self.overlay = None
        self.editor = None
        self.long = None
        self.long_bar = None
        self.long_save_pending = False
        self.capture_mode = "editor"
        self.hotkey_label = None
        self.clip_label = ""
        self.long_label = ""
        self.f1_ok = False
        self.worker = None
        self.thread = None

        self.tray = QSystemTrayIcon(self.icon, app)
        self.tray.setToolTip(APP_NAME + "  |  初始化中...")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.setContextMenu(self._build_menu())
        # 双击运行时静默开启开机自启（不弹窗、不提示）
        self._ensure_autostart()
        self.autostart.setChecked(self._is_autostart())
        self.tray.show()

        # 空闲时定期回收工作集：常驻内存因此长期稳定在低位
        self.mem_timer = QTimer(self)
        self.mem_timer.setInterval(6000)
        self.mem_timer.timeout.connect(self._idle_trim)
        self.mem_timer.start()

        if sys.platform == "win32":
            self.worker = HotKeyWorker()
            self.thread = QThread(self)
            self.worker.moveToThread(self.thread)
            self.thread.started.connect(self.worker.run)
            self.worker.triggered.connect(lambda: self.start_capture("editor"))
            self.worker.editor_triggered.connect(lambda: self.start_capture("editor"))
            self.worker.clipboard_triggered.connect(lambda: self.start_capture("clipboard"))
            self.worker.long_triggered.connect(self.start_long_capture)
            self.worker.activate_requested.connect(self._on_activate_requested)
            self.worker.status.connect(self._on_hotkey_status)
            self.thread.start()

    def _on_hotkey_status(self, states):
        self.hotkey_label = states.get("editor") or None
        self.clip_label = states.get("clip", "")
        self.long_label = states.get("long", "")
        self.f1_ok = states.get("f1", False)
        editor_key = self.hotkey_label or "托盘"
        clip_text = self.clip_label or "未生效（请到快捷键设置更换）"
        long_text = self.long_label or "仅托盘菜单"
        self.tray.setToolTip(
            "%s  |  截图编辑: %s / F1%s  |  截图到剪贴板: %s  |  长截图: %s"
            % (APP_NAME, editor_key, "" if self.f1_ok else "(占用)", clip_text, long_text)
        )
        self.act_capture.setText("截图进编辑  " + editor_key)
        self.act_f1.setText("截图进编辑  F1" + ("" if self.f1_ok else "（被占用）"))
        self.act_clip.setText("截图到剪贴板  " + clip_text)
        self.act_long.setText("长截图（滚动拼接）  " + long_text)

    def _build_menu(self):
        menu = QMenu()
        # 长截图放在菜单最上方并配专属图标，作为最醒目的入口
        self.act_long = QAction(make_icon("longshot", 22, "#166534", "#FFFFFF"),
                                "长截图（滚动拼接）", menu)
        self.act_long.triggered.connect(self._on_long_menu)
        f = self.act_long.font()
        f.setBold(True)
        self.act_long.setFont(f)
        menu.addAction(self.act_long)
        menu.addSeparator()
        self.act_capture = QAction("截图进编辑", menu)
        self.act_capture.triggered.connect(lambda: self.start_capture("editor"))
        menu.addAction(self.act_capture)
        self.act_f1 = QAction("截图进编辑  F1", menu)
        self.act_f1.triggered.connect(lambda: self.start_capture("editor"))
        menu.addAction(self.act_f1)
        self.act_clip = QAction("截图到剪贴板", menu)
        self.act_clip.triggered.connect(lambda: self.start_capture("clipboard"))
        menu.addAction(self.act_clip)
        self.act_settings = QAction("快捷键设置...", menu)
        self.act_settings.triggered.connect(self._open_settings)
        menu.addAction(self.act_settings)
        act_folder = QAction("打开截图文件夹", menu)
        act_folder.triggered.connect(self._open_folder)
        menu.addAction(act_folder)
        self.autostart = QAction("开机自动启动", menu)
        self.autostart.setCheckable(True)
        self.autostart.setChecked(self._is_autostart())
        self.autostart.triggered.connect(self._toggle_autostart)
        menu.addAction(self.autostart)
        menu.addSeparator()
        act_about = QAction("关于", menu)
        act_about.triggered.connect(self._about)
        menu.addAction(act_about)
        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(self.quit)
        menu.addAction(act_quit)
        return menu

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.start_capture()
        elif reason == QSystemTrayIcon.Trigger:
            self.tray.contextMenu().popup(QCursor.pos())

    def _on_activate_requested(self):
        """第二个进程被重复启动时：提示已在运行，并把托盘菜单弹出来供直接使用。"""
        try:
            self.tray.showMessage(
                APP_NAME, "QuickSnap 已在运行，已为你打开托盘菜单。",
                QSystemTrayIcon.Information, 2000)
        except Exception:
            pass
        menu = self.tray.contextMenu()
        if menu is not None:
            menu.popup(QCursor.pos())

    def start_capture(self, mode="editor"):
        if self.overlay is not None:
            return
        self.capture_mode = mode
        if self.editor is not None:
            self.editor.close()
            self.editor = None
        self.overlay = CaptureOverlay()
        self.overlay.captured.connect(self._on_captured)
        self.overlay.closed.connect(self._on_overlay_closed)
        self.overlay.show()
        self.overlay.raise_()
        self.overlay.activateWindow()

    def _on_overlay_closed(self):
        self.overlay = None

    def _on_captured(self, pixmap):
        self._on_overlay_closed()
        if self.capture_mode == "clipboard":
            QApplication.clipboard().setPixmap(pixmap)
            return
        self._open_editor(pixmap)

    def _open_editor(self, pixmap):
        """统一创建标注窗口，并在关闭时立刻断引用、回收内存。"""
        if pixmap is None or pixmap.isNull():
            return
        self.editor = EditorWindow(pixmap, self.icon)
        self.editor.closed.connect(self._on_editor_closed)
        self.editor.show()
        self.editor.raise_()
        self.editor.activateWindow()

    def _on_editor_closed(self):
        self.editor = None
        release_memory()

    def _idle_trim(self):
        """定期压低工作集。

        只在「取景 / 长截图采集」进行时跳过——那是连续抓帧阶段，换页会掉帧；
        标注窗口打开着也照常回收，靠系统按需换入，不影响绘制手感。
        """
        if self.overlay is not None or self.long is not None:
            return
        trim_working_set()

    def start_long_capture(self):
        """长截图：全屏取景 → 手动滚动采集 → 停止后进入编辑页。"""
        if self.overlay is not None or self.long is not None:
            return
        self.capture_mode = "long"
        if self.editor is not None:
            self.editor.close()
            self.editor = None
        self.overlay = LongSelectOverlay()
        self.overlay.confirmed.connect(self._on_long_region)
        self.overlay.closed.connect(self._on_overlay_closed)
        self.overlay.show()
        self.overlay.raise_()
        self.overlay.activateWindow()

    def _on_long_menu(self):
        """托盘「长截图」：空闲时开始取景，采集途中再点则停止并进入编辑。

        控制条被隐藏（与取景区域重叠）时，这里是唯一的停止入口。
        """
        if self.long is not None:
            self.long_save_pending = False
            self.long.stop()
            return
        self.start_long_capture()

    def _on_long_region(self, rect):
        if self.overlay is not None:
            self.overlay.close()
            self.overlay = None  # 取景浮层已自行隐藏
        self.long_save_pending = False
        self.long = LongCapture(rect)
        self.long.finished.connect(self._on_long_done)
        self.long.failed.connect(self._on_long_failed)
        self.long.cancelled.connect(self._on_long_cancelled)
        self.long.progress.connect(self._on_long_progress)
        self.long.occluder_moved.connect(self._on_long_bar_hidden)

        # 悬浮控制条：随时可停止并编辑 / 直接保存 / 取消
        self.long_bar = LongCaptureBar()
        self.long_bar.stop_edit_requested.connect(self._long_stop_edit)
        self.long_bar.stop_save_requested.connect(self._long_stop_save)
        self.long_bar.cancel_requested.connect(self._long_cancel)
        self.long_bar.move_beside(rect)
        self.long_bar.show()
        self.long_bar.raise_()
        self.long.set_occluder(self.long_bar)
        self.long.start()

    def _on_long_progress(self, height):
        self.tray.setToolTip("%s  |  长截图采集中… 已拼接 %d 像素" % (APP_NAME, height))
        if self.long_bar is not None:
            self.long_bar.set_progress(height)

    def _on_long_bar_hidden(self):
        """控制条挡住了取景区域时会被隐藏，提示改用托盘菜单停止。"""
        self.tray.showMessage(
            APP_NAME,
            "悬浮控制条挡住了取景区域，已自动隐藏以免进入长图。\n"
            "滚动完成后：右键托盘图标 →「长截图」即可停止并进入编辑。",
            QSystemTrayIcon.Information, 5000)

    def _long_stop_save(self):
        """停止并直接保存到截图文件夹。"""
        self.long_save_pending = True
        if self.long is not None:
            self.long.stop()

    def _long_stop_edit(self):
        """停止并进入标注编辑窗口。"""
        self.long_save_pending = False
        if self.long is not None:
            self.long.stop()

    def _long_cancel(self):
        self.long_save_pending = False
        if self.long is not None:
            self.long.cancel()

    def _hide_long_bar(self):
        if self.long_bar is not None:
            self.long_bar.hide()
            self.long_bar.deleteLater()
            self.long_bar = None

    def _on_long_done(self, pixmap):
        truncated = bool(self.long is not None and self.long.truncated)
        self.long = None
        self._hide_long_bar()
        self.tray.setToolTip(APP_NAME)
        if pixmap is None or pixmap.isNull():
            return
        if truncated:
            self.tray.showMessage(
                APP_NAME, "已达到长图高度上限，已停止采集并交付当前内容",
                QSystemTrayIcon.Information, 4000)
        if self.long_save_pending:
            self.long_save_pending = False
            path = os.path.join(
                screenshot_dir(),
                "长截图_%s.png" % datetime.now().strftime("%Y%m%d_%H%M%S"))
            if pixmap.save(path, "PNG"):
                self.tray.showMessage(APP_NAME, "长图已保存：\n" + path,
                                      QSystemTrayIcon.Information, 4000)
            else:
                QMessageBox.warning(None, "保存失败", "无法写入文件：\n" + path)
            return
        self._open_editor(pixmap)

    def _on_long_cancelled(self):
        self.long = None
        self.long_save_pending = False
        self._hide_long_bar()
        self.tray.setToolTip(APP_NAME)

    def _on_long_failed(self, msg):
        self.long = None
        self._hide_long_bar()
        self.tray.setToolTip(APP_NAME)
        QMessageBox.warning(None, "长截图失败", msg)

    def _open_settings(self):
        cmods, cvk = load_clip_hotkey()
        lmods, lvk = load_long_hotkey()
        dlg = HotkeySettingsDialog(cmods, cvk, lmods, lvk)
        if dlg.exec_() != QDialog.Accepted:
            return
        nc_mods, nc_vk = dlg.clip_mods(), dlg.clip_vk()
        nl_mods, nl_vk = dlg.long_mods(), dlg.long_vk()
        save_clip_hotkey(nc_mods, nc_vk)
        save_long_hotkey(nl_mods, nl_vk)
        if self.worker is not None:
            u = ctypes.windll.user32
            u.PostMessageW(self.worker.hwnd, WM_APP_REBIND, int(nc_mods), int(nc_vk))
            u.PostMessageW(self.worker.hwnd, WM_APP_REBIND_LONG, int(nl_mods), int(nl_vk))

    def _open_folder(self):
        folder = screenshot_dir()
        try:
            os.startfile(folder)
        except Exception:
            QMessageBox.information(None, APP_NAME, folder)

    @staticmethod
    def _run_key():
        if getattr(sys, "frozen", False):
            return '"%s"' % sys.executable
        return '"%s" "%s"' % (sys.executable, os.path.abspath(sys.argv[0]))

    @staticmethod
    def _autostart_value():
        """返回注册表 Run 键中 QuickSnap 的启动命令，未设置返回 None。"""
        if sys.platform != "win32":
            return None
        import winreg
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Run")
            value, _ = winreg.QueryValueEx(key, APP_NAME)
            winreg.CloseKey(key)
            return value
        except Exception:
            return None

    @staticmethod
    def _is_autostart():
        return TrayApp._autostart_value() is not None

    def _set_autostart(self, enabled):
        """写入/删除开机自启项。"""
        if sys.platform != "win32":
            return
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Run",
                             0, winreg.KEY_SET_VALUE)
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, self._run_key())
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)

    def _ensure_autostart(self):
        """双击运行时静默开启自启：仅打包版生效，用户主动关闭后不再强行开启。

        同时纠正旧路径（exe 移动/重新打包后），全程无弹窗、无提示。
        """
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return
        s = QSettings(settings_file(), QSettings.IniFormat)
        if s.value("autostart/disabled_by_user", False, type=bool):
            return
        desired = self._run_key()
        if self._autostart_value() != desired:
            try:
                self._set_autostart(True)
            except Exception:
                pass

    def _toggle_autostart(self, checked):
        if sys.platform != "win32":
            return
        self._set_autostart(checked)
        # 记住用户主动选择，避免下次双击运行又强行开启
        s = QSettings(settings_file(), QSettings.IniFormat)
        s.setValue("autostart/disabled_by_user", not checked)
        s.sync()

    def _about(self):
        QMessageBox.information(
            None, "关于 " + APP_NAME,
            "QuickSnap 轻量截图工具\n\n"
            "截图进编辑：%s / F1%s\n"
            "长截图（滚动拼接）：%s\n"
            "截图到剪贴板：%s（可在托盘菜单「快捷键设置」中修改）\n"
            "默认已静默开启开机自启，可在托盘菜单关闭。\n"
            "标注窗口支持文字、直线、箭头、矩形、椭圆、马赛克、图章、画笔、橡皮擦、OCR。\n"
            "关闭窗口后程序静默驻留右下角托盘，右键退出才是真正退出。"
            % (self.hotkey_label or "托盘图标",
               "" if self.f1_ok else "（被占用）",
               self.long_label or "托盘菜单",
               self.clip_label or "未生效")
        )

    def quit(self):
        if self.long is not None:
            try:
                self.long.cancel()
            except Exception:
                pass
        self._hide_long_bar()
        if self.worker is not None:
            try:
                self.worker.stop()
                self.thread.quit()
                self.thread.wait(2000)
            except Exception:
                pass
        self.tray.hide()
        self.app.quit()


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    # 单实例：每台设备只允许一个进程；重复启动只唤醒已有实例，然后自己退出
    if not acquire_single_instance():
        for _ in range(15):
            if notify_running_instance():
                break
            time.sleep(0.12)          # 老实例可能还在初始化，稍等再找一次
        return
    tray_app = TrayApp(app)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
