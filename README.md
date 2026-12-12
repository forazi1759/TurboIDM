<div align="center">
  <img src="assets/app_icon.png" alt="TurboIDM Logo" width="88" />
  <h1>TurboIDM</h1>
  <p><strong>A fast, familiar desktop download manager for Windows — built to feel like classic IDM, without the trial popups or bloat.</strong></p>

  <p>
    <a href="https://github.com/forazi1759/TurboIDM/releases/latest">
      <img src="https://img.shields.io/github/v/release/forazi1759/TurboIDM?label=Latest%20Release&color=1a8718&style=flat-square" alt="Latest Release" />
    </a>
    <img src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D6?style=flat-square" alt="Windows 10/11" />
    <img src="https://img.shields.io/badge/Built%20with-Python%20%26%20PyQt6-3776AB?style=flat-square" alt="Python & PyQt6" />
    <img src="https://img.shields.io/badge/Author-MD.%20ZIHAD-24292e?style=flat-square" alt="Author MD. ZIHAD" />
  </p>

  <p>
    <a href="https://github.com/forazi1759/TurboIDM/releases/latest"><strong>⬇ Download TurboIDM-Setup.exe (Latest)</strong></a>
  </p>
</div>

---

## Why TurboIDM?

Default browser downloaders are still frustratingly slow on large files, drop connections halfway through multi-gigabyte downloads, and offer almost no control over queues or bandwidth. And if you grew up using classic Internet Download Manager, modern electron-heavy alternatives often feel sluggish and unfamiliar.

**TurboIDM** was built with a simple goal: bring back the clean, instant, no-nonsense workflow of classic IDM in an open desktop app that *just works*. Click any download link in Chrome, Edge, or Brave — TurboIDM catches it automatically before the browser's default downloader even blinks, splits the file across parallel connections to max out your internet line, and puts everything neatly into organized folders.

---

## Screenshots

<p align="center">
  <img src="tests/preview_download_file_info.png" alt="Download File Info Dialog" width="48%" />
  <img src="tests/preview_download_progress.png" alt="Live Multi-Segment Progress Window" width="48%" />
</p>

---

## What It Does Well

- **Full Browser Download Takeover (Chrome, Edge & Brave)**  
  Once the bundled extension is active and TurboIDM is running, clicking a download link hands the file straight to TurboIDM — no duplicate browser *"Save As"* prompts, no half-downloaded `.crdownload` leftovers. Close TurboIDM anytime and your browser smoothly falls back to its normal downloader.

- **Real Multi-Connection Speed (Up to 32 Parallel Segments)**  
  Splits files into parallel byte-range chunks with dynamic work-stealing (when fast segments finish early, they help split slower ones), Keep-Alive socket tuning, and byte-accurate **Pause & Resume** even after restarting your PC.

- **Floating "Download this video" Bar**  
  Displays a lightweight, freely draggable floating button over web videos (YouTube, Facebook Reels & Watch, Dailymotion, Instagram, TikTok, Vimeo, X/Twitter, and HLS/DASH streams) with exact file sizes and automatic lossless HD video + audio merging via FFmpeg.

- **Classic, Lightweight Desktop Experience**  
  Familiar category tree (*Video, Music, Programs, Compressed, Documents*), instant **Download File Info** popup, 3-tab live segment progress dialog, speed limiter, batch downloader, queue scheduler, and silent system-tray mode.

---

## Quick Download & Install (Windows)

Most users only need **`TurboIDM-Setup.exe`**:

1. Head over to the [**Releases**](https://github.com/forazi1759/TurboIDM/releases/latest) page and download **`TurboIDM-Setup.exe`**.  
   *(Want a zero-install version for a USB stick? Grab `TurboIDM-Portable.exe` instead.)*
2. Run **`TurboIDM-Setup.exe`** to install desktop & Start Menu shortcuts.
3. Right after installation, TurboIDM launches automatically and opens a quick **1-Click Browser Extension Guide** in your browser:
   - Open `chrome://extensions` (or `edge://extensions` / `brave://extensions`)
   - Turn on **Developer mode** (top-right corner)
   - Click **Load unpacked** and paste (`Ctrl + V`) the extension folder path (`%LOCALAPPDATA%\TurboIDM\BrowserExtension`).

That's it — every download and video stream is now ready to go through TurboIDM.

---

## Running from Source (For Developers)

If you want to tinker with the code or run TurboIDM directly from Python on Windows, Linux, or macOS:

```bash
git clone https://github.com/forazi1759/TurboIDM.git
cd TurboIDM

# Install dependencies
pip install -r requirements.txt

# Launch TurboIDM
python main.py
```
*(On Windows, you can also just double-click `run.bat` — it sets up a local `.venv` and installs everything automatically.)*

### Building the Windows `.exe` & Installer Locally

```powershell
pip install -r requirements.txt pyinstaller
python build_exe.py --both

# Compile the single-file setup installer (requires Inno Setup 6):
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\TurboIDM.iss
```

---

## Crafted By

Developed and maintained by **MD. ZIHAD** ([@forazi1759](https://github.com/forazi1759)).  
Found a bug or have an idea to make TurboIDM better? Feel free to open an [Issue](https://github.com/forazi1759/TurboIDM/issues)!
