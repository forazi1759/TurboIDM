# TurboIDM — Classic Internet Download Manager (Desktop + Browser Extension)

A complete **Classic Internet Download Manager (IDM)** desktop application built in **Python + PyQt6**, complete with multi-connection acceleration (up to 32 connections), exact YouTube / Dailymotion / universal site video grabbing, lossless FFmpeg muxing, a draggable Chrome/Edge/Brave floating **"Download this video"** extension, and a 1-click **Windows `.exe` installer**.

---

## Key Features
- **Classic IDM Desktop UI**: Exact 3D toolbar, Categories tree, Download File Info dialog, 3-tab Download Progress window (with classic green-arrow minimize-to-tray button & `Auto close when complete` toggle), Queue Scheduler, Batch Grabber, and System Tray integration.
- **Turbo Multi-Connection Engine**: Up to 32 parallel HTTP/HTTPS segments, Keep-Alive TCP tuning (`TCP_NODELAY`, 2 MB socket buffers), lock-free token-bucket speed limiter, adaptive multi-file concurrency, and byte-exact Pause/Resume.
- **Full-Speed YouTube & Universal Video Grabber**:
  - Bundled `yt-dlp` + `yt-dlp-ejs` + `deno` (JS `n`-challenge solver) + `curl-cffi` (browser TLS impersonation) + `imageio-ffmpeg` (lossless muxing).
  - Chrome `webRequest` sniffer for YouTube local-GGC streams (`&range=` query mode) AND universal HLS (`.m3u8` master playlist resolution parser) / DASH (`.mpd`) / direct `.mp4` detection across **YouTube, Dailymotion, Facebook, Instagram, TikTok, Vimeo, X/Twitter, Reddit, Twitch, and embedded players**.
- **Draggable Floating Video Bar**: Freely drag the **"Download this video"** bar anywhere on screen; double-click the left grip to snap back to the video corner.
- **1-Click Windows Installer (`TurboIDM-Setup.exe`)**: Installs TurboIDM + shortcuts + uninstaller, then automatically launches TurboIDM and opens your browser with the **Add Browser Extension** setup guide!

---

## Install from GitHub Releases (For End Users — Single `.exe`)
1. Go to the **Releases** page on GitHub and download **`TurboIDM-Setup.exe`**.
2. Run **`TurboIDM-Setup.exe`** → Next → Install → Finish.
3. TurboIDM starts automatically and opens your browser (Chrome / Edge / Brave) with the **Add Browser Extension** welcome page & Extensions tab (path already copied — just turn ON Developer Mode → Load unpacked → `Ctrl+V` → Select Folder!).

---

## Run from Source (Windows / Linux / macOS)
```bash
# Windows (easiest — creates .venv & installs all dependencies automatically)
run.bat

# Or manually on any OS:
pip install -r requirements.txt
python main.py
```

---

## How to Upload to GitHub & Auto-Build `TurboIDM-Setup.exe`
This repository already includes **`.github/workflows/release-windows.yml`** and **`installer/TurboIDM.iss`**, so GitHub will build **`TurboIDM-Setup.exe`** & **`TurboIDM-Portable.exe`** for you automatically on Windows!

```bash
cd TurboIDM
git init
git add .
git commit -m "Initial release of TurboIDM"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/TurboIDM.git
git push -u origin main

# Trigger automatic Windows .exe build + GitHub Release!
git tag v1.0.0
git push origin v1.0.0
```
Wait ~3–5 minutes in the **Actions** tab on GitHub — then open **Releases** to find **`TurboIDM-Setup.exe`** ready for anyone to download and install!

---

## Build `.exe` Locally on Windows (Optional)
```bat
pip install -r requirements.txt pyinstaller
python build_exe.py --both
REM Optional: compile single installer if Inno Setup 6 is installed:
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\TurboIDM.iss
```
