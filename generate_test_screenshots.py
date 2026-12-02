# -*- coding: utf-8 -*-
"""QuickSnap 功能测试截图生成器：逐个模拟 10 个工具 + 颜色/撤销/保存/复制。"""
import os
import sys
import math

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from PyQt5.QtWidgets import QApplication
from PyQt5.QtGui import (QPixmap, QPainter, QColor, QFont, QPen,
                         QLinearGradient)
from PyQt5.QtCore import Qt, QRect
import screenshot_tool as st

OUT = os.path.join(BASE, "test_screenshots")
os.makedirs(OUT, exist_ok=True)

app = QApplication([])

RED, BLUE, GREEN = "#EF4444", "#2563EB", "#16A34A"
# 使用本机可用的中文字体（offscreen 下无字体，改用 Windows 原生平台）
CN_FONT = "Microsoft YaHei UI"


def make_sample():
    """生成一张带表格/中文文字的模拟截图，便于展示标注与 OCR 效果。"""
    W, H = 760, 480
    pm = QPixmap(W, H)
    pm.fill(QColor("#F7FAFC"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    g = QLinearGradient(0, 0, W, 0)
    g.setColorAt(0, QColor("#1E40AF"))
    g.setColorAt(1, QColor("#3B82F6"))
    p.fillRect(QRect(0, 0, W, 46), g)
    p.setPen(QColor("white"))
    p.setFont(QFont(CN_FONT, 15, QFont.Bold))
    p.drawText(QRect(18, 0, 500, 46), Qt.AlignVCenter, "2026 年 Q1 销售数据报表")
    p.setFont(QFont(CN_FONT, 10))
    p.drawText(QRect(W - 230, 0, 210, 46), Qt.AlignRight | Qt.AlignVCenter, "内部资料 · 请勿外传")

    cards = [("总销售额", "¥ 1,284,500", BLUE),
             ("同比增长", "24.6%", GREEN),
             ("订单数量", "3,842", RED)]
    for i, (t, v, c) in enumerate(cards):
        x = 24 + i * 240
        p.fillRect(QRect(x, 66, 220, 96), QColor("white"))
        p.setPen(QColor("#CBD5E1"))
        p.drawRect(QRect(x, 66, 220, 96))
        p.fillRect(QRect(x, 66, 220, 4), QColor(c))
        p.setPen(QColor("#64748B"))
        p.setFont(QFont(CN_FONT, 11))
        p.drawText(QRect(x + 14, 78, 192, 26), Qt.AlignVCenter, t)
        p.setPen(QColor(c))
        p.setFont(QFont(CN_FONT, 20, QFont.Bold))
        p.drawText(QRect(x + 14, 104, 192, 44), Qt.AlignVCenter, v)

    p.setPen(QColor("white"))
    p.fillRect(QRect(24, 180, 712, 28), QColor("#334155"))
    p.setFont(QFont(CN_FONT, 11, QFont.Bold))
    p.drawText(QRect(36, 180, 200, 28), Qt.AlignVCenter, "区域")
    p.drawText(QRect(300, 180, 200, 28), Qt.AlignVCenter, "销售额")
    p.drawText(QRect(540, 180, 180, 28), Qt.AlignVCenter, "完成率")
    rows = [("华东大区", "¥ 512,300", "112%"),
            ("华南大区", "¥ 386,700", "98%"),
            ("华北大区", "¥ 275,400", "86%"),
            ("西南大区", "¥ 110,100", "73%")]
    p.setFont(QFont(CN_FONT, 11))
    for i, row in enumerate(rows):
        y = 208 + i * 34
        p.fillRect(QRect(24, y, 712, 34), QColor("white") if i % 2 == 0 else QColor("#F1F5F9"))
        p.setPen(QColor("#475569"))
        p.drawText(QRect(36, y, 250, 34), Qt.AlignVCenter, row[0])
        p.drawText(QRect(300, y, 200, 34), Qt.AlignVCenter, row[1])
        p.drawText(QRect(540, y, 180, 34), Qt.AlignVCenter, row[2])

    p.setPen(QColor("#1E293B"))
    p.setFont(QFont(CN_FONT, 14, QFont.Bold))
    p.drawText(QRect(24, 356, 700, 34), Qt.AlignVCenter, "备注：本月业绩创历史新高")
    p.setPen(QColor("#64748B"))
    p.setFont(QFont(CN_FONT, 11))
    p.drawText(QRect(24, 388, 700, 28), Qt.AlignVCenter, "请各部门于 4 月 5 日前提交季度总结报告。")
    p.drawText(QRect(24, 418, 700, 28), Qt.AlignVCenter, "联系人：张经理    电话：138-0000-8888")
    p.end()
    return pm


SAMPLE = make_sample()


def new_window(tool, ops=None, color=None, width=None):
    win = st.EditorWindow(SAMPLE, st.make_app_icon())
    if color:
        win.color = QColor(color)
        win._update_color_btn()
    if width:
        win.pen_width = width
        win.width_spin.setValue(width)
    win._set_tool(tool)
    win.ops = list(ops or [])
    win.refresh()
    win.resize(SAMPLE.width() + 40, SAMPLE.height() + 160)
    win.show()
    app.processEvents()
    return win


def save_shot(win, filename):
    path = os.path.join(OUT, filename)
    win.grab().save(path)
    win.close()
    app.processEvents()
    print("  [OK]", filename)


def line(a, b, c=RED, w=3):
    return {"type": "line", "start": a, "end": b, "color": QColor(c), "width": w}


def rect(a, b, c=RED, w=3):
    return {"type": "rect", "start": a, "end": b, "color": QColor(c), "width": w}


print("生成测试截图 ...")

# 1 文字：提交后的纯文字标注（无白底残留）
html = ('<p style="margin:0;"><span style="font-family:Microsoft YaHei UI;'
        'font-size:20pt;color:%s;">业绩创新高！</span></p>' % RED)
win = new_window("text", [{"type": "text", "rect": (440, 352, 230, 46), "html": html}])
save_shot(win, "01_文字.png")

# 2 直线
win = new_window("line", [line((40, 158), (716, 158))])
save_shot(win, "02_直线.png")

# 3 箭头（指向"总销售额"卡片）
win = new_window("arrow", [{"type": "arrow", "start": (120, 320), "end": (120, 168),
                            "color": QColor(RED), "width": 3}])
save_shot(win, "03_箭头.png")

# 4 矩形框（框住华东大区行）
win = new_window("rect", [rect((26, 204), (734, 242))])
save_shot(win, "04_矩形.png")

# 5 椭圆框（圈住销售额数值）
win = new_window("ellipse", [{"type": "ellipse", "start": (272, 204), "end": (520, 242),
                              "color": QColor(RED), "width": 3}])
save_shot(win, "05_椭圆.png")

# 6 马赛克（打码电话号码）
win = new_window("mosaic", [{"type": "mosaic", "start": (120, 415), "end": (330, 445),
                             "block": 14}], width=14)
save_shot(win, "06_马赛克.png")

# 7 图章（把"备注"文字块克隆到右下方）
win = new_window("stamp", [{"type": "stamp", "src": (24, 356, 300, 34),
                            "pos": (410, 418), "size": (300, 34)}])
save_shot(win, "07_图章.png")

# 8 画笔（自由曲线）
pts = [(x, 300 + int(18 * math.sin(x / 32.0))) for x in range(50, 560, 6)]
win = new_window("pen", [{"type": "pen", "color": QColor(RED), "width": 4, "points": pts}])
save_shot(win, "08_画笔.png")

# 9 橡皮擦（擦掉一条粗线中段，露出原图）
eraser_ops = [line((40, 300), (716, 300), RED, 10),
              {"type": "eraser", "radius": 20,
               "points": [(280, 300), (310, 300), (340, 300), (370, 300), (400, 300)]}]
win = new_window("eraser", eraser_ops, width=10)
save_shot(win, "09_橡皮擦.png")

# 10 OCR：展示工具选中 + 区域框选状态（不触发弹窗）
win = new_window("ocr")
win.preview = {"type": "rect", "start": (24, 352), "end": (430, 446),
               "color": QColor(RED), "width": 2}
win.status_label.setText("OCR 识别：已框选区域，松开鼠标即离线识别（0 或 Ctrl+Shift+O 切换）")
win.refresh()
app.processEvents()
save_shot(win, "10_OCR识别.png")

# 11 更换颜色：颜色按钮图标变蓝 + 三种颜色标注
color_ops = [rect((30, 206), (250, 250), BLUE),
             rect((270, 206), (490, 250), GREEN),
             rect((510, 206), (730, 250), RED)]
win = new_window("rect", color_ops, color=BLUE)
win.status_label.setText("标注颜色：#2563EB（点击调色板按钮更换） · 当前已切换为蓝色")
save_shot(win, "11_更换颜色.png")

# 12 撤销：前 / 后对比
undo_ops = [line((40, 150), (716, 150), RED),
            rect((26, 204), (734, 242), GREEN),
            {"type": "ellipse", "start": (272, 204), "end": (520, 242),
             "color": QColor(BLUE), "width": 3}]
win = new_window("line", undo_ops)
win.status_label.setText("撤销测试 · 撤销前：画布上共有 3 个标注")
save_shot(win, "12_撤销_前.png")

win = new_window("line", undo_ops)
win.undo()  # 真实执行一次撤销，弹出最后一个椭圆
win.status_label.setText("撤销测试 · 按 Ctrl+Z 或点【撤销】后：剩余 2 个标注（椭圆已移除）")
save_shot(win, "12_撤销_后.png")

# 13 保存：真实保存一张标注图，并展示状态栏提示
win = new_window("rect", [rect((26, 204), (734, 350), RED)])
saved_file = os.path.join(OUT, "13_保存的实际文件.png")
win.render().save(saved_file)
win.status_label.setText("已保存：" + saved_file)
save_shot(win, "13_保存.png")

# 14 复制：真实写入剪贴板，并展示状态栏提示
win = new_window("arrow", [{"type": "arrow", "start": (120, 330), "end": (120, 168),
                            "color": QColor(RED), "width": 3}])
win.copy()
has_img = QApplication.clipboard().mimeData().hasImage()
win.status_label.setText("已复制到剪贴板（剪贴板含图片：%s），可直接 Ctrl+V 粘贴" %
                         ("是" if has_img else "否"))
save_shot(win, "14_复制.png")

# 恢复用户上次的工具设置
s = st.QSettings(st.settings_file(), st.QSettings.IniFormat)
s.setValue("editor/last_tool", "ocr")
s.sync()


def contact_sheet():
    names = ["01_文字.png", "02_直线.png", "03_箭头.png", "04_矩形.png",
             "05_椭圆.png", "06_马赛克.png", "07_图章.png", "08_画笔.png",
             "09_橡皮擦.png", "10_OCR识别.png", "11_更换颜色.png",
             "12_撤销_前.png", "12_撤销_后.png", "13_保存.png", "14_复制.png"]
    cols, tw = 2, 420
    th = int(tw * 640 / 800)
    pad, bar = 14, 30
    rows = (len(names) + cols - 1) // cols
    W = cols * tw + (cols + 1) * pad
    H = rows * (th + bar) + (rows + 1) * pad
    sheet = QPixmap(W, H)
    sheet.fill(QColor("#EEF2F7"))
    p = QPainter(sheet)
    p.setRenderHint(QPainter.Antialiasing)
    for i, n in enumerate(names):
        r, c = divmod(i, cols)
        x = pad + c * (tw + pad)
        y = pad + r * (th + bar + pad)
        p.fillRect(QRect(x, y, tw, bar), QColor("#2563EB"))
        p.setPen(QColor("white"))
        p.setFont(QFont(CN_FONT, 12, QFont.Bold))
        p.drawText(QRect(x + 8, y, tw - 16, bar), Qt.AlignVCenter,
                   n.rsplit(".", 1)[0])
        pm = QPixmap(os.path.join(OUT, n)).scaled(
            tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        p.drawPixmap(x, y + bar, pm)
    p.end()
    sheet.save(os.path.join(OUT, "00_功能测试总览.png"))
    print("  [OK] 00_功能测试总览.png")


contact_sheet()
print("完成，输出目录：", OUT)
