"""Build the native macOS AutoClip Studio.app launcher and optional DMG image."""
from __future__ import annotations

import argparse
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = Path(__file__).resolve().parent
sys.path.insert(0, str(PACKAGING))


def _ensure_icns(icns_path: Path) -> Path:
    if icns_path.is_file():
        return icns_path
    try:
        from make_icns import build_icns
        return build_icns(icns_path)
    except ImportError:
        raise RuntimeError(
            f"{icns_path} is missing and PySide6 is not available in {sys.executable} to generate it."
        )


VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


INFO_PLIST = {
    "CFBundleName": "AutoClip Studio",
    "CFBundleDisplayName": "AutoClip Studio",
    "CFBundleIdentifier": "com.autoclip.studio",
    "CFBundleVersion": VERSION,
    "CFBundleShortVersionString": VERSION,
    "CFBundlePackageType": "APPL",
    "CFBundleExecutable": "AutoClipStudio",
    "CFBundleIconFile": "autoclip.icns",
    "LSMinimumSystemVersion": "13.0",
    "LSArchitecturePriority": ["arm64"],
    "NSHighResolutionCapable": True,
    "NSSupportsAutomaticGraphicsSwitching": True,
}


def build_app_bundle(output_dir: Path, *, compile_binary: bool | None = None) -> Path:
    app_bundle = output_dir / "AutoClip Studio.app"
    legacy_bundle = output_dir / "AutoClipStudio.app"
    if legacy_bundle.is_dir() and not app_bundle.exists():
        legacy_bundle.rename(app_bundle)
    contents = app_bundle / "Contents"
    macos_dir = contents / "MacOS"
    resources_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    icns_path = ROOT / "autoclip_studio" / "assets" / "autoclip.icns"
    _ensure_icns(icns_path)
    shutil.copy2(icns_path, resources_dir / "autoclip.icns")

    wordmark = ROOT / "autoclip_studio" / "assets" / "AutoClipTrans.png"
    if wordmark.is_file():
        shutil.copy2(wordmark, resources_dir / "AutoClipTrans.png")

    (resources_dir / "checkout_root.txt").write_text(str(ROOT.resolve()), encoding="utf-8")
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(INFO_PLIST, stream)

    should_compile = (sys.platform == "darwin") if compile_binary is None else compile_binary
    binary = macos_dir / "AutoClipStudio"
    if should_compile:
        launcher_src = ROOT / "packaging" / "macos" / "Launcher.m"
        subprocess.run(
            [
                "clang", "-fobjc-arc", "-O2", "-arch", "arm64",
                f"-mmacosx-version-min={INFO_PLIST['LSMinimumSystemVersion']}",
                "-framework", "Cocoa", "-framework", "CoreText", "-framework", "Security",
                str(launcher_src), "-o", str(binary),
            ],
            check=True,
        )
        os.chmod(binary, 0o755)
        subprocess.run(["codesign", "--force", "--sign", "-", str(app_bundle)], check=True)
        print(f"Compiled native Apple Silicon app launcher: {app_bundle}", flush=True)
    else:
        print(
            f"Staged macOS .app bundle resources at {app_bundle} "
            "(run on macOS with Xcode CLT to compile Mach-O arm64 binary)",
            flush=True,
        )
    return app_bundle


def build_dmg(app_bundle: Path, dmg_path: Path) -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("DMG creation requires macOS hdiutil.")
    dmg_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="autoclip-dmg-") as staging:
        staged = Path(staging)
        subprocess.run(["ditto", str(app_bundle), str(staged / app_bundle.name)], check=True)
        (staged / "Applications").symlink_to("/Applications")
        subprocess.run(
            [
                "hdiutil", "create", "-volname", "AutoClip Studio",
                "-srcfolder", staging, "-ov", "-format", "UDZO", str(dmg_path),
            ],
            check=True,
        )
    print(f"Built DMG package: {dmg_path}", flush=True)
    return dmg_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist" / "macos")
    parser.add_argument("--dmg", action="store_true", help="Build a self-contained arm64 app and release DMG.")
    args = parser.parse_args()
    if args.dmg:
        if sys.platform != "darwin" or platform.machine() != "arm64":
            parser.error("--dmg requires native Apple Silicon macOS")
        output = args.output_dir.resolve()
        subprocess.run(
            [
                sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                "--distpath", str(output), "--workpath", str(ROOT / "build" / "macos"),
                str(PACKAGING / "AutoClipStudio.spec"),
            ],
            check=True,
        )
        app = output / "AutoClip Studio.app"
        build_dmg(app, output / f"AutoClip-Studio-v{VERSION}-macOS-arm64.dmg")
    else:
        build_app_bundle(args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
