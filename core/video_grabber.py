"""High-Speed Video & Media Grabber Engine (Exact File Size + Instant 8-Connection IDM Acceleration).

Key improvements:
- Prioritizes direct HTTPS byte-range DASH/progressive streams over HLS (.m3u8) so file size is
  100% EXACT (never fluctuates up/down!) and downloads run across up to 8-32 parallel connections!
- Parses exact `filesize` and YouTube `clen=` byte counts directly; falls back to fast HEAD/Range probe.
- Reuses cached direct CDN stream URLs from format discovery for INSTANT (<200ms) download start
  without running yt-dlp extraction a second time!
- Downloads Video (N-1 segments) + Audio (1 segment) simultaneously in parallel, then performs
  lossless FFmpeg `-c copy` muxing (using system ffmpeg or bundled imageio-ffmpeg) during
  classic IDM "Rebuilding file...".
- Gracefully falls back to yt-dlp for HLS-only sites or expired CDN URLs while locking total_size
  strictly so the progress dialog never jumps erratically.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import requests

from core.config import AppConfig
from core.download_engine import TokenBucketLimiter
from core.http_turbo import (
    DISK_WRITE_BUFFER,
    REBUILD_COPY_CHUNK,
    STREAM_READ_CHUNK,
    create_turbo_session,
    iter_raw_chunks,
)
from core.models import DownloadItem, DownloadStatus, SegmentState
from core.terabox_extractor import (
    CFFI_HTTP_V1_1,
    HAS_CURL_CFFI,
    P2SP_UA,
    cffi_requests,
    cleanup_terabox_cache_file_async,
    extract_terabox_info,
    extract_terabox_surl,
    get_cached_hls_playlist,
    is_hls_like_url,
    is_terabox_cdn_url,
    is_terabox_url,
    parse_hls_playlist,
    probe_hls_playlist_and_size,
    refresh_terabox_p2sp_links,
)
from core.utils import format_bytes, probe_url, sanitize_filename, split_filename_ext

try:
    import yt_dlp  # type: ignore

    HAS_YTDLP = True
except ImportError:
    HAS_YTDLP = False

try:
    import imageio_ffmpeg  # type: ignore

    HAS_IMAGEIO_FFMPEG = True
except ImportError:
    HAS_IMAGEIO_FFMPEG = False

try:
    import deno as _deno_pkg  # type: ignore

    HAS_DENO_PKG = True
except ImportError:
    HAS_DENO_PKG = False


def get_deno_executable() -> Optional[str]:
    """Locate deno / deno.exe from bundled .exe resources, `deno` package, PATH, or Python Scripts dir.

    Crucial for YouTube 2026+ speed: yt-dlp uses Deno + yt-dlp-ejs to solve YouTube's
    JS `n`-challenge. Without Deno, YouTube silently throttles downloads to ~1 MB/sec!
    """
    try:
        from core.extension_installer import get_bundled_resource

        for bname in ("deno.exe", "deno"):
            bcand = get_bundled_resource(bname)
            if bcand.is_file():
                return str(bcand)
    except Exception:
        pass
    if HAS_DENO_PKG:
        try:
            p = _deno_pkg.find_deno_bin()
            if p and os.path.exists(p):
                return str(p)
        except Exception:
            pass
    sys_deno = shutil.which("deno")
    if sys_deno:
        return sys_deno
    exe_dir = Path(sys.executable).resolve().parent
    for cand in (
        exe_dir / "deno.exe",
        exe_dir / "deno",
        exe_dir / "_internal" / "deno.exe",
        exe_dir / "Scripts" / "deno.exe",
        exe_dir / "bin" / "deno",
    ):
        if cand.exists():
            return str(cand)
    return None


def build_ytdlp_js_runtimes() -> Dict[str, dict]:
    """Build yt-dlp `js_runtimes` config enabling Deno (with explicit path) + fallbacks."""
    runtimes: Dict[str, dict] = {
        "deno": {},
        "node": {},
        "bun": {},
        "quickjs": {},
    }
    deno_exe = get_deno_executable()
    if deno_exe:
        runtimes["deno"] = {"path": deno_exe}
    return runtimes


def is_googlevideo_url(url: str) -> bool:
    """True when URL points to YouTube's googlevideo.com CDN (where `&range=` is native)."""
    try:
        host = (urlparse(url).hostname or "").lower()
        return host == "googlevideo.com" or host.endswith(".googlevideo.com")
    except Exception:
        return False


VALID_MEDIA_EXTS = {
    ".mp4",
    ".mkv",
    ".webm",
    ".m4a",
    ".mp3",
    ".mov",
    ".aac",
    ".ogg",
    ".opus",
    ".flv",
    ".m4v",
}


def normalize_video_page_url(url: str) -> str:
    """Canonicalize video page URLs for Dailymotion, Facebook Reels/Watch/Mobile, etc."""
    clean = (url or "").strip()
    if not clean:
        return clean
    try:
        parsed = urlparse(clean)
        host = (parsed.hostname or "").lower()
        if "dailymotion.com" in host and re.search(r"/video/[a-z0-9]+", parsed.path, re.I):
            qs = parse_qs(parsed.query, keep_blank_values=True)
            if "playlist" in qs:
                qs.pop("playlist", None)
                return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))

        # Canonicalize Facebook subdomains (web.facebook.com, m.facebook.com) & /reels/ -> /reel/
        if host in ("m.facebook.com", "web.facebook.com", "mbasic.facebook.com", "touch.facebook.com") or host == "facebook.com":
            parsed = parsed._replace(netloc="www.facebook.com")
            host = "www.facebook.com"
        if host.endswith("facebook.com"):
            new_path = re.sub(r"^/reels/(\d+)", r"/reel/\1", parsed.path)
            qs = parse_qs(parsed.query, keep_blank_values=True)
            for noisy in ("__cft__[0]", "__tn__", "mibextid", "rdid", "share_url"):
                qs.pop(noisy, None)
            if new_path.startswith("/reel/"):
                qs.pop("s", None)
            parsed = parsed._replace(path=new_path, query=urlencode(qs, doseq=True))
            return urlunparse(parsed)

        # Strip transient TeraBox cache-buster query params (`clearCache=1`, etc.) on share pages
        if is_terabox_url(clean) and "/share/streaming" not in parsed.path.lower():
            qs = parse_qs(parsed.query, keep_blank_values=True)
            changed_tb = False
            for noisy_tb in ("clearCache", "clearcache", "_", "from"):
                if noisy_tb in qs:
                    qs.pop(noisy_tb, None)
                    changed_tb = True
            if changed_tb:
                return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))
    except Exception:
        pass
    return clean


def resolve_facebook_share_url(
    url: str,
    ua: str = "",
    cookies: str = "",
    proxies: Optional[Dict[str, str]] = None,
) -> str:
    """Resolve Facebook `/share/r/...`, `/share/v/...`, and `fb.watch/...` redirects to canonical video URLs."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        is_fb_share = (
            host == "fb.watch"
            or host.endswith(".fb.watch")
            or (host.endswith("facebook.com") and parsed.path.startswith(("/share/r/", "/share/v/", "/share/")))
        )
        if not is_fb_share:
            return url
        hdrs = {
            "User-Agent": ua
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if cookies:
            hdrs["Cookie"] = cookies
        with requests.get(
            url,
            headers=hdrs,
            proxies=proxies,
            timeout=8,
            allow_redirects=True,
            stream=True,
        ) as resp:
            if resp.url and "login" not in resp.url.lower():
                return normalize_video_page_url(resp.url)
    except Exception:
        pass
    return url


def extract_dailymotion_canonical_url(url: str) -> Optional[str]:
    """Map Dailymotion CDN manifest URLs (e.g. cdndirector.dailymotion.com/.../x9nmvx8.m3u8)
    back to canonical `https://www.dailymotion.com/video/<id>` for fresh token recovery!
    """
    m = re.search(
        r"dailymotion\.com/(?:cdn/manifest/video/|video/|embed/video/)([a-z0-9]{5,12})",
        url or "",
        re.I,
    )
    if m:
        return f"https://www.dailymotion.com/video/{m.group(1)}"
    return None


def build_googlevideo_range_url(url: str, start: int, end: int) -> str:
    """Inject YouTube's native `&range=start-end` query param (matching Chrome & Real IDM).

    YouTube's GGC edge servers serve `&range=` requests from local ISP cache at full
    line rate (8-50+ MB/sec), whereas HTTP `Range:` headers frequently miss cache or throttle.
    """
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    for transient in ("range", "rn", "rbuf", "alr", "ump", "srfvp"):
        qs.pop(transient, None)
    qs["range"] = [f"{start}-{end}"]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def apply_chrome_streams_to_info(
    info: "VideoInfo",
    chrome_streams: Optional[dict] = None,
    chrome_cookies: str = "",
    chrome_ua: str = "",
) -> "VideoInfo":
    """Overlay Chrome's live `webRequest`-sniffed local-GGC stream URLs onto VideoInfo.

    Exactly how Real IDM achieves 8+ MB/sec on YouTube:
    Chrome's V8 player already solved YouTube's `n`-challenge + PO-token and selected the
    fastest local ISP GGC server (e.g. rr4---sn-oguesnks.googlevideo.com). Whenever Chrome
    already sniffed a matching `itag`, swap in Chrome's direct GGC URL + exact headers!
    """
    if not info or info.error or not info.formats:
        return info

    streams = chrome_streams if isinstance(chrome_streams, dict) else {}
    chrome_hdrs: Dict[str, str] = {}
    if chrome_ua:
        chrome_hdrs["User-Agent"] = chrome_ua
    if chrome_cookies:
        chrome_hdrs["Cookie"] = chrome_cookies
    if is_youtube_like := ("youtube.com" in (info.url or "").lower() or "youtu.be" in (info.url or "").lower()):
        chrome_hdrs["Origin"] = "https://www.youtube.com"
        chrome_hdrs["Referer"] = "https://www.youtube.com/"

    if not streams and not chrome_hdrs:
        return info

    for fmt in info.formats:
        parts = [p.strip() for p in str(fmt.format_id or "").split("+") if p.strip()]
        v_itag = parts[0] if parts else ""
        a_itag = parts[1] if len(parts) > 1 else ""
        matched_chrome = False

        if v_itag and v_itag in streams and isinstance(streams[v_itag], dict):
            sn = streams[v_itag]
            sn_url = str(sn.get("url") or "")
            sn_clen = int(sn.get("clen") or 0)
            if sn_url.startswith("http") and sn_clen > 0:
                if fmt.video_exact_size <= 0 or abs(fmt.video_exact_size - sn_clen) <= max(65536, int(sn_clen * 0.02)):
                    fmt.direct_url = sn_url
                    fmt.video_exact_size = sn_clen
                    matched_chrome = True

        if a_itag and a_itag in streams and isinstance(streams[a_itag], dict):
            sn = streams[a_itag]
            sn_url = str(sn.get("url") or "")
            sn_clen = int(sn.get("clen") or 0)
            if sn_url.startswith("http") and sn_clen > 0:
                if fmt.audio_exact_size <= 0 or abs(fmt.audio_exact_size - sn_clen) <= max(65536, int(sn_clen * 0.02)):
                    fmt.direct_audio_url = sn_url
                    fmt.audio_exact_size = sn_clen
                    matched_chrome = True

        if matched_chrome:
            if fmt.video_exact_size > 0 and (not fmt.direct_audio_url or fmt.audio_exact_size > 0):
                fmt.filesize = fmt.video_exact_size + (fmt.audio_exact_size if fmt.direct_audio_url else 0)
                fmt.size_is_exact = True
            merged = dict(fmt.http_headers or {})
            merged.update(chrome_hdrs)
            fmt.http_headers = merged
        elif is_youtube_like and chrome_ua:
            # Keep yt-dlp's own headers intact for non-sniffed itags, only ensuring Referer/Origin
            merged = dict(fmt.http_headers or {})
            merged.setdefault("Origin", "https://www.youtube.com")
            merged.setdefault("Referer", "https://www.youtube.com/")
            fmt.http_headers = merged

    return info


def get_ffmpeg_executable() -> Optional[str]:
    """Locate ffmpeg binary from system PATH or bundled imageio-ffmpeg."""
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff
    if HAS_IMAGEIO_FFMPEG:
        try:
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and os.path.isfile(exe):
                return exe
        except Exception:
            pass
    return None


def _extract_exact_size_from_format(fmt: dict) -> Tuple[int, bool]:
    """Return (size_bytes, is_exact). Checks yt-dlp filesize and YouTube URL `clen=` param."""
    fs = fmt.get("filesize")
    if fs and int(fs) > 0:
        return int(fs), True

    # YouTube googlevideo.com URLs include exact Content-Length in `&clen=<bytes>`!
    url = str(fmt.get("url") or "")
    if "clen=" in url:
        try:
            qs = parse_qs(urlparse(url).query)
            clen_vals = qs.get("clen")
            if clen_vals and clen_vals[0].isdigit() and int(clen_vals[0]) > 0:
                return int(clen_vals[0]), True
        except Exception:
            pass
        m = re.search(r"[?&]clen=(\d+)", url)
        if m and int(m.group(1)) > 0:
            return int(m.group(1)), True

    approx = fmt.get("filesize_approx")
    if approx and int(approx) > 0:
        return int(approx), False
    return 0, False


def _is_direct_http_format(fmt: dict) -> bool:
    proto = str(fmt.get("protocol") or "").lower()
    url = str(fmt.get("url") or "").lower()
    if proto in ("m3u8", "m3u8_native", "http_dash_segments", "f4m", "rtmp", "rtsp"):
        return False
    if ".m3u8" in url or "/manifest/hls" in url:
        return False
    return proto in ("https", "http", "") and url.startswith(("http://", "https://"))


@dataclass
class VideoFormatOption:
    format_id: str
    label: str
    idm_label: str
    ext: str
    resolution: str
    height: int = 0
    fps: int = 0
    filesize: int = 0
    size_is_exact: bool = False
    vcodec: str = ""
    acodec: str = ""
    is_audio_only: bool = False
    direct_url: str = ""
    direct_audio_url: str = ""
    video_exact_size: int = 0
    audio_exact_size: int = 0
    http_headers: Dict[str, str] = field(default_factory=dict)

    def to_api_dict(self) -> dict:
        return {
            "format_id": self.format_id,
            "label": self.label,
            "idm_label": self.idm_label,
            "ext": self.ext,
            "resolution": self.resolution,
            "height": self.height,
            "fps": self.fps,
            "filesize": self.filesize,
            "size_is_exact": self.size_is_exact,
            "filesize_str": format_bytes(self.filesize) if self.filesize > 0 else "",
            "vcodec": self.vcodec,
            "acodec": self.acodec,
            "is_audio_only": self.is_audio_only,
            "direct_url": self.direct_url,
            "direct_audio_url": self.direct_audio_url,
            "video_exact_size": self.video_exact_size,
            "audio_exact_size": self.audio_exact_size,
        }


@dataclass
class VideoInfo:
    url: str
    title: str
    uploader: str = ""
    duration: int = 0
    thumbnail: str = ""
    formats: List[VideoFormatOption] = field(default_factory=list)
    error: str = ""

    def to_api_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "uploader": self.uploader,
            "duration": self.duration,
            "thumbnail": self.thumbnail,
            "formats": [f.to_api_dict() for f in self.formats],
            "error": self.error,
        }

    def find_format(self, format_id: str) -> Optional[VideoFormatOption]:
        for f in self.formats:
            if f.format_id == format_id:
                return f
        return None


# In-memory TTL cache + per-URL in-flight deduplication for instant browser dropdowns & 0ms downloads
_CACHE_LOCK = threading.Lock()
_FORMAT_CACHE: Dict[str, Tuple[float, VideoInfo]] = {}
_INFLIGHT_LOCKS: Dict[str, threading.Lock] = {}
_CACHE_TTL_SECONDS = 600.0  # 10 min (YouTube URLs stay valid ~6 hours)


def get_cached_video_info(url: str) -> Optional[VideoInfo]:
    raw_u = (url or "").strip()
    norm_u = normalize_video_page_url(raw_u)
    is_tb = is_terabox_url(norm_u)
    ttl = 240.0 if is_tb else _CACHE_TTL_SECONDS
    now = time.monotonic()
    with _CACHE_LOCK:
        for cand in (norm_u, raw_u):
            entry = _FORMAT_CACHE.get(cand)
            if entry and (now - entry[0]) <= ttl and not entry[1].error:
                return entry[1]
        if is_tb:
            target_surl = extract_terabox_surl(norm_u)
            if target_surl:
                best_ts = -1.0
                best_info: Optional[VideoInfo] = None
                for k, (ts, info_obj) in _FORMAT_CACHE.items():
                    if (now - ts) <= ttl and not info_obj.error and ts > best_ts:
                        if extract_terabox_surl(k) == target_surl:
                            best_ts = ts
                            best_info = info_obj
                if best_info is not None:
                    return best_info
    return None


def build_idm_quality_label(
    ext: str, height: int, fps: int = 0, is_audio: bool = False
) -> str:
    """Format quality string in exact Classic IDM YouTube dropdown style."""
    if is_audio:
        return f"{ext.upper()} audio, best quality"

    container = ext.upper()
    if height >= 2160:
        tier = f"{height}p 4K"
    elif height >= 720:
        tier = f"{height}p HD"
    elif height > 0:
        tier = f"{height}p"
    else:
        tier = "Best"

    fps_suffix = f" {int(fps)} fps" if fps and int(fps) >= 48 else ""
    return f"{container} file, quality {tier}{fps_suffix}"


def _pick_best_direct_audio(raw_formats: List[dict]) -> Tuple[Optional[dict], Optional[dict]]:
    """Return (best_m4a_audio_fmt, best_any_audio_fmt), strongly preferring direct HTTPS streams."""
    audio_only = [
        f
        for f in raw_formats
        if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")
    ]
    if not audio_only:
        return None, None

    def _audio_score(f: dict, prefer_m4a: bool):
        is_http = 1 if _is_direct_http_format(f) else 0
        sz, exact = _extract_exact_size_from_format(f)
        ext = str(f.get("ext") or "").lower()
        acodec = str(f.get("acodec") or "").lower()
        is_m4a = 1 if (ext in ("m4a", "mp4") or "mp4a" in acodec or "aac" in acodec) else 0
        abr = float(f.get("abr") or f.get("tbr") or 0.0)
        return (is_http, 1 if exact else 0, is_m4a if prefer_m4a else 0, abr, sz)

    best_m4a = max(audio_only, key=lambda f: _audio_score(f, prefer_m4a=True))
    best_any = max(audio_only, key=lambda f: _audio_score(f, prefer_m4a=False))
    return best_m4a, best_any


def _detect_media_container_ext(path: Path, is_audio: bool = False) -> str:
    """Inspect magic header bytes of a downloaded media stream to pick an exact temp extension."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except Exception:
        return ".m4a" if is_audio else ".mp4"

    if not head:
        return ".m4a" if is_audio else ".mp4"
    low = head[:32].lstrip().lower()
    if low.startswith((b"<!doctype", b"<html", b"<?xml")):
        raise RuntimeError("CDN returned HTML/XML instead of binary media stream")
    if len(head) >= 8 and head[4:8] in (b"ftyp", b"styp", b"moov", b"sidx", b"moof"):
        return ".m4a" if is_audio else ".mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return ".webm"
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"ID3"):
        return ".mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF0) == 0xF0:
        return ".aac"
    return ".m4a" if is_audio else ".mp4"


def fetch_video_info(
    url: str,
    config: AppConfig,
    chrome_cookies: str = "",
    chrome_ua: str = "",
    sniffed_media: Optional[List[dict]] = None,
    active_title: str = "",
) -> VideoInfo:
    """Extract video metadata, exact byte sizes, and direct CDN URLs via native TeraBox or yt-dlp."""
    proxies = config.get_proxies()
    url = normalize_video_page_url(url)

    # Native TeraBox Share & Streaming Engine (yt-dlp has no TeraBox extractor!)
    if is_terabox_url(url):
        tb = extract_terabox_info(
            url,
            chrome_cookies=chrome_cookies,
            chrome_ua=chrome_ua,
            sniffed_media=sniffed_media,
            active_title=active_title,
            proxies=proxies,
        )
        if tb.get("error") and not tb.get("formats"):
            return VideoInfo(url=url, title=tb.get("title") or "", error=str(tb["error"]))
        tb_opts: List[VideoFormatOption] = []
        for raw_f in tb.get("formats") or []:
            sz = int(raw_f.get("filesize") or 0)
            size_label = format_bytes(sz) if sz > 0 else "Stream"
            tb_opts.append(
                VideoFormatOption(
                    format_id=str(raw_f.get("format_id") or "terabox_best"),
                    label=f"{raw_f.get('idm_label') or 'MP4 file'}  •  {size_label}",
                    idm_label=str(raw_f.get("idm_label") or "MP4 file"),
                    ext=str(raw_f.get("ext") or "mp4"),
                    resolution=str(raw_f.get("resolution") or ""),
                    height=int(raw_f.get("height") or 0),
                    fps=int(raw_f.get("fps") or 0),
                    filesize=sz,
                    size_is_exact=bool(raw_f.get("size_is_exact")),
                    is_audio_only=False,
                    direct_url=str(raw_f.get("direct_url") or ""),
                    video_exact_size=int(raw_f.get("video_exact_size") or 0),
                    http_headers=dict(raw_f.get("http_headers") or {}),
                )
            )
        return VideoInfo(
            url=url,
            title=str(tb.get("title") or "TeraBox_Video"),
            uploader="TeraBox",
            duration=int(tb.get("duration") or 0),
            thumbnail=str(tb.get("thumbnail") or ""),
            formats=tb_opts,
        )

    if not HAS_YTDLP:
        return VideoInfo(
            url=url,
            title="",
            error="yt-dlp is not installed. Run: pip install yt-dlp",
        )

    url = resolve_facebook_share_url(url, ua=chrome_ua, cookies=chrome_cookies, proxies=proxies)

    base_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "js_runtimes": build_ytdlp_js_runtimes(),
    }
    if proxies:
        base_opts["proxy"] = proxies.get("https") or proxies.get("http")

    is_youtube = "youtube.com" in url.lower() or "youtu.be" in url.lower()

    # Build extraction attempts:
    # 1) Clean anonymous extraction (works fastest for public YouTube/Facebook Reels without cookie/HTML issues)
    # 2) Authenticated retry with Chrome's live Cookie + User-Agent if login-walled / friends-only / Facebook challenge
    extract_attempts: List[dict] = []
    opts_clean = dict(base_opts)
    if chrome_ua and not is_youtube:
        opts_clean["http_headers"] = {"User-Agent": chrome_ua}
    extract_attempts.append(opts_clean)

    if chrome_cookies:
        opts_auth = dict(base_opts)
        auth_hdrs: Dict[str, str] = {"Cookie": chrome_cookies}
        if chrome_ua:
            auth_hdrs["User-Agent"] = chrome_ua
        if not is_youtube:
            auth_hdrs["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            auth_hdrs["Sec-Fetch-Mode"] = "navigate"
        opts_auth["http_headers"] = auth_hdrs
        extract_attempts.append(opts_auth)

    try:
        info = None
        last_err: Optional[Exception] = None
        for att_opts in extract_attempts:
            try:
                with yt_dlp.YoutubeDL(att_opts) as ydl:
                    cand = ydl.extract_info(url, download=False)
                if cand and (cand.get("formats") or cand.get("url")):
                    info = cand
                    last_err = None
                    break
                if cand and info is None:
                    info = cand
            except Exception as exc:
                last_err = exc
                continue

        if not info:
            if last_err is not None:
                raise last_err
            return VideoInfo(url=url, title="", error="No media information found.")

        raw_title = re.sub(r"\s+", " ", str(info.get("title") or "video")).strip()
        title = raw_title or "video"
        uploader = str(info.get("uploader") or info.get("channel") or "")
        duration = int(info.get("duration") or 0)
        thumbnail = str(info.get("thumbnail") or "")
        top_headers = dict(info.get("http_headers") or {})
        # Strip facebook.com page cookies from direct fbcdn.net stream headers (fbcdn uses signed URL params)
        top_headers.pop("Cookie", None)
        top_headers.pop("cookie", None)

        raw_formats = info.get("formats") or []
        best_m4a, best_any_audio = _pick_best_direct_audio(raw_formats)

        def _audio_meta(afmt: Optional[dict]) -> Tuple[str, str, int, bool, Dict[str, str]]:
            if not afmt:
                return "", "", 0, False, {}
            a_url = str(afmt.get("url") or "") if _is_direct_http_format(afmt) else ""
            a_sz, a_exact = _extract_exact_size_from_format(afmt)
            a_hdrs = dict(afmt.get("http_headers") or top_headers)
            return str(afmt.get("format_id") or "bestaudio"), a_url, a_sz, a_exact, a_hdrs

        m4a_id, m4a_url, m4a_sz, m4a_exact, m4a_hdrs = _audio_meta(best_m4a)
        any_id, any_url, any_sz, any_exact, any_hdrs = _audio_meta(best_any_audio)

        video_fmts = [
            f for f in raw_formats if f.get("vcodec") and f.get("vcodec") != "none"
        ]

        # CRITICAL: Strictly prefer direct HTTPS streams with EXACT byte size over HLS m3u8!
        def _sort_key(f: dict):
            h = int(f.get("height") or 0)
            is_http = 1 if _is_direct_http_format(f) else 0
            sz, exact = _extract_exact_size_from_format(f)
            ext = str(f.get("ext") or "").lower()
            vcodec = str(f.get("vcodec") or "").lower()
            fps = int(f.get("fps") or 0)
            tbr = float(f.get("tbr") or 0.0)
            # For <=1080p prefer standard H.264 MP4 (widest compatibility & exact size)
            prefer_mp4 = 1 if (h <= 1080 and ext == "mp4") else 0
            prefer_avc = 1 if (h <= 1080 and ("avc" in vcodec or "h264" in vcodec)) else 0
            return (h, is_http, 1 if exact else 0, fps >= 48, prefer_mp4, prefer_avc, tbr, sz)

        video_fmts.sort(key=_sort_key, reverse=True)

        options: List[VideoFormatOption] = []
        seen_heights = set()
        for f in video_fmts:
            height = int(f.get("height") or 0)
            if height <= 0 or height in seen_heights:
                continue
            seen_heights.add(height)

            raw_ext = str(f.get("ext") or "mp4").lower()
            fps = int(f.get("fps") or 0)
            v_sz, v_exact = _extract_exact_size_from_format(f)
            is_direct = _is_direct_http_format(f)
            acodec = str(f.get("acodec") or "none")
            vcodec = str(f.get("vcodec") or "")
            f_hdrs = dict(f.get("http_headers") or top_headers)

            if raw_ext in ("mp4", "m4v"):
                out_ext = "mp4"
            elif height >= 1440 or raw_ext == "webm":
                out_ext = "mkv"
            else:
                out_ext = raw_ext

            if acodec == "none":
                # Pick container-compatible audio stream (M4A for MP4, best Opus/M4A for MKV)
                if out_ext == "mp4" and m4a_url:
                    a_fid, a_url, a_sz, a_exact = m4a_id, m4a_url, m4a_sz, m4a_exact
                else:
                    a_fid, a_url, a_sz, a_exact = any_id, any_url, any_sz, any_exact

                fmt_id = f"{f['format_id']}+{a_fid or 'bestaudio'}/best[height<={height}]"
                direct_v = str(f.get("url") or "") if is_direct else ""
                direct_a = a_url if is_direct else ""
                total_est = (v_sz + a_sz) if (v_sz > 0 and a_sz > 0) else v_sz
                exact_flag = v_exact and (a_exact if direct_a else True)
                note = "HD Video + Audio" if height >= 720 else "Video + Audio"
            else:
                fmt_id = str(f["format_id"])
                direct_v = str(f.get("url") or "") if is_direct else ""
                direct_a = ""
                a_sz = 0
                total_est = v_sz
                if total_est <= 0 and duration > 0:
                    tbr_kbps = float(f.get("tbr") or 0.0)
                    if tbr_kbps > 0:
                        total_est = int((tbr_kbps * 1000.0 / 8.0) * duration)
                exact_flag = v_exact
                note = "Direct Video + Audio"

            idm_lbl = build_idm_quality_label(out_ext, height, fps, is_audio=False)
            fps_str = f" {fps}fps" if fps >= 48 else ""

            options.append(
                VideoFormatOption(
                    format_id=fmt_id,
                    label=f"{height}p{fps_str} ({out_ext.upper()}) — {note}",
                    idm_label=idm_lbl,
                    ext=out_ext,
                    resolution=f"{height}p",
                    height=height,
                    fps=fps,
                    filesize=total_est,
                    size_is_exact=exact_flag,
                    vcodec=vcodec.split(".")[0],
                    acodec=acodec.split(".")[0],
                    direct_url=direct_v,
                    direct_audio_url=direct_a,
                    video_exact_size=v_sz if v_exact else 0,
                    audio_exact_size=a_sz if (direct_a and a_sz > 0) else 0,
                    http_headers=f_hdrs,
                )
            )

        if not options:
            fallback_ext = str(info.get("ext") or "mp4")
            sz0, ex0 = _extract_exact_size_from_format(info)
            direct0 = str(info.get("url") or "") if _is_direct_http_format(info) else ""
            options.append(
                VideoFormatOption(
                    format_id="bestvideo+bestaudio/best",
                    label=f"Best Quality ({fallback_ext.upper()})",
                    idm_label=f"{fallback_ext.upper()} file, best quality",
                    ext=fallback_ext,
                    resolution="Best",
                    filesize=sz0,
                    size_is_exact=ex0,
                    vcodec="auto",
                    acodec="auto",
                    direct_url=direct0,
                    video_exact_size=sz0 if ex0 else 0,
                    http_headers=top_headers,
                )
            )

        # Audio-only option using exact M4A direct stream when available
        aud_url = m4a_url or any_url
        aud_sz = m4a_sz or any_sz
        aud_exact = m4a_exact if m4a_url else any_exact
        aud_fid = m4a_id if m4a_url else (any_id or "bestaudio/best")
        options.append(
            VideoFormatOption(
                format_id=aud_fid,
                label="Audio Only (Best Quality M4A)",
                idm_label=build_idm_quality_label("m4a", 0, 0, is_audio=True),
                ext="m4a",
                resolution="Audio",
                height=0,
                fps=0,
                filesize=aud_sz,
                size_is_exact=aud_exact,
                vcodec="none",
                acodec="m4a",
                is_audio_only=True,
                direct_url=aud_url,
                video_exact_size=aud_sz if aud_exact else 0,
                http_headers=m4a_hdrs or any_hdrs or top_headers,
            )
        )

        return VideoInfo(
            url=url,
            title=title,
            uploader=uploader,
            duration=duration,
            thumbnail=thumbnail,
            formats=options,
        )
    except Exception as exc:
        return VideoInfo(url=url, title="", error=str(exc))


def _extract_active_terabox_fid(url: str, sniffed_media: Optional[List[dict]] = None) -> str:
    for cand in [url] + [str((m or {}).get("url") or "") for m in (sniffed_media or [])]:
        if "/share/streaming" in cand.lower():
            try:
                qs = parse_qs(urlparse(cand).query)
                if qs.get("fid") and qs["fid"][0]:
                    return qs["fid"][0]
            except Exception:
                pass
    return ""


def fetch_video_info_cached(
    url: str,
    config: AppConfig,
    force_refresh: bool = False,
    chrome_streams: Optional[dict] = None,
    chrome_cookies: str = "",
    chrome_ua: str = "",
    sniffed_media: Optional[List[dict]] = None,
    active_title: str = "",
) -> VideoInfo:
    """Thread-safe cached wrapper around fetch_video_info for instant dropdowns & downloads."""
    clean_url = normalize_video_page_url(url)
    active_fid = _extract_active_terabox_fid(clean_url, sniffed_media) if is_terabox_url(clean_url) else ""
    cache_key = f"{clean_url}#fid={active_fid}" if active_fid else clean_url
    # TeraBox signed streaming/dlink tokens expire faster (~3 min TTL vs 10 min for YouTube)
    ttl = 180.0 if is_terabox_url(clean_url) else _CACHE_TTL_SECONDS
    now = time.monotonic()

    with _CACHE_LOCK:
        if not force_refresh and cache_key in _FORMAT_CACHE:
            ts, cached = _FORMAT_CACHE[cache_key]
            if now - ts <= ttl and not cached.error:
                if chrome_streams or chrome_cookies or chrome_ua:
                    apply_chrome_streams_to_info(cached, chrome_streams, chrome_cookies, chrome_ua)
                return cached
        url_lock = _INFLIGHT_LOCKS.setdefault(cache_key, threading.Lock())

    with url_lock:
        with _CACHE_LOCK:
            if not force_refresh and cache_key in _FORMAT_CACHE:
                ts, cached = _FORMAT_CACHE[cache_key]
                if time.monotonic() - ts <= ttl and not cached.error:
                    if chrome_streams or chrome_cookies or chrome_ua:
                        apply_chrome_streams_to_info(cached, chrome_streams, chrome_cookies, chrome_ua)
                    return cached

        result = fetch_video_info(
            clean_url,
            config,
            chrome_cookies=chrome_cookies,
            chrome_ua=chrome_ua,
            sniffed_media=sniffed_media,
            active_title=active_title,
        )
        if not result.error and (chrome_streams or chrome_cookies or chrome_ua):
            apply_chrome_streams_to_info(result, chrome_streams, chrome_cookies, chrome_ua)
        with _CACHE_LOCK:
            if not result.error:
                _FORMAT_CACHE[cache_key] = (time.monotonic(), result)
                if cache_key != clean_url:
                    _FORMAT_CACHE[clean_url] = (time.monotonic(), result)
            _INFLIGHT_LOCKS.pop(cache_key, None)
        return result


class VideoDownloadWorker:
    """High-speed 8-connection Video Downloader with exact locked file size & lossless FFmpeg mux.

    Fast Path (IDM-grade):
      - Reuses cached direct HTTPS video (+ optional audio) CDN URLs -> starts in <200ms!
      - Downloads video across N-1 parallel byte-range connections + audio on connection N
        simultaneously -> ALL 8 blue segments fill at full IDM speed!
      - Exact fixed file size (video_exact_size + audio_exact_size) — NEVER fluctuates!
      - True byte-accurate Pause & Resume across restarts.
      - Lossless `ffmpeg -c copy` merge during classic IDM "Rebuilding file..." phase.

    Safe Fallback Path:
      - If direct URLs are HLS-only, missing FFmpeg for DASH muxing, or CDN returns 403/410,
        automatically falls back to yt-dlp while locking `total_size` so it never bounces!
    """

    CHUNK_SIZE = STREAM_READ_CHUNK  # 256 KB direct raw socket reads
    RANGE_BURST_BYTES = 6 * 1024 * 1024  # 6 MB Keep-Alive bursts for generic CDNs
    YT_RANGE_BURST_BYTES = 10 * 1024 * 1024  # 10 MB `&range=` bursts matching Chrome/Real IDM on YouTube GGC!
    TB_P2SP_BURST_BYTES = 2 * 1024 * 1024  # 2 MB P2SP Keep-Alive Range bursts (matches TeraBridge PCS client)
    TB_ANTI_THROTTLE_BURST_BYTES = 256 * 1024  # 256 KB burst window if an edge enforces limit_rate_after
    YT_MAX_CONNECTIONS = 8  # Real IDM's 8-conn sweet spot on googlevideo.com (avoids 16-socket per-IP throttle)
    TB_MAX_CONNECTIONS = 8  # 8 dedicated Chrome-TLS sockets striped across TeraBox CDN mirrors (avoids 16-SYN tarpit)
    MIN_SEGMENT_SIZE = 256 * 1024
    MIN_STEAL_REMAINING = 2 * 1024 * 1024  # Split slow video segments when >= 2 MB remains

    def __init__(
        self,
        item: DownloadItem,
        config: AppConfig,
        on_progress: Callable[[DownloadItem], None],
        on_complete: Callable[[DownloadItem], None],
        on_error: Callable[[DownloadItem, str], None],
        on_paused: Callable[[DownloadItem], None],
        global_limiter: Optional[TokenBucketLimiter] = None,
    ) -> None:
        self.item = item
        self.config = config
        self.global_limiter = global_limiter or TokenBucketLimiter()
        self.local_limiter = TokenBucketLimiter()
        self.on_progress = on_progress
        self.on_complete = on_complete
        self.on_error = on_error
        self.on_paused = on_paused

        self._lock = threading.RLock()
        self._tb_refresh_lock = threading.Lock()
        self._tb_last_refresh_ts: float = 0.0
        self._stop_event = threading.Event()
        self._pause_requested = False
        self._thread: Optional[threading.Thread] = None
        self._fatal_error: str = ""
        self._need_ytdlp_fallback: bool = False
        self._speed_samples: Deque[Tuple[float, int]] = deque()
        self._apply_local_limit()

    def _apply_local_limit(self) -> None:
        if self.item.speed_limit_enabled and self.item.speed_limit_kbps > 0:
            self.local_limiter.set_limit_kbps(self.item.speed_limit_kbps)
        else:
            self.local_limiter.set_limit_kbps(0)

    def update_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.item.speed_limit_enabled = enabled
        self.item.speed_limit_kbps = max(0, int(kbps))
        self._apply_local_limit()

    @property
    def temp_folder(self) -> Path:
        folder = Path(self.config.get("temp_dir")) / self.item.id
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _part_path(self, seg: SegmentState) -> Path:
        return self.temp_folder / f"part_{seg.stream_role}_{seg.index:03d}.part"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._pause_requested = False
        self._fatal_error = ""
        self._need_ytdlp_fallback = False
        self._thread = threading.Thread(
            target=self._run, name=f"FastVideoWorker-{self.item.id}", daemon=True
        )
        self._thread.start()

    def pause(self) -> None:
        self._pause_requested = True
        self._stop_event.set()

    def cancel(self) -> None:
        self._pause_requested = False
        self._stop_event.set()

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def _resolve_cached_streams(self) -> None:
        """Populate direct_video_url / direct_audio_url instantly from cache if missing."""
        if self.item.direct_video_url:
            return
        cached = get_cached_video_info(self.item.url)
        if not cached:
            return
        fmt = cached.find_format(self.item.yt_format_id)
        if not fmt and cached.formats:
            fmt = cached.formats[0]
        if fmt and fmt.direct_url:
            self.item.direct_video_url = fmt.direct_url
            self.item.direct_audio_url = fmt.direct_audio_url
            if fmt.video_exact_size > 0:
                self.item.video_exact_size = fmt.video_exact_size
            if fmt.audio_exact_size > 0:
                self.item.audio_exact_size = fmt.audio_exact_size
            if fmt.http_headers:
                if is_terabox_url(self.item.url) or fmt.http_headers.get("X-TurboIDM-P2SP") == "1":
                    merged = dict(self.item.headers or {})
                    merged.update(fmt.http_headers)
                else:
                    merged = dict(fmt.http_headers)
                    merged.update(self.item.headers or {})
                self.item.headers = merged

    def _probe_exact_stream_size(self, stream_url: str) -> Tuple[int, bool]:
        """Quickly probe exact Content-Length & Range support of a direct CDN stream."""
        res = probe_url(
            stream_url,
            headers=self.item.headers,
            proxies=self.config.get_proxies(),
            timeout=int(self.config.get("connect_timeout", 15)),
            verify_ssl=bool(self.config.get("verify_ssl", True)),
            user_agent=self.config.get("user_agent", ""),
        )
        if res.error and res.status_code in (403, 410):
            return -1, False  # Signal expired URL
        return res.total_size, res.resume_capable

    def _run(self) -> None:
        try:
            self.item.status = DownloadStatus.CONNECTING
            self.item.error_message = ""
            self.item.last_try_at = time.time()
            self.on_progress(self.item)

            # 1. Try instant cached direct stream URLs first (0ms wait!)
            self._resolve_cached_streams()

            # 2. If still no direct URL and we haven't extracted yet, extract once via cache
            if not self.item.direct_video_url and (HAS_YTDLP or is_terabox_url(self.item.url)):
                ck = str((self.item.headers or {}).get("Cookie") or "")
                ua = str((self.item.headers or {}).get("User-Agent") or "")
                info = fetch_video_info_cached(
                    self.item.url, self.config, chrome_cookies=ck, chrome_ua=ua
                )
                if not info.error:
                    fmt = info.find_format(self.item.yt_format_id) or (
                        info.formats[0] if info.formats else None
                    )
                    if fmt and fmt.direct_url:
                        self.item.direct_video_url = fmt.direct_url
                        self.item.direct_audio_url = fmt.direct_audio_url
                        self.item.video_exact_size = fmt.video_exact_size
                        self.item.audio_exact_size = fmt.audio_exact_size
                        if self.item.total_size <= 0 and fmt.filesize > 0:
                            self.item.total_size = fmt.filesize
                        if fmt.http_headers:
                            if is_terabox_url(self.item.url) or fmt.http_headers.get("X-TurboIDM-P2SP") == "1":
                                merged = dict(self.item.headers or {})
                                merged.update(fmt.http_headers)
                            else:
                                merged = dict(fmt.http_headers)
                                merged.update(self.item.headers or {})
                            self.item.headers = merged

            if self._stop_event.is_set():
                self._finish_paused()
                return

            has_dash_audio = bool(self.item.direct_audio_url)
            ffmpeg_exe = get_ffmpeg_executable()

            # Auto-upgrade legacy/non-P2SP TeraBox `terabox_dlink_*` queue items onto
            # Official PCS `locatedownload` P2SP mirrors (preserving `.part` progress if same size)!
            is_tb_p2sp_ready = str((self.item.headers or {}).get("X-TurboIDM-P2SP") or "") == "1"
            if (
                is_terabox_url(self.item.url)
                and not is_hls_like_url(self.item.direct_video_url or "")
                and not is_tb_p2sp_ready
            ):
                ck = str((self.item.headers or {}).get("Cookie") or "")
                ua = str((self.item.headers or {}).get("User-Agent") or "")
                if "dubox;p2sp" in ua.lower():
                    ua = ""
                rescued_info = fetch_video_info_cached(
                    self.item.url,
                    self.config,
                    force_refresh=True,
                    chrome_cookies=ck,
                    chrome_ua=ua,
                )
                p2sp_cands = [
                    f
                    for f in rescued_info.formats
                    if not is_hls_like_url(f.direct_url or "")
                    and (f.http_headers or {}).get("X-TurboIDM-P2SP") == "1"
                ]
                hls_cands = [
                    f for f in rescued_info.formats if is_hls_like_url(f.direct_url or "")
                ]
                dlink_cands = [
                    f for f in rescued_info.formats if not is_hls_like_url(f.direct_url or "")
                ]
                if p2sp_cands:
                    chosen_p2sp = p2sp_cands[0]
                    same_size = (
                        self.item.video_exact_size > 0
                        and chosen_p2sp.video_exact_size == self.item.video_exact_size
                    )
                    self.item.yt_format_id = chosen_p2sp.format_id
                    self.item.direct_video_url = chosen_p2sp.direct_url
                    if chosen_p2sp.video_exact_size > 0:
                        self.item.video_exact_size = chosen_p2sp.video_exact_size
                        self.item.total_size = chosen_p2sp.video_exact_size
                    if chosen_p2sp.http_headers:
                        merged_h = dict(self.item.headers or {})
                        merged_h.update(chosen_p2sp.http_headers)
                        self.item.headers = merged_h
                    if not same_size or len(self.item.segments) > self.TB_MAX_CONNECTIONS:
                        shutil.rmtree(self.temp_folder, ignore_errors=True)
                        self.item.segments = []
                        self.item.downloaded_size = 0
                elif hls_cands and self.item.downloaded_size < 20 * 1024 * 1024:
                    chosen_hls = hls_cands[0]
                    self.item.yt_format_id = chosen_hls.format_id
                    self.item.direct_video_url = chosen_hls.direct_url
                    self.item.video_exact_size = chosen_hls.video_exact_size
                    if chosen_hls.filesize > 0:
                        self.item.total_size = chosen_hls.filesize
                    if self.item.filename and not self.item.filename.lower().endswith(".mp4"):
                        stem_r, _ = split_filename_ext(self.item.filename)
                        if stem_r:
                            self.item.filename = sanitize_filename(f"{stem_r}.mp4")
                    if chosen_hls.http_headers:
                        merged_h = dict(self.item.headers or {})
                        merged_h.update(chosen_hls.http_headers)
                        self.item.headers = merged_h
                    shutil.rmtree(self.temp_folder, ignore_errors=True)
                    self.item.segments = []
                    self.item.downloaded_size = 0
                elif dlink_cands:
                    chosen_dl = dlink_cands[0]
                    same_size = (
                        self.item.video_exact_size > 0
                        and chosen_dl.video_exact_size == self.item.video_exact_size
                    )
                    self.item.direct_video_url = chosen_dl.direct_url
                    if chosen_dl.video_exact_size > 0:
                        self.item.video_exact_size = chosen_dl.video_exact_size
                        self.item.total_size = chosen_dl.video_exact_size
                    if chosen_dl.http_headers:
                        merged_h = dict(self.item.headers or {})
                        merged_h.update(chosen_dl.http_headers)
                        self.item.headers = merged_h
                    if not same_size or (
                        self.item.downloaded_size < 16 * 1024 * 1024
                        and len(self.item.segments) > self.TB_MAX_CONNECTIONS
                    ):
                        shutil.rmtree(self.temp_folder, ignore_errors=True)
                        self.item.segments = []
                        self.item.downloaded_size = 0

            effective_stream_url = self.item.direct_video_url or self.item.url

            # Native Parallel HLS (.m3u8 / TeraBox `/share/streaming`) Engine!
            # Handles extensionless HLS URLs & signed `.ts` segments that yt-dlp cannot parse,
            # downloading across up to 12 parallel connections + lossless FFmpeg MP4 muxing!
            if not has_dash_audio and is_hls_like_url(effective_stream_url):
                hls_ok = self._run_native_hls_segmented(effective_stream_url, ffmpeg_exe)
                if hls_ok or self._stop_event.is_set():
                    return
                if HAS_YTDLP and not is_terabox_url(effective_stream_url):
                    self._fatal_error = ""
                    self._run_ytdlp_fallback(ffmpeg_exe)
                    return
                if self._fatal_error:
                    raise RuntimeError(self._fatal_error)
                raise RuntimeError("Failed to download HLS stream.")

            # Use blazing-fast 8-connection segmented direct download if:
            # - We have a direct HTTPS video URL, AND
            # - Either it's a single stream (progressive/audio) OR we have ffmpeg to mux video+audio!
            can_fast_path = bool(self.item.direct_video_url) and (
                not has_dash_audio or bool(ffmpeg_exe)
            )

            if can_fast_path:
                ok = self._run_fast_segmented(ffmpeg_exe)
                if ok or self._stop_event.is_set():
                    return
                # If direct URL actually returned an `#EXTM3U` playlist, run Native Parallel HLS!
                if self._need_ytdlp_fallback and self._probe_looks_like_hls(self.item.direct_video_url):
                    self._need_ytdlp_fallback = False
                    self._fatal_error = ""
                    if self._run_native_hls_segmented(self.item.direct_video_url, ffmpeg_exe):
                        return
                # If expired URL / 403 before progress, transparently fall back to yt-dlp!
                if self._need_ytdlp_fallback and HAS_YTDLP and not is_terabox_url(self.item.url):
                    self._fatal_error = ""
                    self._run_ytdlp_fallback(ffmpeg_exe)
                    return
                if self._fatal_error:
                    raise RuntimeError(self._fatal_error)
            else:
                self._run_ytdlp_fallback(ffmpeg_exe)

        except Exception as exc:
            if self._pause_requested:
                self._finish_paused()
                return
            self.item.status = DownloadStatus.ERROR
            self.item.speed = 0.0
            self.item.eta_seconds = -1.0
            self.item.error_message = str(exc)
            self.on_progress(self.item)
            self.on_error(self.item, str(exc))

    def _run_fast_segmented(self, ffmpeg_exe: Optional[str]) -> bool:
        """Download direct HTTPS video (+ optional audio) across N parallel connections."""
        v_url = self.item.direct_video_url
        a_url = self.item.direct_audio_url

        # Ensure EXACT fixed byte sizes (never estimated / never fluctuating!)
        if self.item.video_exact_size <= 0:
            v_sz, v_res = self._probe_exact_stream_size(v_url)
            if v_sz <= 0:
                self._need_ytdlp_fallback = True
                return False
            self.item.video_exact_size = v_sz
            self.item.resume_capable = v_res
        else:
            self.item.resume_capable = True

        if a_url and self.item.audio_exact_size <= 0:
            a_sz, _ = self._probe_exact_stream_size(a_url)
            if a_sz <= 0:
                self._need_ytdlp_fallback = True
                return False
            self.item.audio_exact_size = a_sz

        # Lock exact combined byte size (NEVER jumps up or down!)
        exact_total = self.item.video_exact_size + (self.item.audio_exact_size if a_url else 0)
        self.item.total_size = exact_total

        if self._stop_event.is_set():
            self._finish_paused()
            return False

        self._prepare_media_segments(has_audio=bool(a_url))

        self.item.status = DownloadStatus.DOWNLOADING
        self._speed_samples.clear()
        self._speed_samples.append((time.monotonic(), self._sum_downloaded()))
        self.on_progress(self.item)

        is_tb_direct = is_terabox_cdn_url(v_url or "") or is_terabox_url(self.item.url)

        # Launch ALL connections (video segments + audio segment!)
        # Stagger TeraBox direct connections slightly (`85ms`) so CDN firewall never SYN-tarpits sockets!
        threads: List[threading.Thread] = []
        for idx_t, seg in enumerate(list(self.item.segments)):
            if seg.finished:
                continue
            if is_tb_direct and idx_t > 0 and not self._stop_event.is_set():
                time.sleep(0.085)
            t = threading.Thread(
                target=self._media_worker_loop,
                args=(seg, v_url, a_url),
                daemon=True,
            )
            threads.append(t)
            t.start()

        while any(t.is_alive() for t in threads):
            self._update_metrics()
            self.on_progress(self.item)
            time.sleep(0.25)

        for t in threads:
            t.join()

        self._update_metrics()

        if self._stop_event.is_set():
            if self._pause_requested:
                self._finish_paused()
            return False

        if self._need_ytdlp_fallback:
            return False

        if self._fatal_error:
            return False

        with self._lock:
            incomplete = [s for s in self.item.segments if not s.finished]
        if incomplete:
            self._fatal_error = f"{len(incomplete)} media segment(s) incomplete."
            return False

        # Classic IDM "Rebuilding file..." phase (merge segments + optional lossless FFmpeg mux)
        self.item.status = DownloadStatus.REBUILDING
        self.item.speed = 0.0
        self.item.eta_seconds = 0.0
        self.on_progress(self.item)
        try:
            self._rebuild_and_mux(has_audio=bool(a_url), ffmpeg_exe=ffmpeg_exe)
        except Exception as mux_exc:
            if HAS_YTDLP:
                # Self-healing fallback: if direct CDN chunks failed container muxing, let yt-dlp finish cleanly!
                shutil.rmtree(self.temp_folder, ignore_errors=True)
                self._need_ytdlp_fallback = True
                return False
            raise mux_exc

        shutil.rmtree(self.temp_folder, ignore_errors=True)

        final_size = (
            os.path.getsize(self.item.full_path)
            if os.path.exists(self.item.full_path)
            else self.item.total_size
        )
        self.item.total_size = final_size
        self.item.downloaded_size = final_size
        self.item.status = DownloadStatus.COMPLETE
        self.item.speed = 0.0
        self.item.eta_seconds = 0.0
        self.item.completed_at = time.time()
        self.on_progress(self.item)
        self.on_complete(self.item)
        self._trigger_terabox_cleanup()
        return True

    def _prepare_media_segments(self, has_audio: bool) -> None:
        """Create N parallel byte-range segments (or reconcile existing .part files on resume)."""
        with self._lock:
            if self.item.segments:
                # Reconcile existing .part files on disk for byte-accurate resume
                for seg in self.item.segments:
                    part = self._part_path(seg)
                    on_disk = part.stat().st_size if part.exists() else 0
                    seg_total = seg.total_bytes
                    if seg_total > 0 and on_disk > seg_total:
                        with open(part, "r+b") as fh:
                            fh.truncate(seg_total)
                        on_disk = seg_total
                    seg.downloaded = on_disk
                    seg.finished = seg_total > 0 and on_disk >= seg_total
                    seg.status = "Finished" if seg.finished else "Connecting..."
                self.item.downloaded_size = self._sum_downloaded()
                return

            shutil.rmtree(self.temp_folder, ignore_errors=True)
            self.temp_folder.mkdir(parents=True, exist_ok=True)
            self.item.segments = []

            desired = max(1, min(32, int(self.item.num_connections or 8)))
            if is_googlevideo_url(self.item.direct_video_url or ""):
                desired = min(desired, self.YT_MAX_CONNECTIONS)
            elif is_terabox_cdn_url(self.item.direct_video_url or "") or is_terabox_url(self.item.url):
                desired = min(desired, self.TB_MAX_CONNECTIONS)
            v_size = self.item.video_exact_size
            a_size = self.item.audio_exact_size if has_audio else 0

            if has_audio and a_size > 0:
                v_conns = max(1, desired - 1)
                v_conns = min(v_conns, max(1, v_size // self.MIN_SEGMENT_SIZE))
            else:
                v_conns = max(1, min(desired, max(1, v_size // self.MIN_SEGMENT_SIZE)))

            # Video segments (indices 0 .. v_conns-1)
            base = v_size // v_conns
            offset = 0
            for i in range(v_conns):
                end = v_size - 1 if i == v_conns - 1 else offset + base - 1
                self.item.segments.append(
                    SegmentState(
                        index=i,
                        start_byte=offset,
                        end_byte=end,
                        downloaded=0,
                        status="Connecting...",
                        stream_role="video",
                        visual_offset=0,
                    )
                )
                offset = end + 1

            # Audio segment (downloads simultaneously alongside video segments!)
            if has_audio and a_size > 0:
                self.item.segments.append(
                    SegmentState(
                        index=v_conns,
                        start_byte=0,
                        end_byte=a_size - 1,
                        downloaded=0,
                        status="Connecting...",
                        stream_role="audio",
                        visual_offset=v_size,
                    )
                )

            self.item.downloaded_size = 0

    def _get_terabox_mirror_pool(self, stream_url: str) -> List[str]:
        """Extract verified TeraBox CDN mirrors (`X-TurboIDM-Mirror-Pool`) for multi-mirror striping."""
        raw_pool = str((self.item.headers or {}).get("X-TurboIDM-Mirror-Pool") or "").strip()
        urls: List[str] = []
        if raw_pool:
            try:
                parsed_pool = json.loads(raw_pool)
                if isinstance(parsed_pool, list):
                    for u in parsed_pool:
                        if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in urls:
                            urls.append(u)
            except Exception:
                pass
        if stream_url and stream_url not in urls:
            urls.append(stream_url)
        return urls

    def _trigger_terabox_cleanup(self) -> None:
        """Remove temporary `/TurboIDM_Cache/...` cloud file asynchronously after 100% completion."""
        hdrs = self.item.headers or {}
        cleanup_path = str(hdrs.get("X-TurboIDM-Cleanup-Path") or "").strip()
        if not cleanup_path:
            return
        home_origin = str(hdrs.get("X-TurboIDM-Home-Origin") or "").strip()
        cookie_str = str(hdrs.get("Cookie") or "").strip()
        cleanup_terabox_cache_file_async(
            cleanup_path,
            home_origin,
            cookie_str,
            proxies=self.config.get_proxies(),
        )

    def _refresh_terabox_mirrors(self) -> List[str]:
        """Thread-safe mid-download refresher for expired 401/403/410 TeraBox P2SP URLs."""
        with self._tb_refresh_lock:
            now = time.monotonic()
            if (now - self._tb_last_refresh_ts) < 6.0:
                return self._get_terabox_mirror_pool(self.item.direct_video_url or "")
            self._tb_last_refresh_ts = now
            hdrs = dict(self.item.headers or {})
            src_page = str(hdrs.get("X-TurboIDM-Source-Page") or self.item.url or "").strip()
            fresh_urls, fresh_hdrs = refresh_terabox_p2sp_links(
                src_page,
                headers=hdrs,
                proxies=self.config.get_proxies(),
            )
            if fresh_urls:
                with self._lock:
                    self.item.direct_video_url = fresh_urls[0]
                    if fresh_hdrs:
                        merged = dict(self.item.headers or {})
                        merged.update(fresh_hdrs)
                        self.item.headers = merged
                return fresh_urls
            return []

    def _media_worker_loop(self, initial_seg: SegmentState, v_url: str, a_url: str) -> None:
        """Download assigned segment, then dynamically steal work from slow video segments!"""
        proxies = self.config.get_proxies()
        session = create_turbo_session(proxies=proxies, pool_size=8)
        cffi_sess = None
        is_tb = is_terabox_cdn_url(v_url or "") or is_terabox_url(self.item.url)
        v_host = (urlparse(v_url or "").hostname or "").lower()
        if is_tb and HAS_CURL_CFFI and v_host not in ("127.0.0.1", "localhost", "::1"):
            try:
                cffi_sess = cffi_requests.Session(impersonate="chrome")
                if proxies:
                    cffi_sess.proxies.update(proxies)
            except Exception:
                cffi_sess = None
        seg: Optional[SegmentState] = initial_seg
        try:
            while seg is not None and not self._stop_event.is_set():
                target_url = a_url if seg.stream_role == "audio" else v_url
                ok = self._download_media_segment(seg, target_url, session, cffi_sess=cffi_sess)
                if not ok or self._stop_event.is_set():
                    return
                # Fast connection (or finished audio thread) jumps in to help slow video segments!
                seg = self._steal_video_work()
        finally:
            session.close()
            if cffi_sess is not None:
                try:
                    cffi_sess.close()
                except Exception:
                    pass

    def _steal_video_work(self) -> Optional[SegmentState]:
        """Split the largest remaining active video segment in half so fast workers saturate the line."""
        with self._lock:
            max_segments = max(24, int(self.item.num_connections or 16) * 2)
            if len(self.item.segments) >= max_segments:
                return None
            victim: Optional[SegmentState] = None
            best_rem = 0
            for s in self.item.segments:
                if s.stream_role == "video" and not s.finished and s.end_byte >= 0:
                    rem = s.remaining
                    if rem > best_rem:
                        best_rem = rem
                        victim = s
            if victim is None or best_rem < self.MIN_STEAL_REMAINING:
                return None

            cur_pos = victim.start_byte + victim.downloaded
            half = (victim.end_byte - cur_pos) // 2
            if half < self.MIN_SEGMENT_SIZE:
                return None
            split_point = cur_pos + half
            old_end = victim.end_byte
            victim.end_byte = split_point

            new_seg = SegmentState(
                index=len(self.item.segments),
                start_byte=split_point + 1,
                end_byte=old_end,
                downloaded=0,
                status="Connecting...",
                stream_role="video",
                visual_offset=0,
            )
            self.item.segments.append(new_seg)
            return new_seg

    def _download_media_segment(
        self,
        seg: SegmentState,
        stream_url: str,
        session: requests.Session,
        cffi_sess=None,
    ) -> bool:
        max_retries = int(self.config.get("max_retries", 5))
        attempt = 0
        mirror_rot = 0
        is_yt_cdn = is_googlevideo_url(stream_url)
        is_fb_cdn = "fbcdn.net" in (urlparse(stream_url).hostname or "").lower()
        is_tb_cdn = not is_yt_cdn and not is_fb_cdn and (
            is_terabox_cdn_url(stream_url)
            or is_terabox_url(self.item.url)
            or bool((self.item.headers or {}).get("X-TurboIDM-Mirror-Pool"))
        )
        is_tb_p2sp = is_tb_cdn and (
            str((self.item.headers or {}).get("X-TurboIDM-P2SP") or "") == "1"
            or "dubox;p2sp" in str((self.item.headers or {}).get("User-Agent") or "").lower()
        )
        tb_mirrors = self._get_terabox_mirror_pool(stream_url) if is_tb_cdn else [stream_url]
        tb_burst_size = self.TB_P2SP_BURST_BYTES
        use_yt_query_range = is_yt_cdn
        burst_size = self.YT_RANGE_BURST_BYTES if is_yt_cdn else self.RANGE_BURST_BYTES
        # Never forward internal `X-TurboIDM-*` metadata headers to external CDNs!
        base_headers = {
            k: v
            for k, v in (self.item.headers or {}).items()
            if v and not k.lower().startswith("x-turboidm-")
        }
        if is_fb_cdn:
            # fbcdn.net authenticates via signed query params; cross-domain facebook.com cookies can cause 400/403
            base_headers.pop("Cookie", None)
            base_headers.pop("cookie", None)
        if is_tb_p2sp:
            base_headers["User-Agent"] = P2SP_UA
        else:
            ua = self.config.get("user_agent", "")
            if ua and not any(k.lower() == "user-agent" for k in base_headers):
                base_headers["User-Agent"] = ua
        base_headers["Accept-Encoding"] = "identity"
        base_headers["Connection"] = "keep-alive"
        if is_yt_cdn:
            base_headers.setdefault("Origin", "https://www.youtube.com")
            base_headers.setdefault("Referer", "https://www.youtube.com/")
        elif is_tb_p2sp:
            # Native P2SP client request signature — do NOT add Chrome `Sec-Fetch-*` headers!
            base_headers.setdefault("Accept", "*/*")
            for k_rm in list(base_headers.keys()):
                if k_rm.lower().startswith("sec-fetch-") or k_rm.lower().startswith("sec-ch-"):
                    base_headers.pop(k_rm, None)
        elif is_tb_cdn:
            base_headers.setdefault("Accept", "*/*")
            base_headers.setdefault("Accept-Language", "en-US,en;q=0.9")
            base_headers.setdefault("Sec-Fetch-Dest", "video")
            base_headers.setdefault("Sec-Fetch-Mode", "no-cors")
            base_headers.setdefault("Sec-Fetch-Site", "cross-site")

        verify_ssl = bool(self.config.get("verify_ssl", True))
        conn_timeout = int(self.config.get("connect_timeout", 20))

        @contextlib.contextmanager
        def _open_segment_response(url_to_fetch: str, hdrs_to_send: Dict[str, str]):
            u_host = (urlparse(url_to_fetch).hostname or "").lower()
            if (
                is_tb_cdn
                and cffi_sess is not None
                and u_host not in ("127.0.0.1", "localhost", "::1")
            ):
                rc = cffi_sess.get(
                    url_to_fetch,
                    headers=hdrs_to_send,
                    timeout=(min(8, conn_timeout), max(25, conn_timeout)),
                    allow_redirects=True,
                    stream=True,
                    verify=verify_ssl,
                    http_version=CFFI_HTTP_V1_1,  # Dedicated HTTP/1.1 TCP socket per worker!
                )
                try:
                    yield rc
                finally:
                    try:
                        rc.close()
                    except Exception:
                        pass
            else:
                with session.get(
                    url_to_fetch,
                    headers=hdrs_to_send,
                    timeout=conn_timeout,
                    verify=verify_ssl,
                    allow_redirects=True,
                    stream=True,
                ) as rs:
                    yield rs

        part_file = self._part_path(seg)
        while not self._stop_event.is_set():
            with self._lock:
                if part_file.exists():
                    disk_sz = part_file.stat().st_size
                    if seg.total_bytes > 0 and disk_sz > seg.total_bytes:
                        with open(part_file, "r+b") as tfh:
                            tfh.truncate(seg.total_bytes)
                        disk_sz = seg.total_bytes
                    seg.downloaded = disk_sz
                if seg.downloaded >= seg.total_bytes and seg.total_bytes > 0:
                    seg.finished = True
                    seg.status = "Finished"
                    seg.speed = 0.0
                    return True
                range_start = seg.start_byte + seg.downloaded
                if is_tb_cdn:
                    # 2 MB Keep-Alive Range bursts (matching TeraBridge PCS client),
                    # stepping down to 256 KB burst windows if an edge enforces limit_rate_after!
                    range_end = min(seg.end_byte, range_start + tb_burst_size - 1)
                else:
                    range_end = min(seg.end_byte, range_start + burst_size - 1)

            try:
                if seg.downloaded == 0:
                    seg.status = (
                        "Connecting..." if attempt == 0 else f"Retrying ({attempt}/{max_retries})..."
                    )
                req_headers = dict(base_headers)
                if use_yt_query_range:
                    # Exact YouTube HTML5 player / Real IDM method: `&range=start-end` query param
                    # (NO HTTP Range header -> hits local ISP GGC edge cache at full line speed!)
                    req_url = build_googlevideo_range_url(stream_url, range_start, range_end)
                    req_headers.pop("Range", None)
                elif is_tb_cdn:
                    req_url = tb_mirrors[(seg.index + mirror_rot) % len(tb_mirrors)]
                    tb_host = (urlparse(req_url).hostname or "").lower()
                    if (
                        not is_tb_p2sp
                        and "baidupcs." in tb_host
                        and "ndus=" not in (req_headers.get("Cookie") or "")
                    ):
                        req_headers.pop("Cookie", None)
                        req_headers.pop("cookie", None)
                    req_headers["Range"] = f"bytes={range_start}-{range_end}"
                else:
                    req_url = stream_url
                    req_headers["Range"] = f"bytes={range_start}-{range_end}"

                rotated_for_speed = False
                with _open_segment_response(req_url, req_headers) as resp:
                    if resp.status_code in (400, 403) and use_yt_query_range:
                        # Seamlessly retry with standard HTTP Range header before failing
                        use_yt_query_range = False
                        continue

                    if is_tb_cdn and resp.status_code in (401, 403, 404, 410, 429, 502, 503, 504):
                        mirror_rot += 1
                        if mirror_rot < len(tb_mirrors):
                            continue
                        if resp.status_code in (401, 403, 410):
                            refreshed = self._refresh_terabox_mirrors()
                            if refreshed:
                                tb_mirrors = refreshed
                                mirror_rot = 0
                                base_headers = {
                                    k: v
                                    for k, v in (self.item.headers or {}).items()
                                    if v and not k.lower().startswith("x-turboidm-")
                                }
                                if is_tb_p2sp:
                                    base_headers["User-Agent"] = P2SP_UA
                                base_headers["Accept-Encoding"] = "identity"
                                base_headers["Connection"] = "keep-alive"
                                continue

                    if resp.status_code in (403, 410) and not is_tb_cdn:
                        # Expired or restricted YouTube CDN URL -> trigger seamless yt-dlp fallback
                        with self._lock:
                            if self._sum_downloaded() == 0:
                                self._need_ytdlp_fallback = True
                                self._stop_event.set()
                                return False
                        raise RuntimeError(f"HTTP {resp.status_code}")

                    if resp.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {resp.status_code}")

                    if not use_yt_query_range and range_start > 0 and resp.status_code == 200:
                        if is_tb_cdn and len(tb_mirrors) > 1 and mirror_rot < len(tb_mirrors):
                            mirror_rot += 1
                            continue
                        # Server ignored HTTP Range header and sent byte 0 -> switch to yt-dlp fallback cleanly
                        with self._lock:
                            self._need_ytdlp_fallback = True
                            self._stop_event.set()
                        return False

                    attempt = 0
                    seg.status = (
                        "Receiving audio..." if seg.stream_role == "audio" else "Receiving data..."
                    )
                    mode = "ab" if seg.downloaded > 0 and part_file.exists() else "wb"
                    last_tick = time.monotonic()
                    tick_bytes = 0
                    burst_expected = range_end - range_start + 1
                    burst_received = 0
                    slow_streak = 0

                    with open(part_file, mode, buffering=DISK_WRITE_BUFFER) as fh:
                        for chunk in iter_raw_chunks(resp, self.CHUNK_SIZE):
                            if self._stop_event.is_set():
                                seg.status = "Paused"
                                seg.speed = 0.0
                                return False
                            if not chunk:
                                continue

                            self.local_limiter.consume(len(chunk), self._stop_event)
                            self.global_limiter.consume(len(chunk), self._stop_event)
                            if self._stop_event.is_set():
                                seg.status = "Paused"
                                seg.speed = 0.0
                                return False

                            with self._lock:
                                allowed = min(
                                    seg.end_byte - (seg.start_byte + seg.downloaded) + 1,
                                    burst_expected - burst_received,
                                )
                                if allowed <= 0:
                                    break
                                if len(chunk) > allowed:
                                    chunk = chunk[:allowed]

                            fh.write(chunk)
                            written = len(chunk)
                            burst_received += written
                            tick_bytes += written
                            now = time.monotonic()
                            dt = now - last_tick
                            if dt >= 0.20:
                                inst = tick_bytes / dt
                                seg.speed = inst if seg.speed <= 0 else (seg.speed * 0.4 + inst * 0.6)
                                tick_bytes = 0
                                last_tick = now

                                # Anti-throttle burst breaker for TeraBox `limit_rate_after 256k; limit_rate 3760`:
                                # If socket bursted >=192 KB and then drops to <25 KB/s, cut off the slow tail
                                # immediately and switch to 256 KB pipelined Range bursts!
                                if (
                                    is_tb_cdn
                                    and self.global_limiter.rate_bps <= 0
                                    and self.local_limiter.rate_bps <= 0
                                    and burst_received >= 192 * 1024
                                    and inst < 25 * 1024
                                ):
                                    with self._lock:
                                        seg.downloaded += written
                                    fh.flush()
                                    tb_burst_size = self.TB_ANTI_THROTTLE_BURST_BYTES
                                    if len(tb_mirrors) > 1:
                                        mirror_rot += 1
                                    rotated_for_speed = True
                                    break

                                # Watchdog: rotate to another verified CDN mirror if current edge crawls!
                                if (
                                    self.global_limiter.rate_bps <= 0
                                    and self.local_limiter.rate_bps <= 0
                                    and (
                                        (seg.speed < 25 * 1024 and self.item.speed > 300 * 1024)
                                        or (is_tb_cdn and len(tb_mirrors) > 1 and seg.speed < 55 * 1024)
                                    )
                                ):
                                    slow_streak += 1
                                    if slow_streak >= 12:
                                        with self._lock:
                                            seg.downloaded += written
                                        fh.flush()
                                        if is_tb_cdn and len(tb_mirrors) > 1:
                                            mirror_rot += 1
                                            rotated_for_speed = True
                                        break
                                else:
                                    slow_streak = 0

                            with self._lock:
                                seg.downloaded += written
                                if seg.downloaded >= seg.total_bytes:
                                    seg.finished = True
                                    seg.status = "Finished"
                                    seg.speed = 0.0
                                    return True
                            if burst_received >= burst_expected:
                                break

                    if rotated_for_speed:
                        continue
                    if burst_received == 0:
                        raise RuntimeError("Empty chunk burst from server")
                    # Loop immediately for next Keep-Alive burst (10 MB YouTube / 6 MB generic)

            except Exception as exc:
                if self._stop_event.is_set():
                    seg.status = "Paused"
                    seg.speed = 0.0
                    return False
                if is_tb_cdn and len(tb_mirrors) > 1:
                    mirror_rot += 1
                attempt += 1
                if attempt > max_retries:
                    seg.status = f"Error: {str(exc)[:30]}"
                    seg.speed = 0.0
                    with self._lock:
                        if not self._fatal_error:
                            self._fatal_error = f"Segment {seg.index + 1}: {exc}"
                        self._stop_event.set()
                    return False
                backoff = min(5.0, 0.5 * (2 ** (attempt - 1)))
                seg.status = f"Wait {backoff:.1f}s (retry {attempt})..."
                seg.speed = 0.0
                self._stop_event.wait(timeout=backoff)
        return False

    def _rebuild_and_mux(self, has_audio: bool, ffmpeg_exe: Optional[str]) -> None:
        """Assemble video & audio parts and perform resilient 3-tier FFmpeg mux."""
        save_dir = Path(self.item.save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)

        # Ensure output filename ALWAYS has a valid media extension!
        # Fixes titles like "82K reactions · 4.5K shares _ ..." where ".5K shares..." was
        # previously misread as a file extension and caused FFmpeg [AVFormatContext] error!
        clean_name = sanitize_filename(self.item.filename or "video.mp4")
        _, det_ext = split_filename_ext(clean_name)
        default_ext = ".m4a" if self.item.yt_extract_audio else ".mp4"
        if det_ext.lower() not in VALID_MEDIA_EXTS:
            clean_name = f"{clean_name}{default_ext}"
            ext = default_ext
        else:
            ext = det_ext.lower()
        self.item.filename = clean_name
        final_path = save_dir / clean_name

        video_segs = sorted(
            [s for s in self.item.segments if s.stream_role != "audio"],
            key=lambda s: s.start_byte,
        )
        audio_segs = sorted(
            [s for s in self.item.segments if s.stream_role == "audio"],
            key=lambda s: s.start_byte,
        )

        def _merge_segs(segs: List[SegmentState], out_path: Path) -> None:
            expected_offset = 0
            with open(out_path, "wb", buffering=REBUILD_COPY_CHUNK) as out_fh:
                for seg in segs:
                    if seg.start_byte != expected_offset:
                        raise RuntimeError(
                            f"Media integrity gap at byte {expected_offset} (got {seg.start_byte})"
                        )
                    pfile = self._part_path(seg)
                    copied = 0
                    seg_len = seg.total_bytes
                    with open(pfile, "rb", buffering=REBUILD_COPY_CHUNK) as in_fh:
                        while True:
                            buf = in_fh.read(REBUILD_COPY_CHUNK)
                            if not buf:
                                break
                            if copied + len(buf) > seg_len:
                                buf = buf[: seg_len - copied]
                            out_fh.write(buf)
                            copied += len(buf)
                            if copied >= seg_len:
                                break
                    if copied != seg_len:
                        raise RuntimeError(f"Part {seg.index + 1} incomplete ({copied}/{seg_len})")
                    expected_offset += copied

        if not has_audio or not audio_segs:
            staging = self.temp_folder / f"single_stream{ext}"
            _merge_segs(video_segs, staging)
            _detect_media_container_ext(staging, is_audio=bool(self.item.yt_extract_audio))
            self._move_across_drives(staging, final_path)
            return

        # Assemble separate video & audio streams in temp_folder with exact magic-byte extensions
        raw_vid = self.temp_folder / "merged_video.bin"
        raw_aud = self.temp_folder / "merged_audio.bin"
        _merge_segs(video_segs, raw_vid)
        _merge_segs(audio_segs, raw_aud)

        v_ext = _detect_media_container_ext(raw_vid, is_audio=False)
        a_ext = _detect_media_container_ext(raw_aud, is_audio=True)
        tmp_vid = self.temp_folder / f"merged_video{v_ext}"
        tmp_aud = self.temp_folder / f"merged_audio{a_ext}"
        os.replace(raw_vid, tmp_vid)
        os.replace(raw_aud, tmp_aud)

        if not ffmpeg_exe:
            raise RuntimeError("FFmpeg is required to merge HD video and audio streams.")

        # Pure ASCII temp output path -> immune to Windows ANSI/Unicode filename quirks in FFmpeg!
        mux_out = self.temp_folder / f"muxed_final{ext}"

        # Suppress console popup window on Windows!
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        def _run_ffmpeg(args: List[str]) -> subprocess.CompletedProcess:
            return subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )

        # Tier 1: Instant lossless stream-copy mux (0.1s, zero re-encoding)
        cmd1 = [
            ffmpeg_exe,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(tmp_vid),
            "-i",
            str(tmp_aud),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
        ]
        if ext == ".mp4":
            cmd1 += ["-movflags", "+faststart", "-f", "mp4"]
        elif ext == ".mkv":
            cmd1 += ["-f", "matroska"]
        cmd1.append(str(mux_out))

        proc = _run_ffmpeg(cmd1)
        if proc.returncode == 0 and mux_out.exists() and mux_out.stat().st_size > 0:
            self._move_across_drives(mux_out, final_path)
            return

        # Tier 2 (Facebook/YouTube VP9/H.264 + Opus-in-MP4 compatibility):
        # Keep video 100% lossless (-c:v copy) and transcode only audio to AAC so output stays .mp4!
        if ext == ".mp4":
            proc_aac = _run_ffmpeg(
                [
                    ffmpeg_exe,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(tmp_vid),
                    "-i",
                    str(tmp_aud),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-movflags",
                    "+faststart",
                    "-f",
                    "mp4",
                    str(mux_out),
                ]
            )
            if proc_aac.returncode == 0 and mux_out.exists() and mux_out.stat().st_size > 0:
                self._move_across_drives(mux_out, final_path)
                return

            # Tier 3: Universal MKV lossless stream-copy fallback if MP4 muxer rejected video codec
            mkv_out = self.temp_folder / "muxed_final.mkv"
            proc_mkv = _run_ffmpeg(
                [
                    ffmpeg_exe,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(tmp_vid),
                    "-i",
                    str(tmp_aud),
                    "-c",
                    "copy",
                    "-f",
                    "matroska",
                    str(mkv_out),
                ]
            )
            if proc_mkv.returncode == 0 and mkv_out.exists() and mkv_out.stat().st_size > 0:
                new_final = final_path.with_suffix(".mkv")
                self.item.filename = new_final.name
                self._move_across_drives(mkv_out, new_final)
                return

        raise RuntimeError(f"FFmpeg merge failed: {(proc.stderr or '').strip()[:200]}")

    @staticmethod
    def _move_across_drives(src: Path, dst: Path) -> None:
        """Atomically move `src` -> `dst` on same drive, or safely copy+unlink across drives (C: -> D:/E:)."""
        try:
            os.replace(src, dst)
        except OSError:
            if dst.exists():
                dst.unlink(missing_ok=True)
            shutil.move(str(src), str(dst))

    def _probe_looks_like_hls(self, url: str) -> bool:
        """Check whether `url` returns an `#EXTM3U` HLS manifest even without a `.m3u8` extension."""
        if not url:
            return False
        hdrs = {
            k: v
            for k, v in (self.item.headers or {}).items()
            if v and not k.lower().startswith("x-turboidm-")
        }
        try:
            with requests.get(
                url,
                headers=hdrs,
                proxies=self.config.get_proxies(),
                timeout=6,
                allow_redirects=True,
                stream=True,
            ) as r:
                if r.status_code >= 400:
                    return False
                chunk = next(r.iter_content(chunk_size=256), b"")
                return chunk.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"#EXTM3U")
        except Exception:
            return False

    @staticmethod
    def _strip_disguised_ts_header(data: bytes) -> bytes:
        """Strip fake PNG/JPEG/GIF/BMP prefixes some HLS CDNs prepend before 188-byte `0x47` TS packets."""
        if len(data) < 564 or data[0] == 0x47:
            return data
        if not data[:8].startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"BM")):
            return data
        limit = min(len(data) - 376, 2048)
        for off in range(1, limit):
            if data[off] == 0x47 and data[off + 188] == 0x47 and data[off + 376] == 0x47:
                return data[off:]
        return data

    def _run_native_hls_segmented(
        self, hls_url: str, ffmpeg_exe: Optional[str]
    ) -> bool:
        """Native IDM-grade Parallel HLS (`.m3u8` / TeraBox `/share/streaming`) Downloader.

        - Starts in <50ms from cached playlist (no slow `.ts` probing before worker launch!).
        - Supports extensionless HLS endpoints (like `dm.terabox.app/share/streaming?...`)
          and AES-128 encrypted HLS streams (`#EXT-X-KEY:METHOD=AES-128`).
        - Downloads `.ts` / `.m4s` segments across up to 12 persistent Keep-Alive connections
          with full Pause & Resume persistence (`hls_parts/seg_XXXXX.ts`) and automatic
          `curl_cffi` Chrome-TLS fallback if a CDN resets OpenSSL sockets.
        - Losslessly remuxes segments into fast-start `.mp4` via FFmpeg `-c copy`.
        """
        raw_hdrs = dict(self.item.headers or {})
        source_page = raw_hdrs.pop("X-TurboIDM-Source-Page", "")
        hdrs = {
            k: v
            for k, v in raw_hdrs.items()
            if v and not k.lower().startswith("x-turboidm-")
        }
        hdrs.setdefault(
            "User-Agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        proxies = self.config.get_proxies()

        pref_h = 0
        for hint_txt in (self.item.yt_format_id or "", self.item.description or ""):
            mh = re.search(r"(2160|1440|1080|720|540|480|360|240)", hint_txt)
            if mh:
                pref_h = int(mh.group(1))
                break

        # 0ms Instant Cache Hit if already parsed during format dropdown discovery!
        cached_pl = get_cached_hls_playlist(hls_url)
        if cached_pl is not None:
            probed_sz, is_exact_sz, playlist, resolved_m3u8_url = cached_pl
        else:
            probed_sz, is_exact_sz, playlist, resolved_m3u8_url = probe_hls_playlist_and_size(
                hls_url,
                headers=hdrs,
                proxies=proxies,
                preferred_height=pref_h,
                timeout=7,
                sample_segments=False,  # Never delay worker launch with synchronous `.ts` probes!
            )

        if not playlist or not playlist.segments:
            return False
        # Delegate dual-track separate-audio HLS to yt-dlp when available
        if playlist.has_separate_audio:
            return False

        has_aes128 = any(s.key_method == "AES-128" and s.key_uri for s in playlist.segments)
        has_unsupported_drm = any(
            s.key_method not in ("NONE", "", "AES-128") for s in playlist.segments
        )
        if has_unsupported_drm:
            return False
        if has_aes128 and not ffmpeg_exe:
            return False

        segments_list = list(playlist.segments)
        total_segs = len(segments_list)
        playlist_host = (urlparse(resolved_m3u8_url).hostname or "").lower()

        if is_exact_sz and probed_sz > 0:
            self.item.total_size = probed_sz
        elif self.item.total_size <= 0 and probed_sz > 0:
            self.item.total_size = probed_sz

        hls_dir = self.temp_folder / "hls_parts"
        hls_dir.mkdir(parents=True, exist_ok=True)

        # Download fMP4 initialization map segment if specified (#EXT-X-MAP)
        init_map_path = hls_dir / "init_map.bin"
        if playlist.init_map_url and not init_map_path.exists():
            r_init = requests.get(
                playlist.init_map_url, headers=hdrs, proxies=proxies, timeout=(4, 10)
            )
            if r_init.status_code < 400 and r_init.content:
                init_map_path.write_bytes(r_init.content)

        # Download AES-128 decryption key(s) once if playlist uses `#EXT-X-KEY:METHOD=AES-128`
        local_key_map: Dict[str, Path] = {}
        if has_aes128:
            unique_keys: List[str] = []
            for s_obj in segments_list:
                if s_obj.key_method == "AES-128" and s_obj.key_uri and s_obj.key_uri not in unique_keys:
                    unique_keys.append(s_obj.key_uri)
            for k_idx, k_uri in enumerate(unique_keys):
                k_file = hls_dir / f"aes_key_{k_idx}.bin"
                if not (k_file.exists() and k_file.stat().st_size > 0):
                    rk = requests.get(k_uri, headers=hdrs, proxies=proxies, timeout=(4, 10))
                    if rk.status_code >= 400 or not rk.content:
                        return False
                    k_file.write_bytes(rk.content)
                local_key_map[k_uri] = k_file

        # Reconcile already-completed `.ts` segments on disk for instant Pause & Resume!
        completed_flags = [False] * total_segs
        completed_bytes = 0
        completed_count = 0
        for idx in range(total_segs):
            done_file = hls_dir / f"seg_{idx:05d}.ts"
            if done_file.exists() and done_file.stat().st_size > 0:
                completed_flags[idx] = True
                completed_bytes += done_file.stat().st_size
                completed_count += 1

        req_conns = int(self.item.num_connections or 10)
        worker_count = max(1, min(12, max(8, req_conns) if total_segs >= 8 else req_conns, total_segs))
        est_total_initial = max(
            self.item.total_size,
            completed_bytes + 1,
            total_segs * 512 * 1024,
        )
        per_worker_span = max(65536, est_total_initial // worker_count)
        pre_done_per_worker = completed_bytes // worker_count
        self.item.resume_capable = True
        self.item.segments = [
            SegmentState(
                index=w,
                start_byte=w * per_worker_span,
                end_byte=((w + 1) * per_worker_span) - 1,
                downloaded=pre_done_per_worker,
                status="Connecting...",
            )
            for w in range(worker_count)
        ]
        self.item.downloaded_size = completed_bytes
        self.item.status = DownloadStatus.DOWNLOADING
        self._speed_samples.clear()
        self._speed_samples.append((time.monotonic(), completed_bytes))
        self.on_progress(self.item)

        next_idx = 0
        refresh_lock = threading.Lock()
        refreshed_once = False
        prefer_strip_cdn_cookie = False
        prefer_cffi_tls = is_terabox_url(hls_url) or is_terabox_url(source_page)

        def _claim_next_segment() -> Optional[int]:
            nonlocal next_idx
            with self._lock:
                while next_idx < total_segs and completed_flags[next_idx]:
                    next_idx += 1
                if next_idx >= total_segs:
                    return None
                claimed = next_idx
                next_idx += 1
                return claimed

        def _refresh_segment_urls_if_needed() -> bool:
            nonlocal refreshed_once
            with refresh_lock:
                if refreshed_once:
                    return True
                refreshed_once = True
                cand_m3u8 = hls_url
                if source_page and is_terabox_url(source_page):
                    tb_fresh = extract_terabox_info(
                        source_page,
                        chrome_cookies=hdrs.get("Cookie", ""),
                        chrome_ua=hdrs.get("User-Agent", ""),
                        proxies=proxies,
                    )
                    for rf in tb_fresh.get("formats") or []:
                        if is_hls_like_url(str(rf.get("direct_url") or "")):
                            if pref_h <= 0 or int(rf.get("height") or 0) == pref_h:
                                cand_m3u8 = str(rf["direct_url"])
                                break
                _, _, new_pl, _ = probe_hls_playlist_and_size(
                    cand_m3u8,
                    headers=hdrs,
                    proxies=proxies,
                    preferred_height=pref_h,
                    timeout=7,
                    sample_segments=False,
                )
                if new_pl and len(new_pl.segments) == total_segs:
                    with self._lock:
                        for k in range(total_segs):
                            segments_list[k].url = new_pl.segments[k].url
                    return True
                return False

        def _worker_fn(slot: SegmentState) -> None:
            nonlocal completed_bytes, completed_count, prefer_strip_cdn_cookie, prefer_cffi_tls
            verify_ssl = bool(self.config.get("verify_ssl", True))
            sess = create_turbo_session(
                proxies=proxies,
                pool_size=8,
            )
            cffi_sess = None
            try:
                while not self._stop_event.is_set():
                    seg_i = _claim_next_segment()
                    if seg_i is None:
                        slot.finished = True
                        slot.status = "Finished"
                        slot.speed = 0.0
                        with self._lock:
                            if slot.downloaded > 0:
                                slot.end_byte = slot.start_byte + slot.downloaded - 1
                        return

                    part_file = hls_dir / f"seg_{seg_i:05d}.part"
                    done_file = hls_dir / f"seg_{seg_i:05d}.ts"
                    slot.status = f"Receiving data... ({seg_i + 1}/{total_segs})"

                    ok_seg = False
                    last_err_msg = ""
                    for attempt in range(5):
                        if self._stop_event.is_set():
                            slot.status = "Paused"
                            slot.speed = 0.0
                            return
                        with self._lock:
                            seg_obj = segments_list[seg_i]
                            seg_url = seg_obj.url
                        seg_host = (urlparse(seg_url).hostname or "").lower()
                        req_h = dict(hdrs)
                        is_cross_host = bool(seg_host and seg_host != playlist_host)
                        strip_ck_now = is_cross_host and (prefer_strip_cdn_cookie or attempt >= 1)
                        if strip_ck_now:
                            req_h.pop("Cookie", None)
                            req_h.pop("cookie", None)
                        if seg_obj.byte_length > 0 and seg_obj.byte_offset is not None:
                            req_h["Range"] = (
                                f"bytes={seg_obj.byte_offset}-{seg_obj.byte_offset + seg_obj.byte_length - 1}"
                            )

                        seg_written = 0
                        try:
                            last_tick = time.monotonic()
                            tick_bytes = 0
                            first_chunk_checked = False
                            use_cffi_now = (
                                HAS_CURL_CFFI
                                and seg_host not in ("127.0.0.1", "localhost", "::1")
                                and (prefer_cffi_tls or attempt >= 2)
                            )

                            if use_cffi_now:
                                if cffi_sess is None:
                                    cffi_sess = cffi_requests.Session(impersonate="chrome")
                                    if proxies:
                                        cffi_sess.proxies.update(proxies)
                                resp_c = cffi_sess.get(
                                    seg_url,
                                    headers=req_h,
                                    timeout=(5, 14),
                                    allow_redirects=True,
                                    stream=True,
                                    verify=verify_ssl,
                                )
                                try:
                                    if resp_c.status_code in (401, 403):
                                        if attempt == 1:
                                            _refresh_segment_urls_if_needed()
                                        raise RuntimeError(f"HTTP {resp_c.status_code}")
                                    if resp_c.status_code >= 400:
                                        raise RuntimeError(f"HTTP {resp_c.status_code}")
                                    with open(part_file, "wb", buffering=DISK_WRITE_BUFFER) as fh:
                                        for chunk in resp_c.iter_content():
                                            if self._stop_event.is_set():
                                                slot.status = "Paused"
                                                slot.speed = 0.0
                                                return
                                            if not chunk:
                                                continue
                                            if not first_chunk_checked:
                                                first_chunk_checked = True
                                                head_low = chunk[:48].lstrip().lower()
                                                if head_low.startswith(
                                                    (b"<!doctype", b"<html", b'{"errno"')
                                                ):
                                                    raise RuntimeError(
                                                        "CDN returned error page instead of TS media"
                                                    )
                                                if not has_aes128 and not playlist.init_map_url:
                                                    chunk = self._strip_disguised_ts_header(chunk)
                                            self.global_limiter.consume(len(chunk), self._stop_event)
                                            self.local_limiter.consume(len(chunk), self._stop_event)
                                            fh.write(chunk)
                                            w_len = len(chunk)
                                            seg_written += w_len
                                            tick_bytes += w_len
                                            now_t = time.monotonic()
                                            dt_t = now_t - last_tick
                                            if dt_t >= 0.18:
                                                inst = tick_bytes / dt_t
                                                slot.speed = (
                                                    inst
                                                    if slot.speed <= 0
                                                    else (slot.speed * 0.35 + inst * 0.65)
                                                )
                                                tick_bytes = 0
                                                last_tick = now_t
                                            with self._lock:
                                                completed_bytes += w_len
                                                slot.downloaded += w_len
                                                if slot.downloaded >= slot.total_bytes:
                                                    rem_est = max(
                                                        65536,
                                                        (total_segs - completed_count)
                                                        * max(65536, seg_written)
                                                        // worker_count,
                                                    )
                                                    slot.end_byte = (
                                                        slot.start_byte + slot.downloaded + rem_est
                                                    )
                                finally:
                                    try:
                                        resp_c.close()
                                    except Exception:
                                        pass
                                if attempt >= 2:
                                    prefer_cffi_tls = True
                            else:
                                with sess.get(
                                    seg_url,
                                    headers=req_h,
                                    timeout=(5, 14),
                                    allow_redirects=True,
                                    stream=True,
                                    verify=verify_ssl,
                                ) as resp:
                                    if resp.status_code in (401, 403):
                                        if attempt == 1:
                                            _refresh_segment_urls_if_needed()
                                        raise RuntimeError(f"HTTP {resp.status_code}")
                                    if resp.status_code >= 400:
                                        raise RuntimeError(f"HTTP {resp.status_code}")

                                    with open(part_file, "wb", buffering=DISK_WRITE_BUFFER) as fh:
                                        for chunk in iter_raw_chunks(resp, self.CHUNK_SIZE):
                                            if self._stop_event.is_set():
                                                slot.status = "Paused"
                                                slot.speed = 0.0
                                                return
                                            if not chunk:
                                                continue
                                            if not first_chunk_checked:
                                                first_chunk_checked = True
                                                head_low = chunk[:48].lstrip().lower()
                                                if head_low.startswith(
                                                    (b"<!doctype", b"<html", b'{"errno"')
                                                ):
                                                    raise RuntimeError(
                                                        "CDN returned error page instead of TS media"
                                                    )
                                                if not has_aes128 and not playlist.init_map_url:
                                                    chunk = self._strip_disguised_ts_header(chunk)
                                            self.global_limiter.consume(len(chunk), self._stop_event)
                                            self.local_limiter.consume(len(chunk), self._stop_event)
                                            fh.write(chunk)
                                            w_len = len(chunk)
                                            seg_written += w_len
                                            tick_bytes += w_len
                                            now_t = time.monotonic()
                                            dt_t = now_t - last_tick
                                            if dt_t >= 0.18:
                                                inst = tick_bytes / dt_t
                                                slot.speed = (
                                                    inst
                                                    if slot.speed <= 0
                                                    else (slot.speed * 0.35 + inst * 0.65)
                                                )
                                                tick_bytes = 0
                                                last_tick = now_t
                                            with self._lock:
                                                completed_bytes += w_len
                                                slot.downloaded += w_len
                                                if slot.downloaded >= slot.total_bytes:
                                                    rem_est = max(
                                                        65536,
                                                        (total_segs - completed_count)
                                                        * max(65536, seg_written)
                                                        // worker_count,
                                                    )
                                                    slot.end_byte = (
                                                        slot.start_byte + slot.downloaded + rem_est
                                                    )

                            if seg_written <= 0:
                                raise RuntimeError("Empty HLS segment")
                            if strip_ck_now and attempt >= 1:
                                prefer_strip_cdn_cookie = True
                            if tick_bytes > 0:
                                dt_end = max(0.03, time.monotonic() - last_tick)
                                inst_end = tick_bytes / dt_end
                                slot.speed = (
                                    inst_end
                                    if slot.speed <= 0
                                    else (slot.speed * 0.4 + inst_end * 0.6)
                                )
                            os.replace(part_file, done_file)
                            with self._lock:
                                completed_flags[seg_i] = True
                                completed_count += 1
                                if not is_exact_sz and completed_count >= 2:
                                    dyn_est = int((completed_bytes / completed_count) * total_segs)
                                    if self.item.total_size <= 0:
                                        self.item.total_size = dyn_est
                                    elif completed_bytes > int(self.item.total_size * 0.94):
                                        self.item.total_size = max(dyn_est, completed_bytes)
                                    elif completed_count >= min(12, total_segs // 3 + 2):
                                        # Smoothly converge estimated total_size toward real byte rate
                                        self.item.total_size = max(completed_bytes, dyn_est)
                            ok_seg = True
                            break
                        except Exception as exc:
                            last_err_msg = str(exc)
                            if seg_written > 0:
                                with self._lock:
                                    completed_bytes = max(0, completed_bytes - seg_written)
                                    slot.downloaded = max(0, slot.downloaded - seg_written)
                            try:
                                part_file.unlink(missing_ok=True)
                            except Exception:
                                pass
                            self._stop_event.wait(timeout=min(2.0, 0.25 * (2**attempt)))

                    if not ok_seg:
                        slot.status = f"Error: {last_err_msg[:26]}"
                        slot.speed = 0.0
                        with self._lock:
                            if not self._fatal_error:
                                self._fatal_error = f"HLS segment {seg_i + 1}/{total_segs} failed: {last_err_msg}"
                            self._stop_event.set()
                        return
            finally:
                try:
                    sess.close()
                except Exception:
                    pass
                if cffi_sess is not None:
                    try:
                        cffi_sess.close()
                    except Exception:
                        pass

        threads = [
            threading.Thread(target=_worker_fn, args=(slot,), daemon=True)
            for slot in self.item.segments
        ]
        for t in threads:
            t.start()

        while any(t.is_alive() for t in threads):
            now = time.monotonic()
            with self._lock:
                cur_dl = completed_bytes
            self.item.downloaded_size = cur_dl
            self._speed_samples.append((now, cur_dl))
            cutoff = now - 2.5
            while len(self._speed_samples) > 2 and self._speed_samples[0][0] < cutoff:
                self._speed_samples.popleft()
            if len(self._speed_samples) >= 2:
                dt = self._speed_samples[-1][0] - self._speed_samples[0][0]
                if dt > 0.05:
                    self.item.speed = max(
                        0.0, (self._speed_samples[-1][1] - self._speed_samples[0][1]) / dt
                    )
            if self.item.speed > 0 and self.item.total_size > cur_dl:
                self.item.eta_seconds = (self.item.total_size - cur_dl) / self.item.speed
            else:
                self.item.eta_seconds = -1.0
            self.on_progress(self.item)
            time.sleep(0.20)

        for t in threads:
            t.join()

        if self._stop_event.is_set():
            if self._pause_requested:
                self.item.downloaded_size = completed_bytes
                self._finish_paused()
            return False

        if self._fatal_error or not all(completed_flags):
            return False

        # Classic IDM "Rebuilding file..." -> Join all `.ts` segments + Lossless FFmpeg MP4 Mux!
        self.item.status = DownloadStatus.REBUILDING
        self.item.speed = 0.0
        self.item.eta_seconds = 0.0
        self.on_progress(self.item)

        save_dir = Path(self.item.save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        clean_name = sanitize_filename(self.item.filename or "video.mp4")
        _, det_ext = split_filename_ext(clean_name)
        if det_ext.lower() not in VALID_MEDIA_EXTS:
            clean_name = f"{clean_name}.mp4"
            ext = ".mp4"
        else:
            ext = det_ext.lower()
        self.item.filename = clean_name
        final_path = save_dir / clean_name

        muxed_ok = False
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
        )

        # Path A: AES-128 encrypted HLS -> write local manifest & decrypt+remux via FFmpeg
        if has_aes128 and ffmpeg_exe:
            local_m3u8 = hls_dir / "local_manifest.m3u8"
            m_lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:15", "#EXT-X-MEDIA-SEQUENCE:0"]
            if init_map_path.exists():
                m_lines.append(f'#EXT-X-MAP:URI="{init_map_path.as_posix()}"')
            last_k_tag = ""
            for idx, s_obj in enumerate(segments_list):
                if s_obj.key_method == "AES-128" and s_obj.key_uri in local_key_map:
                    kp = local_key_map[s_obj.key_uri].as_posix()
                    iv_part = f",IV=0x{s_obj.key_iv.hex()}" if s_obj.key_iv else ""
                    k_tag = f'#EXT-X-KEY:METHOD=AES-128,URI="{kp}"{iv_part}'
                else:
                    k_tag = "#EXT-X-KEY:METHOD=NONE"
                if k_tag != last_k_tag:
                    m_lines.append(k_tag)
                    last_k_tag = k_tag
                m_lines.append(f"#EXTINF:{max(0.1, s_obj.duration):.3f},")
                m_lines.append((hls_dir / f"seg_{idx:05d}.ts").as_posix())
            m_lines.append("#EXT-X-ENDLIST")
            local_m3u8.write_text("\n".join(m_lines) + "\n", encoding="utf-8")

            mux_aes = self.temp_folder / f"hls_muxed{ext if ext != '.ts' else '.mp4'}"
            proc_aes = subprocess.run(
                [
                    ffmpeg_exe,
                    "-y",
                    "-loglevel",
                    "error",
                    "-allowed_extensions",
                    "ALL",
                    "-protocol_whitelist",
                    "file,crypto,data",
                    "-i",
                    str(local_m3u8),
                    "-c",
                    "copy",
                    "-bsf:a",
                    "aac_adtstoasc",
                    "-movflags",
                    "+faststart",
                    str(mux_aes),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            if proc_aes.returncode == 0 and mux_aes.exists() and mux_aes.stat().st_size > 0:
                if ext == ".ts":
                    final_path = final_path.with_suffix(".mp4")
                    self.item.filename = final_path.name
                self._move_across_drives(mux_aes, final_path)
                muxed_ok = True

        # Path B: Unencrypted MPEG-TS / fMP4 -> sequential join + 3-tier lossless FFmpeg MP4 mux
        joined_ts = self.temp_folder / "joined_hls_stream.ts"
        if not muxed_ok:
            with open(joined_ts, "wb", buffering=REBUILD_COPY_CHUNK) as out_fh:
                if init_map_path.exists():
                    out_fh.write(init_map_path.read_bytes())
                for idx in range(total_segs):
                    seg_path = hls_dir / f"seg_{idx:05d}.ts"
                    with open(seg_path, "rb", buffering=REBUILD_COPY_CHUNK) as in_fh:
                        while True:
                            buf = in_fh.read(REBUILD_COPY_CHUNK)
                            if not buf:
                                break
                            out_fh.write(buf)

            if ffmpeg_exe and ext != ".ts":
                mux_mp4 = self.temp_folder / f"hls_muxed{ext}"
                ffmpeg_tiers = [
                    # Tier 1: Instant lossless stream copy with discontinuity tolerance + ADTS->ASC
                    [
                        ffmpeg_exe,
                        "-y",
                        "-loglevel",
                        "error",
                        "-fflags",
                        "+genpts+discardcorrupt",
                        "-i",
                        str(joined_ts),
                        "-c",
                        "copy",
                        "-bsf:a",
                        "aac_adtstoasc",
                        "-movflags",
                        "+faststart",
                        "-f",
                        "mp4" if ext == ".mp4" else "matroska",
                        str(mux_mp4),
                    ],
                    # Tier 2: Lossless stream copy without ADTS filter (MP3/fMP4 audio in HLS)
                    [
                        ffmpeg_exe,
                        "-y",
                        "-loglevel",
                        "error",
                        "-fflags",
                        "+genpts+discardcorrupt",
                        "-i",
                        str(joined_ts),
                        "-c",
                        "copy",
                        "-movflags",
                        "+faststart",
                        str(mux_mp4),
                    ],
                    # Tier 3: Lossless video copy + AAC audio transcode for strict MP4 compatibility
                    [
                        ffmpeg_exe,
                        "-y",
                        "-loglevel",
                        "error",
                        "-fflags",
                        "+genpts+discardcorrupt",
                        "-i",
                        str(joined_ts),
                        "-c:v",
                        "copy",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-movflags",
                        "+faststart",
                        "-f",
                        "mp4",
                        str(mux_mp4),
                    ],
                ]
                for cmd in ffmpeg_tiers:
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=creationflags,
                    )
                    if proc.returncode == 0 and mux_mp4.exists() and mux_mp4.stat().st_size > 0:
                        self._move_across_drives(mux_mp4, final_path)
                        muxed_ok = True
                        break

                if not muxed_ok:
                    mux_mkv = self.temp_folder / "hls_muxed.mkv"
                    proc_mkv = subprocess.run(
                        [
                            ffmpeg_exe,
                            "-y",
                            "-loglevel",
                            "error",
                            "-i",
                            str(joined_ts),
                            "-c",
                            "copy",
                            "-f",
                            "matroska",
                            str(mux_mkv),
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=creationflags,
                    )
                    if proc_mkv.returncode == 0 and mux_mkv.exists() and mux_mkv.stat().st_size > 0:
                        final_path = final_path.with_suffix(".mkv")
                        self.item.filename = final_path.name
                        self._move_across_drives(mux_mkv, final_path)
                        muxed_ok = True

        if not muxed_ok:
            if ext not in (".ts", ".mp4", ".mkv"):
                final_path = final_path.with_suffix(".ts")
                self.item.filename = final_path.name
            self._move_across_drives(joined_ts, final_path)

        shutil.rmtree(self.temp_folder, ignore_errors=True)
        final_size = (
            os.path.getsize(final_path) if os.path.exists(final_path) else completed_bytes
        )
        self.item.total_size = final_size
        self.item.downloaded_size = final_size
        self.item.status = DownloadStatus.COMPLETE
        self.item.speed = 0.0
        self.item.eta_seconds = 0.0
        self.item.completed_at = time.time()
        for s in self.item.segments:
            s.finished = True
            s.status = "Finished"
            s.speed = 0.0
        self.on_progress(self.item)
        self.on_complete(self.item)
        self._trigger_terabox_cleanup()
        return True

    def _run_ytdlp_fallback(self, ffmpeg_exe: Optional[str]) -> None:
        """Safe yt-dlp fallback for HLS-only sites, with strictly stabilized non-bouncing size."""
        if not HAS_YTDLP:
            raise RuntimeError("yt-dlp not installed (pip install yt-dlp)")

        self._stop_event.clear()
        self.item.status = DownloadStatus.CONNECTING
        self.item.resume_capable = True
        self.item.segments = [
            SegmentState(index=0, start_byte=0, end_byte=-1, status="Connecting media stream...")
        ]
        self.on_progress(self.item)

        save_dir = Path(self.item.save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        clean_fname = sanitize_filename(self.item.filename or "video.mp4")
        cand_stem, cand_ext = split_filename_ext(clean_fname)
        stem = cand_stem if cand_ext.lower() in VALID_MEDIA_EXTS else clean_fname
        outtmpl = str(save_dir / f"{stem}.%(ext)s")

        # Keep locked exact size so HLS total_bytes_estimate NEVER bounces up & down!
        locked_exact_total = self.item.total_size if self.item.total_size > 0 else 0
        locked_estimate = 0

        def hook(d: dict) -> None:
            nonlocal locked_exact_total, locked_estimate
            if self._stop_event.is_set():
                raise RuntimeError("__TURBOIDM_CANCELLED__")
            status = d.get("status")
            if status == "downloading":
                self.item.status = DownloadStatus.DOWNLOADING
                dl = int(d.get("downloaded_bytes") or 0)
                exact_tot = int(d.get("total_bytes") or 0)
                est_tot = int(d.get("total_bytes_estimate") or 0)
                spd = float(d.get("speed") or 0.0)
                eta = float(d.get("eta") or -1.0)

                self.item.downloaded_size = dl
                if exact_tot > 0:
                    # Exact Content-Length from server -> always authoritative
                    locked_exact_total = exact_tot
                    self.item.total_size = exact_tot
                elif locked_exact_total > 0:
                    # Preserve previously known exact size unless downloaded exceeds it
                    self.item.total_size = max(locked_exact_total, dl)
                elif est_tot > 0:
                    # Lock estimate once so file size NEVER jumps up & down every tick!
                    if locked_estimate == 0:
                        locked_estimate = est_tot
                    self.item.total_size = max(locked_estimate, dl)

                self.item.speed = spd
                if spd > 0 and self.item.total_size > dl:
                    self.item.eta_seconds = (self.item.total_size - dl) / spd
                else:
                    self.item.eta_seconds = eta

                if self.item.segments:
                    seg = self.item.segments[0]
                    seg.downloaded = dl
                    seg.end_byte = self.item.total_size - 1 if self.item.total_size > 0 else -1
                    seg.status = "Receiving data..."
                    seg.speed = spd
                self.on_progress(self.item)
            elif status == "finished":
                self.item.status = DownloadStatus.REBUILDING
                if d.get("filename"):
                    self.item.filename = os.path.basename(d["filename"])
                if self.item.segments:
                    self.item.segments[0].status = "Rebuilding file..."
                self.on_progress(self.item)

        desired_ext = Path(self.item.filename).suffix.lower().lstrip(".")
        target_url = normalize_video_page_url(self.item.url)
        raw_hdrs = dict(self.item.headers or {})
        source_page_url = normalize_video_page_url(raw_hdrs.pop("X-TurboIDM-Source-Page", ""))

        # Strip cross-domain Cookie on CDN URLs unless cookie host matches target host
        http_hdrs = {k: v for k, v in raw_hdrs.items() if v}
        # Prefer direct HTTPS protocol inside yt-dlp fallback as well!
        fmt_expr = self.item.yt_format_id or "bestvideo[protocol^=http]+bestaudio[protocol^=http]/bestvideo+bestaudio/best"
        base_ydl_opts = {
            "format": fmt_expr,
            "outtmpl": outtmpl,
            "progress_hooks": [hook],
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "continuedl": True,
            "concurrent_fragment_downloads": min(8, max(2, int(self.item.num_connections or 8))),
            "js_runtimes": build_ytdlp_js_runtimes(),
        }
        if ffmpeg_exe:
            base_ydl_opts["ffmpeg_location"] = ffmpeg_exe
        if desired_ext in ("mp4", "mkv", "webm") and not self.item.yt_extract_audio:
            base_ydl_opts["merge_output_format"] = desired_ext
        if self.item.speed_limit_enabled and self.item.speed_limit_kbps > 0:
            base_ydl_opts["ratelimit"] = self.item.speed_limit_kbps * 1024
        proxies = self.config.get_proxies()
        if proxies:
            base_ydl_opts["proxy"] = proxies.get("https") or proxies.get("http")

        # Build resilient attempt list (handles 403/Cloudflare/expired tokens on cdndirector & HLS CDNs!)
        attempts: List[Tuple[str, Dict[str, str], Optional[str], bool]] = []
        # 1) Primary target URL with captured Chrome Origin/Referer/UA/Cookie
        attempts.append((target_url, dict(http_hdrs), None, False))
        # 2) Same URL with Chrome TLS impersonation (bypasses Cloudflare/Akamai 403!) & without foreign Cookie
        clean_hdrs = {
            k: v for k, v in http_hdrs.items() if k.lower() not in ("cookie",)
        }
        attempts.append((target_url, clean_hdrs, None, True))
        # 3) Canonical video page recovery (e.g. cdndirector.dailymotion.com/.../x9nmvx8.m3u8 -> dailymotion.com/video/x9nmvx8!)
        dm_canonical = extract_dailymotion_canonical_url(target_url)
        if dm_canonical and dm_canonical != target_url:
            attempts.append((dm_canonical, {}, "bestvideo+bestaudio/best", False))
        if source_page_url and source_page_url not in (target_url, dm_canonical or ""):
            attempts.append((source_page_url, {}, "bestvideo+bestaudio/best", False))

        impersonate_chrome = None
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget  # type: ignore

            impersonate_chrome = ImpersonateTarget("chrome")
        except Exception:
            impersonate_chrome = None

        last_exc: Optional[Exception] = None
        info = None
        final_file = ""
        for idx, (att_url, att_hdrs, att_fmt, use_impersonate) in enumerate(attempts):
            if self._stop_event.is_set():
                return
            opts = dict(base_ydl_opts)
            if att_hdrs:
                opts["http_headers"] = att_hdrs
            if att_fmt:
                opts["format"] = att_fmt
            if use_impersonate and impersonate_chrome is not None:
                opts["impersonate"] = impersonate_chrome
            try:
                if idx > 0 and self.item.segments:
                    self.item.segments[0].status = "Retrying stream source..."
                    self.on_progress(self.item)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(att_url, download=True)
                    final_file = ydl.prepare_filename(info)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                err_low = str(exc).lower()
                # Only retry next strategy on HTTP 403/401/410/impersonation/unable-to-download/not-found errors
                is_recoverable = any(
                    tok in err_low
                    for tok in (
                        "403",
                        "401",
                        "410",
                        "forbidden",
                        "unable to download",
                        "not found",
                        "impersonate",
                    )
                )
                if not is_recoverable or self._stop_event.is_set():
                    raise

        if last_exc is not None:
            raise last_exc

        if final_file:
            if not os.path.exists(final_file) and desired_ext:
                alt = str(Path(final_file).with_suffix(f".{desired_ext}"))
                if os.path.exists(alt):
                    final_file = alt
            if os.path.exists(final_file):
                self.item.filename = os.path.basename(final_file)
                sz = os.path.getsize(final_file)
                self.item.total_size = sz
                self.item.downloaded_size = sz

        self.item.status = DownloadStatus.COMPLETE
        self.item.speed = 0.0
        self.item.eta_seconds = 0.0
        self.item.completed_at = time.time()
        if self.item.segments:
            self.item.segments[0].finished = True
            self.item.segments[0].status = "Finished"
        self.on_progress(self.item)
        self.on_complete(self.item)

    def _finish_paused(self) -> None:
        with self._lock:
            for seg in self.item.segments:
                if not seg.finished:
                    seg.status = "Paused"
                    seg.speed = 0.0
        self.item.status = DownloadStatus.PAUSED
        self.item.speed = 0.0
        self.item.eta_seconds = -1.0
        self.item.downloaded_size = self._sum_downloaded()
        self.on_progress(self.item)
        self.on_paused(self.item)

    def _sum_downloaded(self) -> int:
        with self._lock:
            return sum(s.downloaded for s in self.item.segments)

    def _update_metrics(self) -> None:
        now = time.monotonic()
        total_dl = self._sum_downloaded()
        self.item.downloaded_size = total_dl
        self._speed_samples.append((now, total_dl))
        cutoff = now - 2.5
        while len(self._speed_samples) > 2 and self._speed_samples[0][0] < cutoff:
            self._speed_samples.popleft()

        if len(self._speed_samples) >= 2:
            t0, b0 = self._speed_samples[0]
            t1, b1 = self._speed_samples[-1]
            dt = t1 - t0
            if dt > 0.05:
                self.item.speed = max(0.0, (b1 - b0) / dt)
        if self.item.speed > 0 and self.item.total_size > 0:
            remaining = max(0, self.item.total_size - total_dl)
            self.item.eta_seconds = remaining / self.item.speed
        else:
            self.item.eta_seconds = -1.0
