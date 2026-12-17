# -*- mode: python ; coding: utf-8 -*-
"""
星布谷地 · 乐坊 — PyInstaller 打包配置文件
用法:
  直接双击 build_exe.bat
  或手动执行: .venv\Scripts\pyinstaller.exe --noconfirm starvalley_music.spec
可选环境变量:
  SET BUILD_ONEFILE=1     打成单文件 exe (体积更集中，启动略慢 1~2 秒)
  SET BUILD_UAC_ADMIN=0   关闭默认管理员 UAC 提权 (默认开启以便稳定向游戏发送按键)
"""
import os
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

block_cipher = None

onefile = os.environ.get('BUILD_ONEFILE', '0') == '1'
uac_admin = os.environ.get('BUILD_UAC_ADMIN', '1') != '0'
icon_path = os.path.join('web', 'assets', 'logo.ico')
app_icon = icon_path if os.path.isfile(icon_path) else None

datas = [
    ('web', 'web'),
]
if os.path.isdir('models'):
    datas.append(('models', 'models'))
binaries = []
hiddenimports = [
    'midi2game',
    'bottle',
    'clr',
    'pythonnet',
    'clr_loader',
    'numpy',
    'onnxruntime',
    'webview.platforms.winforms',
    'webview.platforms.edgechromium',
]

for pkg in ('webview', 'pythonnet', 'clr_loader', 'onnxruntime'):
    datas += collect_data_files(pkg)
    binaries += collect_dynamic_libs(pkg)
    if pkg != 'onnxruntime':
        hiddenimports += collect_submodules(pkg)

a = Analysis(
    ['app.py'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'unittest', 'pydoc', 'doctest',
        'PySide6', 'PyQt5', 'PyQt6', 'torch', 'PIL', 'matplotlib',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

if onefile:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name='星布谷地乐坊',
        icon=app_icon,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        uac_admin=uac_admin,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='星布谷地乐坊',
        icon=app_icon,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        uac_admin=uac_admin,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        name='星布谷地乐坊',
    )
