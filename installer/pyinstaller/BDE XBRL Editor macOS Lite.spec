# -*- mode: python ; coding: utf-8 -*-
import os
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project_root = Path(SPECPATH).resolve().parents[1]
scraper_source = (
    project_root
    / "src"
    / "bde_xbrl_editor"
    / "taxonomy_catalog"
    / "bde_taxonomies_scraper"
)

datas = [
    (
        str(scraper_source),
        "bde_xbrl_editor/taxonomy_catalog/bde_taxonomies_scraper",
    )
]
binaries = []
hiddenimports = []

# These libraries contain schemas, package data, and extension modules that
# are not all discoverable from static imports. PySide6 is intentionally not
# collected wholesale; its standard hooks include only the Qt modules used by
# the application.
for package in ("lxml", "xmlschema", "elementpath"):
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

a = Analysis(
    [str(project_root / "src" / "bde_xbrl_editor" / "__main__.py")],
    pathex=[str(project_root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)
version = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BDE XBRL Editor",
    debug=os.environ.get("BDE_XBRL_DEBUG_CONSOLE") == "1",
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=os.environ.get("BDE_XBRL_DEBUG_CONSOLE") == "1",
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=os.environ["BDE_MAC_ARCH"],
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="BDE XBRL Editor",
)

app = BUNDLE(
    coll,
    name="BDE XBRL Editor.app",
    bundle_identifier="io.github.dedalosl.bde-xbrl-editor",
    version=version,
    info_plist={
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "NSHighResolutionCapable": True,
    },
)
