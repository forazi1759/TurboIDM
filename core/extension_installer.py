"""Browser Extension Auto-Extractor & One-Click Browser Setup Launcher.

Works seamlessly in source mode, PyInstaller --onedir, and PyInstaller --onefile (.exe):
- Copies the bundled `browser_extension/` into a permanent, stable local folder
  (`%LOCALAPPDATA%/TurboIDM/BrowserExtension` on Windows, `~/.turboidm/BrowserExtension`
  on Linux/macOS) so Chrome/Edge/Brave never lose the unpacked extension.
- Generates an interactive local HTML welcome/setup guide page with live bridge ping
  and 1-click path copy.
- Auto-detects installed Chromium browsers (Chrome, Edge, Brave) and automatically opens
  both the welcome guide message and `chrome://extensions` (or `edge://extensions`).
"""

from __future__ import annotations

import html
import os
import platform
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def get_app_base_dir() -> Path:
    """Resolve application resource root in both source runs and PyInstaller builds."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        internal = exe_dir / "_internal"
        if internal.exists():
            return internal
        return exe_dir
    return Path(__file__).resolve().parent.parent


def get_bundled_resource(rel_path: str) -> Path:
    """Locate a bundled file/directory (e.g. `assets/app_icon.png` or `browser_extension`)."""
    base = get_app_base_dir()
    cand = base / rel_path
    if cand.exists():
        return cand
    # Fallback next to executable in --onedir layouts
    if getattr(sys, "frozen", False):
        alt = Path(sys.executable).resolve().parent / rel_path
        if alt.exists():
            return alt
    return Path(__file__).resolve().parent.parent / rel_path


def get_permanent_extension_dir() -> Path:
    """Return a persistent, non-temp path for the unpacked browser extension."""
    system = platform.system()
    if system == "Windows":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return Path(local_app) / "TurboIDM" / "BrowserExtension"
    return Path.home() / ".turboidm" / "BrowserExtension"


def sync_browser_extension_files() -> Path:
    """Copy bundled `browser_extension/` files into the persistent extension folder."""
    src_dir = get_bundled_resource("browser_extension")
    dst_dir = get_permanent_extension_dir()

    # If running directly from source and destination equals source, just return it
    try:
        if src_dir.resolve() == dst_dir.resolve():
            return dst_dir
    except Exception:
        pass

    dst_dir.mkdir(parents=True, exist_ok=True)
    if src_dir.exists() and src_dir.is_dir():
        for root, dirs, files in os.walk(src_dir):
            rel_root = Path(root).relative_to(src_dir)
            target_root = dst_dir / rel_root
            target_root.mkdir(parents=True, exist_ok=True)
            for fname in files:
                src_f = Path(root) / fname
                dst_f = target_root / fname
                try:
                    # Copy if missing or changed size/mtime
                    if (
                        not dst_f.exists()
                        or dst_f.stat().st_size != src_f.stat().st_size
                        or int(dst_f.stat().st_mtime) != int(src_f.stat().st_mtime)
                    ):
                        shutil.copy2(src_f, dst_f)
                except Exception:
                    try:
                        shutil.copyfile(src_f, dst_f)
                    except Exception:
                        pass
    return dst_dir


def detect_installed_browsers() -> List[Dict[str, str]]:
    """Detect installed Chromium-based browsers on Windows/Linux/macOS."""
    found: List[Dict[str, str]] = []
    system = platform.system()

    if system == "Windows":
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        la = os.environ.get("LOCALAPPDATA", "")
        candidates: List[Tuple[str, str, str, List[str]]] = [
            (
                "chrome",
                "Google Chrome",
                "chrome://extensions",
                [
                    rf"{pf}\Google\Chrome\Application\chrome.exe",
                    rf"{pf86}\Google\Chrome\Application\chrome.exe",
                    rf"{la}\Google\Chrome\Application\chrome.exe",
                ],
            ),
            (
                "edge",
                "Microsoft Edge",
                "edge://extensions",
                [
                    rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
                    rf"{pf}\Microsoft\Edge\Application\msedge.exe",
                ],
            ),
            (
                "brave",
                "Brave Browser",
                "brave://extensions",
                [
                    rf"{pf}\BraveSoftware\Brave-Browser\Application\brave.exe",
                    rf"{pf86}\BraveSoftware\Brave-Browser\Application\brave.exe",
                    rf"{la}\BraveSoftware\Brave-Browser\Application\brave.exe",
                ],
            ),
        ]
        for key, name, ext_url, paths in candidates:
            for p in paths:
                if p and os.path.isfile(p):
                    found.append({"key": key, "name": name, "exe": p, "ext_url": ext_url})
                    break
    else:
        unix_candidates = [
            ("chrome", "Google Chrome", "chrome://extensions", ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]),
            ("edge", "Microsoft Edge", "edge://extensions", ["microsoft-edge", "microsoft-edge-stable"]),
            ("brave", "Brave Browser", "brave://extensions", ["brave-browser", "brave"]),
        ]
        for key, name, ext_url, cmds in unix_candidates:
            for cmd in cmds:
                exe = shutil.which(cmd)
                if exe:
                    found.append({"key": key, "name": name, "exe": exe, "ext_url": ext_url})
                    break

    return found


def generate_setup_guide_html(ext_dir: Path, port: int = 9614) -> Path:
    """Create a self-contained welcome & extension install guide page opened in browser."""
    guide_dir = ext_dir.parent
    guide_dir.mkdir(parents=True, exist_ok=True)
    guide_path = guide_dir / "install_extension_guide.html"

    ext_path_str = str(ext_dir.resolve())
    ext_path_esc = html.escape(ext_path_str)
    ext_path_js = ext_path_str.replace("\\", "\\\\").replace("'", "\\'")

    page_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TurboIDM — Add Browser Extension</title>
  <style>
    * {{ box-sizing: border-box; font-family: "Segoe UI", Tahoma, Arial, sans-serif; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: linear-gradient(160deg, #EBF3FC 0%, #D4E4F7 100%);
      color: #1A2B3C;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
    }}
    .card {{
      width: 100%;
      max-width: 720px;
      background: #FFFFFF;
      border: 1px solid #8EAAD0;
      border-radius: 8px;
      box-shadow: 0 12px 34px rgba(18, 52, 96, 0.18);
      overflow: hidden;
    }}
    .header {{
      background: linear-gradient(180deg, #2B78D4 0%, #1555A8 100%);
      color: #FFFFFF;
      padding: 20px 26px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }}
    .header h1 {{
      margin: 0;
      font-size: 20px;
      font-weight: 700;
    }}
    .header p {{
      margin: 4px 0 0 0;
      font-size: 13px;
      opacity: 0.92;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      background: rgba(255, 255, 255, 0.16);
      border: 1px solid rgba(255, 255, 255, 0.35);
      border-radius: 20px;
      padding: 6px 12px;
      font-size: 12.5px;
      font-weight: 600;
      white-space: nowrap;
    }}
    .dot {{
      width: 9px;
      height: 9px;
      border-radius: 50%;
      background: #FFD166;
    }}
    .dot.ok {{ background: #5BF05B; box-shadow: 0 0 8px #5BF05B; }}
    .body {{ padding: 24px 26px 26px 26px; }}
    .notice {{
      background: #F1F8FF;
      border-left: 4px solid #1E6FD0;
      border-radius: 4px;
      padding: 12px 15px;
      font-size: 13.5px;
      line-height: 1.5;
      margin-bottom: 18px;
    }}
    .path-box {{
      display: flex;
      gap: 8px;
      align-items: center;
      background: #F4F7FB;
      border: 1px solid #B7CBE2;
      border-radius: 5px;
      padding: 8px 10px;
      margin: 12px 0 20px 0;
    }}
    .path-box code {{
      flex: 1;
      font-family: Consolas, "Courier New", monospace;
      font-size: 12.5px;
      color: #0E3566;
      word-break: break-all;
    }}
    button.btn {{
      background: linear-gradient(180deg, #3288E8 0%, #1962BD 100%);
      color: #FFFFFF;
      border: 1px solid #134C96;
      border-radius: 4px;
      padding: 7px 14px;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }}
    button.btn:hover {{ filter: brightness(1.07); }}
    button.btn.copied {{ background: linear-gradient(180deg, #34B832 0%, #1D861B 100%); border-color: #146A13; }}
    .steps {{
      margin: 0;
      padding: 0;
      list-style: none;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .step {{
      display: flex;
      gap: 12px;
      align-items: flex-start;
      background: #FAFCFF;
      border: 1px solid #DCE7F5;
      border-radius: 6px;
      padding: 12px 14px;
    }}
    .num {{
      width: 26px;
      height: 26px;
      border-radius: 50%;
      background: #1C66C4;
      color: #FFF;
      font-weight: 700;
      font-size: 13px;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}
    .step-text strong {{ color: #0F2F57; }}
    .step-text {{ font-size: 13.5px; line-height: 1.5; }}
    .url-chip {{
      display: inline-block;
      background: #E8F0FA;
      border: 1px solid #B8CEE8;
      border-radius: 3px;
      padding: 1px 6px;
      font-family: Consolas, monospace;
      font-size: 12px;
      color: #104182;
      cursor: pointer;
    }}
    .footer {{
      margin-top: 18px;
      padding-top: 14px;
      border-top: 1px solid #E2ECF7;
      font-size: 12px;
      color: #4D627A;
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }}
  </style>
</head>
<body>
  <div class="card">
    <div class="header">
      <div>
        <h1>TurboIDM Successfully Installed!</h1>
        <p>Add the Browser Extension in 15 seconds to capture downloads &amp; show "Download this video"</p>
      </div>
      <div class="badge"><span id="dot" class="dot"></span><span id="statusTxt">Checking TurboIDM...</span></div>
    </div>

    <div class="body">
      <div class="notice">
        <strong>TurboIDM ব্রাউজার এক্সটেনশন যোগ করুন:</strong> নিচের ৩টি সহজ ধাপ ফলো করলেই Chrome / Edge / Brave-এ অটো ডাউনলোড ক্যাপচার এবং YouTube, Dailymotion, Facebook সহ যেকোনো ভিডিওতে <strong>"Download this video"</strong> বার চালু হয়ে যাবে!
      </div>

      <div style="font-size:12.5px; font-weight:600; color:#334E6B;">TurboIDM Extension Folder Path (Copy this):</div>
      <div class="path-box">
        <code id="extPath">{ext_path_esc}</code>
        <button id="copyBtn" class="btn" onclick="copyPath()">Copy Path</button>
      </div>

      <ol class="steps">
        <li class="step">
          <div class="num">1</div>
          <div class="step-text">
            Open your browser's Extensions tab (already opened next to this tab, or copy &amp; open):<br/>
            Chrome: <span class="url-chip" onclick="copyText('chrome://extensions', this)">chrome://extensions</span> &nbsp;
            Edge: <span class="url-chip" onclick="copyText('edge://extensions', this)">edge://extensions</span> &nbsp;
            Brave: <span class="url-chip" onclick="copyText('brave://extensions', this)">brave://extensions</span>
          </div>
        </li>
        <li class="step">
          <div class="num">2</div>
          <div class="step-text">
            Turn <strong>ON</strong> the <strong>Developer mode</strong> switch (top-right corner in Chrome/Brave, left sidebar in Edge).
          </div>
        </li>
        <li class="step">
          <div class="num">3</div>
          <div class="step-text">
            Click <strong>Load unpacked</strong> → press <strong>Ctrl + V</strong> in the folder address bar (using the path copied above) → click <strong>Select Folder</strong>. Done!
          </div>
        </li>
      </ol>

      <div class="footer">
        <span>Tip: Pin the TurboIDM icon in your browser toolbar for 1-click settings.</span>
        <span>Local Bridge: 127.0.0.1:{int(port)}</span>
      </div>
    </div>
  </div>

  <script>
    const EXT_PATH = '{ext_path_js}';
    function copyPath() {{
      const btn = document.getElementById('copyBtn');
      navigator.clipboard.writeText(EXT_PATH).then(() => {{
        btn.textContent = 'Copied!';
        btn.classList.add('copied');
        setTimeout(() => {{ btn.textContent = 'Copy Path'; btn.classList.remove('copied'); }}, 2200);
      }}).catch(() => {{
        window.prompt('Copy this Extension Folder Path (Ctrl+C):', EXT_PATH);
      }});
    }}
    function copyText(txt, el) {{
      navigator.clipboard.writeText(txt).then(() => {{
        const orig = el.textContent;
        el.textContent = 'Copied! Paste in address bar';
        setTimeout(() => {{ el.textContent = orig; }}, 2000);
      }}).catch(() => {{}});
    }}
    async function checkBridge() {{
      const dot = document.getElementById('dot');
      const st = document.getElementById('statusTxt');
      try {{
        const r = await fetch('http://127.0.0.1:{int(port)}/api/ping');
        if (r.ok) {{
          dot.classList.add('ok');
          st.textContent = 'TurboIDM Running';
          return;
        }}
      }} catch (_) {{}}
      dot.classList.remove('ok');
      st.textContent = 'Start TurboIDM App';
    }}
    checkBridge();
    setInterval(checkBridge, 4000);
  </script>
</body>
</html>
"""
    guide_path.write_text(page_html, encoding="utf-8")
    return guide_path


def launch_browser_extension_setup(
    browser_key: Optional[str] = None,
    port: int = 9614,
    open_folder: bool = False,
) -> Tuple[bool, Path, str]:
    """Sync extension files, generate HTML guide, and automatically open the browser!

    Returns `(opened_ok, ext_dir, browser_name_used)`.
    """
    ext_dir = sync_browser_extension_files()
    guide_html = generate_setup_guide_html(ext_dir, port=port)
    guide_uri = guide_html.resolve().as_uri()

    browsers = detect_installed_browsers()
    chosen: Optional[Dict[str, str]] = None
    if browser_key:
        for b in browsers:
            if b["key"] == browser_key:
                chosen = b
                break
    if chosen is None and browsers:
        chosen = browsers[0]

    opened = False
    used_name = "Default Browser"

    if chosen and chosen.get("exe"):
        used_name = chosen["name"]
        try:
            # Open BOTH the friendly setup guide page AND the browser's extensions tab side-by-side!
            args = [chosen["exe"], guide_uri, chosen["ext_url"]]
            kwargs: dict = {}
            if platform.system() == "Windows":
                kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
            opened = True
        except Exception:
            opened = False

    if not opened:
        try:
            webbrowser.open_new_tab(guide_uri)
            opened = True
        except Exception:
            opened = False

    if open_folder:
        from core.utils import open_folder_os

        open_folder_os(str(ext_dir))

    return opened, ext_dir, used_name
