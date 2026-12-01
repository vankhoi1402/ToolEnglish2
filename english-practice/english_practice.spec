# -*- mode: python ; coding: utf-8 -*-
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# ---------- Thu thập data + submodule của edge_tts ----------
edge_tts_datas = collect_data_files('edge_tts')
edge_tts_hiddenimports = collect_submodules('edge_tts')

# ---------- Thu thập submodule pygame ----------
pygame_hiddenimports = collect_submodules('pygame')

# ---------- Hidden-import bổ sung ----------
extra_hiddenimports = [
    'asyncio',
    'asyncio.base_events',
    'asyncio.windows_events',
    'certifi',
]

hiddenimports = list(set(
    edge_tts_hiddenimports
    + pygame_hiddenimports
    + extra_hiddenimports
))

# ---------- Data files ----------
datas = [
    ('sample_data.json', '.'),
] + edge_tts_datas

a = Analysis(
    ['gui.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib', 'numpy', 'pandas', 'scipy',
        'PIL', 'PyQt5', 'PySide2',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='EnglishPractice',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='EnglishPractice',
)