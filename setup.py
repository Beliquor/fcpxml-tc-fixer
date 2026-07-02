from setuptools import setup
import os, shutil

APP = ['fcpxml_tc_fixer.py']

OPTIONS = {
    'argv_emulation': False,
    'semi_standalone': False,
    'includes': [
        'tkinter', 'tkinter.scrolledtext',
        'xml.etree.ElementTree',
        'fractions', 'json', 'subprocess',
        'urllib.parse', 'threading', 'importlib',
    ],
    'packages': ['tkinterdnd2'],
    'excludes': ['DaVinciResolveScript'],   # 從使用者的 DaVinci 安裝載入
    'plist': {
        'CFBundleName': 'FCPXML TC修正工具',
        'CFBundleDisplayName': 'FCPXML TC修正工具',
        'CFBundleIdentifier': 'com.beliquor.fcpxml-tc-fixer',
        'CFBundleVersion': '1.0.0',
        'CFBundleShortVersionString': '1.0',
        'NSHumanReadableCopyright': '© 2026 beliquor Tsai',
        'LSMinimumSystemVersion': '11.0',
        'NSHighResolutionCapable': True,
        'NSRequiresAquaSystemAppearance': False,
    },
}

setup(
    name='FCPXML TC修正工具',
    app=APP,
    options={'py2app': OPTIONS},
    setup_requires=['py2app'],
)
