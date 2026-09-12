# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None
# Windows resolves system DLLs before PATH. Match that order during dependency
# analysis so an unrelated toolchain's icuuc.dll cannot shadow the Windows ICU
# ABI used by current Qt wheels. PyInstaller excludes the resolved system DLL.
if sys.platform == 'win32':
    _system32 = Path(os.environ['SystemRoot']) / 'System32'
    os.environ['PATH'] = str(_system32) + os.pathsep + os.environ.get('PATH', '')

a_bilibili_hiddenimports = collect_submodules('bilibili_api.clients')
_pyside_dir = Path(__import__('PySide6').__file__).parent
_runtime_dlls = [(str(_pyside_dir / name), 'PySide6') for name in (
    'msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll',
    'vcruntime140.dll', 'vcruntime140_1.dll', 'concrt140.dll')
    if (_pyside_dir / name).exists()]

# 保留控件、OpenGL 嵌入以及社区 UI 库必需的 QtSvg / QtXml。
pyqt_exc = [
    # Optional scientific/UI stacks pulled by third-party hooks but unused by DD Monitor.
    'torch', 'torchvision', 'torchaudio', 'matplotlib', 'pandas', 'pytest',
    'PySide6.Qt3DAnimation',
    'PySide6.Qt3DCore',
    'PySide6.Qt3DExtras',
    'PySide6.Qt3DInput',
    'PySide6.Qt3DLogic',
    'PySide6.Qt3DRender',
    'PySide6.QAxContainer',
    'PySide6.QtBluetooth',
    'PySide6.QtCharts',
    'PySide6.QtDataVisualization',
    'PySide6.QtDBus',
    'PySide6.QtDesigner',
    'PySide6.QtGraphs',
    'PySide6.QtHelp',
    'PySide6.QtLocation',
    'PySide6.QtMultimedia',
    'PySide6.QtMultimediaWidgets',
    'PySide6.QtNetwork',
    'PySide6.QtNetworkAuth',
    'PySide6.QtNfc',
    'PySide6.QtOpenGL',
    'PySide6.QtPdf',
    'PySide6.QtPdfWidgets',
    'PySide6.QtPositioning',
    'PySide6.QtPrintSupport',
    'PySide6.QtQml',
    'PySide6.QtQuick',
    'PySide6.QtQuick3D',
    'PySide6.QtQuickWidgets',
    'PySide6.QtRemoteObjects',
    'PySide6.QtSensors',
    'PySide6.QtSerialPort',
    'PySide6.QtSql',
    'PySide6.QtSvgWidgets',
    'PySide6.QtTest',
    'PySide6.QtTextToSpeech',
    'PySide6.QtWebChannel',
    'PySide6.QtWebEngineCore',
    'PySide6.QtWebEngineQuick',
    'PySide6.QtWebEngineWidgets',
    'PySide6.QtWebSockets',
    'PySide6.QtWinExtras',
    'PySide6.QtXmlPatterns'
]


a = Analysis(['DD监控室.py'],
             pathex=[],
             binaries=_runtime_dlls,
             datas=[
                ('resources/splash.jpg', 'resources'),
                ('resources/vtb.csv', 'resources'),
            ],
             hiddenimports=a_bilibili_hiddenimports,
             hookspath=[],
             runtime_hooks=[],
             excludes=pyqt_exc,
             win_no_prefer_redirects=False,
             win_private_assemblies=False,
             cipher=block_cipher,
             noarchive=False)
pyz = PYZ(a.pure,
          a.zipped_data,
          cipher=block_cipher)
exe = EXE(pyz,
          a.scripts,
          [],
          exclude_binaries=True,
          name='DDMonitor',
          debug=False,
          bootloader_ignore_signals=False,
          strip=False,
          upx=False,
          icon='favicon.ico' if sys.platform == 'win32' else None,
          console=bool(os.environ.get('DDMONITOR_BUILD_CONSOLE')))
coll = COLLECT(exe,
               a.binaries,
               a.zipfiles,
               a.datas,
               strip=False,
               upx=False,
               upx_exclude=[],
               name='DDMonitor')

if sys.platform == 'darwin':
    app = BUNDLE(coll,
                 name='DDMonitor.app',
                 icon='favicon.ico',
                 bundle_identifier='com.github.zhimingshenjun.ddmonitor',
                 info_plist={'NSPrincipalClass': 'NSApplication',
                             'CFBundleName': 'DDMonitor'})
