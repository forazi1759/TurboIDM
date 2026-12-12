#!/usr/bin/env python3
"""Build TurboIDM standalone executables using PyInstaller.

Modes:
  python build_exe.py --onedir   -> dist/TurboIDM/TurboIDM.exe (used by Inno Setup TurboIDM-Setup.exe)
  python build_exe.py --onefile  -> dist/TurboIDM-Portable.exe (single portable executable)
  python build_exe.py --both     -> builds both onedir + portable onefile
"""

from __future__ import annotations

import argparse
import importlib.util
import platform
import subprocess
import sys
from pathlib import Path


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _run_pyinstaller(root: Path, mode: str) -> int:
    sep = ";" if platform.system() == "Windows" else ":"
    icon_file = root / "assets" / ("app_icon.ico" if platform.system() == "Windows" else "app_icon.png")
    app_name = "TurboIDM" if mode == "onedir" else "TurboIDM-Portable"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        f"--{mode}",
        "--windowed",
        "--name",
        app_name,
        "--icon",
        str(icon_file),
        "--add-data",
        f"{root / 'assets'}{sep}assets",
        "--add-data",
        f"{root / 'browser_extension'}{sep}browser_extension",
        "--hidden-import",
        "yt_dlp",
        "--hidden-import",
        "_cffi_backend",
    ]

    version_file = root / "installer" / "version_info.txt"
    if platform.system() == "Windows" and version_file.exists():
        cmd.extend(["--version-file", str(version_file)])

    for pkg in ("yt_dlp_ejs", "curl_cffi", "deno", "imageio_ffmpeg"):
        if _has_module(pkg):
            cmd.extend(["--collect-all", pkg])

    # Explicitly bundle the native deno binary (installed into Scripts/deno.exe, not site-packages!)
    deno_bin = None
    try:
        import deno as _deno_pkg  # type: ignore

        cand = _deno_pkg.find_deno_bin()
        if cand and Path(cand).is_file():
            deno_bin = cand
    except Exception:
        pass
    if deno_bin:
        cmd.extend(["--add-binary", f"{deno_bin}{sep}."])

    cmd.append(str(root / "main.py"))

    print(f"\n[TurboIDM Build] Running PyInstaller ({mode}):")
    print(" ".join(cmd))
    res = subprocess.run(cmd, cwd=str(root))
    if res.returncode == 0:
        if mode == "onedir":
            out = root / "dist" / "TurboIDM" / ("TurboIDM.exe" if platform.system() == "Windows" else "TurboIDM")
        else:
            out = root / "dist" / ("TurboIDM-Portable.exe" if platform.system() == "Windows" else "TurboIDM-Portable")
        print(f"[TurboIDM Build] SUCCESS ({mode}): {out}")
    return res.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Build TurboIDM Windows/Desktop Executables")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--onedir", action="store_true", help="Build fast-startup folder bundle for Inno Setup installer")
    group.add_argument("--onefile", action="store_true", help="Build single portable executable")
    group.add_argument("--both", action="store_true", help="Build both onedir (for installer) and portable onefile")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    if args.both:
        rc = _run_pyinstaller(root, "onedir")
        return rc if rc != 0 else _run_pyinstaller(root, "onefile")
    if args.onedir:
        return _run_pyinstaller(root, "onedir")
    return _run_pyinstaller(root, "onefile")


if __name__ == "__main__":
    sys.exit(main())
