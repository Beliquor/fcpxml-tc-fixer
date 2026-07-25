from setuptools import setup

APP = ['fcpxml_tc_fixer.py']

OPTIONS = {
    'argv_emulation': False,
    'semi_standalone': False,
    'iconfile': 'AppIcon.icns',
    'resources': ['ui.html'],
    'packages': [
        'webview',
        'bottle',
        'proxy_tools',
        'objc',
        'Foundation',
        'AppKit',
        'WebKit',
        'UniformTypeIdentifiers',
    ],
    'includes': [
        'xml.etree.ElementTree',
        'fractions', 'json', 'subprocess',
        'urllib.parse', 'threading',
    ],
    'plist': {
        'CFBundleName': 'FCPXML TC修正工具',
        'CFBundleDisplayName': 'FCPXML TC修正工具',
        'CFBundleIdentifier': 'com.beliquor.fcpxml-tc-fixer',
        'CFBundleVersion': '2.0.0',
        'CFBundleShortVersionString': '2.0',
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
