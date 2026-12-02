# -*- mode: python ; coding: utf-8 -*-
"""QuickSnap 打包配置：只保留纯 2D 绘制 + Windows 系统 OCR 所需模块，剔除无用依赖。"""

from PyInstaller.utils.hooks import collect_submodules

# 程序只用到 QWidget/QPainter/QPixmap，用不到 QML/Quick/WebEngine/网络/OpenGL 软件渲染。
DROP_SUBSTR = (
    "opengl32sw.dll", "d3dcompiler_47.dll", "libGLESv2.dll", "libEGL.dll",
    "Qt5Quick.dll", "Qt5Qml.dll", "Qt5QmlModels.dll", "Qt5QmlWorkerScript.dll",
    "Qt5WebSockets.dll", "Qt5DBus.dll", "Qt5Network.dll",
    "libcrypto-3-x64.dll", "libssl-3-x64.dll",
    "Qt5Svg.dll", "qsvg.dll", "qsvgicon.dll", "qwebgl.dll",
    "Qt5Test.dll", "Qt5Sql.dll", "Qt5Multimedia.dll", "Qt5Bluetooth.dll",
    "Qt5Positioning.dll", "Qt5Nfc.dll", "Qt5Sensors.dll", "Qt5SerialPort.dll",
)
DROP_TRANSLATIONS = "translations\\"

# Windows 系统 OCR 仅需轻量 winrt 绑定，无需任何模型/推理引擎。
ocr_hidden = []
for mod in ("winrt.windows.media.ocr", "winrt.windows.graphics.imaging",
            "winrt.windows.storage.streams"):
    ocr_hidden += collect_submodules(mod)

a = Analysis(
    ['screenshot_tool.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=ocr_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PyQt5.QtWebEngineWidgets', 'PyQt5.QtWebEngineCore', 'PyQt5.QtWebEngine',
        'PyQt5.QtQml', 'PyQt5.QtQuick', 'PyQt5.QtQuickWidgets',
        'PyQt5.QtNetwork', 'PyQt5.QtSql', 'PyQt5.QtTest',
        'PyQt5.QtMultimedia', 'PyQt5.QtMultimediaWidgets',
        'PyQt5.QtSvg', 'PyQt5.QtDBus', 'PyQt5.QtBluetooth',
        'PyQt5.QtPositioning', 'PyQt5.QtNfc', 'PyQt5.QtSensors',
        'PyQt5.QtSerialPort', 'PyQt5.QtWebKit', 'PyQt5.QtWebKitWidgets',
        # OCR 重依赖全部排除（改用系统 OCR）
        'rapidocr', 'onnxruntime', 'cv2', 'numpy', 'pandas',
        'torch', 'tensorflow', 'paddle', 'PIL',
        'tkinter', 'unittest', 'pydoc', 'doctest',
    ],
    noarchive=False,
    optimize=0,
)
a.binaries = [
    b for b in a.binaries
    if DROP_TRANSLATIONS.lower() not in b[0].lower()
    and not any(s.lower() in b[0].lower() for s in DROP_SUBSTR)
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='QuickSnap',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.ico'],
)
