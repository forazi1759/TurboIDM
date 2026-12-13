"""Native High-Speed TeraBox Share & Unthrottled HLS Stream Extractor for TurboIDM.

Why TeraBox requires a dedicated native engine:
1. `yt-dlp` has no built-in TeraBox extractor, and TeraBox's web player streams video via
   `/share/streaming?uk=...&shareid=...&type=M3U8_AUTO_...` (no `.m3u8` file extension).
2. TeraBox severely throttles `/share/download` (`dlink` -> `d.pcs.baidu.com`) on free accounts
   to ~2-15 KB/sec total across IP, causing multi-connection Range downloads on `dlink` to stall.
3. By contrast, TeraBox's web-player `/share/streaming` HLS CDN (`M3U8_AUTO_1080` / `720` /
   `480` / `360`) is completely UNTHROTTLED — the exact stream Real IDM's "Download this video"
   captures and muxes into `.mp4` at full multi-megabyte/sec speed!

This module provides:
- Sub-second resolution using Chrome-prefetched `#EXTM3U` playlists (`0ms` network wait!) or
  parallel `curl_cffi` / Turbo Keep-Alive requests with automatic `1024terabox.com` TLS failover.
- In-memory HLS playlist caching (`get_cached_hls_playlist`) so clicking "Start Download"
  launches 12 parallel `.ts` segment workers in `<50ms` with zero duplicate playlist probing.
- Multi-episode folder matching (`fid` + title matching) and emergency `dlink` fallback only
  when no HLS stream exists (e.g. untranscoded archives).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlparse, urlunparse

import requests

from core.config import get_app_data_dir
from core.http_turbo import create_turbo_session

try:
    from curl_cffi import requests as cffi_requests  # type: ignore
    try:
        from curl_cffi.const import CurlHttpVersion  # type: ignore

        CFFI_HTTP_V1_1 = CurlHttpVersion.V1_1
    except Exception:
        CFFI_HTTP_V1_1 = 2  # libcurl CURL_HTTP_VERSION_1_1

    HAS_CURL_CFFI = True
except Exception:
    cffi_requests = None
    CFFI_HTTP_V1_1 = 2
    HAS_CURL_CFFI = False

APP_ID = "250528"

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Official TeraBox Native P2SP / PC / Mobile Client User-Agents for unthrottled `locatedownload`
P2SP_UA = (
    "dubox;P2SP;2.2.91.249;dubox;4.2.0.1;I2404;android-android;16;"
    "JSbridge1.0.10;jointbridge;1.1.39;"
)
PC_CLIENT_UA = "terabox;1.40.0.132;PC;PC-Windows;10.0.26100;WindowsTeraBox"
ANDROID_WEB_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Mobile Safari/537.36"
)

TERABOX_CACHE_DIR = "/TurboIDM_Cache"

AUTH_API_ORIGINS = (
    "https://dm.terabox.app",
    "https://dm.1024terabox.com",
    "https://www.1024terabox.com",
    "https://www.terabox.app",
    "https://www.terabox.com",
    "https://www.1024tera.com",
)

PCS_LOCATE_ORIGINS = (
    "https://dm.1024terabox.com",
    "https://dm.terabox.app",
    "https://www.1024terabox.com",
    "https://c-jp.terabox.com",
    "https://d.1024terabox.com",
)

TERABOX_DOMAIN_MARKERS = (
    "terabox.",
    "teraboxapp.",
    "1024terabox.",
    "1024tera.",
    "1024box.",
    "1024-terabox.",
    "tera1024box.",
    "freeterabox.",
    "teraboxfree.",
    "teraboxlite.",
    "4funbox.",
    "mirrobox.",
    "nephobox.",
    "momerybox.",
    "tibibox.",
    "gibibox.",
    "pebibox.",
    "teraboxlink.",
    "teraboxshare.",
    "terasharelink.",
    "terasharefile.",
    "terafileshare.",
    "dubox.",
    "bestclouddrive.",
    "fancybox.in",
)

TERABOX_CDN_MARKERS = TERABOX_DOMAIN_MARKERS + (
    "pcs.baidu.com",
    "baidupcs.com",
    "teraboxcdn.",
)

# Fast global TeraBox router & direct storage CDN mirrors (bypasses `d.pcs.baidu.com` / `d-jp02-*` 220 KB/s shaping)
FAST_DLINK_ROUTER_HOSTS = (
    "d.1024tera.com",
    "d8.freeterabox.com",
    "d3.1024tera.com",
    "c.pcs.baidu.com",
)

FAST_DIRECT_CDN_HOSTS = (
    "d.1024tera.com",
    "d3.1024tera.com",
    "d8.freeterabox.com",
    "ddata.terabox.com",
    "c.pcs.baidu.com",
)

# `www.1024terabox.com` & `www.terabox.com` avoid TLS resets seen on `*.terabox.app` / `teraboxapp.com`
API_FALLBACK_ORIGINS = (
    "https://www.1024terabox.com",
    "https://www.terabox.com",
    "https://www.terabox.app",
    "https://dm.terabox.app",
    "https://www.4funbox.com",
)

PLAYABLE_VIDEO_EXTS = {
    "mp4",
    "mkv",
    "webm",
    "mov",
    "avi",
    "flv",
    "m4v",
    "ts",
    "m2ts",
    "wmv",
    "mpg",
    "mpeg",
    "3gp",
    "ogv",
}


def is_terabox_url(url: str) -> bool:
    """Return True if `url` belongs to TeraBox or any known TeraBox mirror domain."""
    if not url:
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(marker in host for marker in TERABOX_DOMAIN_MARKERS)
    except Exception:
        return False


def is_terabox_cdn_url(url: str) -> bool:
    """Return True if `url` points to a TeraBox or Baidu PCS storage/CDN endpoint."""
    if not url:
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(marker in host for marker in TERABOX_CDN_MARKERS)
    except Exception:
        return False


def _gen_dp_logid() -> str:
    return str(random.randint(100000000000000000, 999999999999999999))


def is_hls_like_url(url: str) -> bool:
    """Return True for `.m3u8` URLs AND extensionless HLS endpoints like TeraBox `/share/streaming` or `/api/streaming`."""
    if not url:
        return False
    low = url.lower()
    if ".m3u8" in low or "/manifest/hls" in low:
        return True
    try:
        parsed = urlparse(url)
        path_low = parsed.path.lower()
        qs_low = parsed.query.lower()
        if "/share/streaming" in path_low or "/api/streaming" in path_low:
            return True
        if "m3u8" in qs_low or "mpegurl" in qs_low:
            return True
    except Exception:
        pass
    return False


@dataclass
class HlsVariant:
    url: str
    width: int = 0
    height: int = 0
    bandwidth: int = 0
    fps: int = 0
    name: str = ""


@dataclass
class HlsSegment:
    index: int
    url: str
    duration: float = 0.0
    byte_length: int = 0
    byte_offset: Optional[int] = None
    key_method: str = "NONE"
    key_uri: str = ""
    key_iv: Optional[bytes] = None


@dataclass
class ParsedHlsPlaylist:
    is_master: bool = False
    has_separate_audio: bool = False
    variants: List[HlsVariant] = field(default_factory=list)
    segments: List[HlsSegment] = field(default_factory=list)
    init_map_url: str = ""
    duration_sec: float = 0.0
    exact_bytes: int = 0


# In-memory cache of parsed `#EXTM3U` media playlists so `VideoDownloadWorker` starts in 0ms!
_PLAYLIST_CACHE_LOCK = threading.Lock()
_HLS_PLAYLIST_CACHE: Dict[str, Tuple[float, int, bool, ParsedHlsPlaylist, str]] = {}
_HLS_PLAYLIST_TTL = 240.0  # 4 minutes


def cache_hls_playlist(
    key_url: str,
    size_bytes: int,
    is_exact: bool,
    playlist: ParsedHlsPlaylist,
    resolved_url: str = "",
) -> None:
    if not key_url or not playlist or not playlist.segments:
        return
    now = time.monotonic()
    eff_resolved = resolved_url or key_url
    entry = (now, int(size_bytes or 0), bool(is_exact), playlist, eff_resolved)
    with _PLAYLIST_CACHE_LOCK:
        _HLS_PLAYLIST_CACHE[key_url] = entry
        if eff_resolved != key_url:
            _HLS_PLAYLIST_CACHE[eff_resolved] = entry
        if len(_HLS_PLAYLIST_CACHE) > 64:
            cutoff = now - _HLS_PLAYLIST_TTL
            stale = [k for k, v in _HLS_PLAYLIST_CACHE.items() if v[0] < cutoff]
            for k in stale:
                _HLS_PLAYLIST_CACHE.pop(k, None)


def get_cached_hls_playlist(
    m3u8_url: str,
) -> Optional[Tuple[int, bool, ParsedHlsPlaylist, str]]:
    if not m3u8_url:
        return None
    with _PLAYLIST_CACHE_LOCK:
        entry = _HLS_PLAYLIST_CACHE.get(m3u8_url)
        if not entry:
            return None
        ts, sz, is_ex, pl, res_u = entry
        if (time.monotonic() - ts) > _HLS_PLAYLIST_TTL:
            _HLS_PLAYLIST_CACHE.pop(m3u8_url, None)
            return None
        return sz, is_ex, pl, res_u


def _parse_hls_attrs(attr_str: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for m in re.finditer(r'([A-Z0-9-]+)=("([^"]*)"|([^,]*))', attr_str):
        out[m.group(1)] = m.group(3) if m.group(3) is not None else (m.group(4) or "")
    return out


def _guess_height_from_url_or_type(url: str) -> int:
    m = re.search(
        r"(?:M3U8_(?:AUTO|FLV(?:_\d+)?)_|(?:^|[^0-9]))(2160|1440|1080|720|540|480|360|240)(?:p|[^0-9]|$)",
        url or "",
        re.I,
    )
    return int(m.group(1)) if m else 0


def _extract_segment_url_byte_len(seg_url: str) -> int:
    """Extract exact byte size when CDN segment URLs carry `len=`, `clen=`, `size=`, or `range=`."""
    try:
        qs = parse_qs(urlparse(seg_url).query)
        for key in ("len", "clen", "size", "content_length"):
            vals = qs.get(key)
            if vals and vals[0].isdigit() and int(vals[0]) > 0:
                return int(vals[0])
        rvals = qs.get("range")
        if rvals:
            rm = re.match(r"^(\d+)-(\d+)$", rvals[0])
            if rm:
                start_b, end_b = int(rm.group(1)), int(rm.group(2))
                if end_b >= start_b:
                    return end_b - start_b + 1
    except Exception:
        pass
    return 0


def parse_hls_playlist(text: str, base_url: str) -> Optional[ParsedHlsPlaylist]:
    """Parse an `#EXTM3U` master or media playlist into structured variants or segments."""
    if not text:
        return None
    clean_text = text.lstrip("\ufeff \t\r\n")
    if not clean_text.startswith("#EXTM3U"):
        return None

    lines = [ln.strip() for ln in clean_text.splitlines() if ln.strip()]
    res = ParsedHlsPlaylist()

    cur_duration = 0.0
    cur_byterange_len = 0
    cur_byterange_off: Optional[int] = None
    cur_key_method = "NONE"
    cur_key_uri = ""
    cur_key_iv: Optional[bytes] = None
    all_have_exact_len = True
    summed_bytes = 0

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = _parse_hls_attrs(line[len("#EXT-X-MEDIA:") :])
            if attrs.get("TYPE", "").upper() == "AUDIO" and attrs.get("URI"):
                res.has_separate_audio = True
        elif line.startswith("#EXT-X-MAP:"):
            attrs = _parse_hls_attrs(line[len("#EXT-X-MAP:") :])
            if attrs.get("URI"):
                res.init_map_url = urljoin(base_url, attrs["URI"])
        elif line.startswith("#EXT-X-KEY:"):
            attrs = _parse_hls_attrs(line[len("#EXT-X-KEY:") :])
            cur_key_method = attrs.get("METHOD", "NONE").upper()
            cur_key_uri = urljoin(base_url, attrs["URI"]) if attrs.get("URI") else ""
            iv_str = attrs.get("IV", "")
            if iv_str.lower().startswith("0x"):
                try:
                    cur_key_iv = bytes.fromhex(iv_str[2:].zfill(32))
                except Exception:
                    cur_key_iv = None
            else:
                cur_key_iv = None
        elif line.startswith("#EXT-X-BYTERANGE:"):
            br = line[len("#EXT-X-BYTERANGE:") :].strip()
            if "@" in br:
                ln_s, off_s = br.split("@", 1)
                cur_byterange_len = int(ln_s) if ln_s.isdigit() else 0
                cur_byterange_off = int(off_s) if off_s.isdigit() else None
            else:
                cur_byterange_len = int(br) if br.isdigit() else 0
        elif line.startswith("#EXT-X-STREAM-INF:"):
            res.is_master = True
            attrs = _parse_hls_attrs(line[len("#EXT-X-STREAM-INF:") :])
            j = i + 1
            while j < len(lines) and lines[j].startswith("#"):
                j += 1
            if j < len(lines):
                v_url = urljoin(base_url, lines[j])
                w, h = 0, 0
                if "RESOLUTION" in attrs and "x" in attrs["RESOLUTION"]:
                    parts = attrs["RESOLUTION"].lower().split("x", 1)
                    w = int(parts[0]) if parts[0].isdigit() else 0
                    h = int(parts[1]) if parts[1].isdigit() else 0
                if not h and attrs.get("NAME"):
                    nm = re.search(r"(\d{3,4})", attrs["NAME"])
                    if nm:
                        h = int(nm.group(1))
                if not h:
                    h = _guess_height_from_url_or_type(v_url)
                bw = int(attrs.get("BANDWIDTH") or attrs.get("AVERAGE-BANDWIDTH") or "0")
                fps_val = 0
                try:
                    fps_val = int(round(float(attrs.get("FRAME-RATE") or "0")))
                except Exception:
                    fps_val = 0
                res.variants.append(
                    HlsVariant(
                        url=v_url,
                        width=w,
                        height=h,
                        bandwidth=bw,
                        fps=fps_val,
                        name=attrs.get("NAME", ""),
                    )
                )
                i = j
        elif line.startswith("#EXTINF:"):
            dur_part = line[len("#EXTINF:") :].split(",", 1)[0].strip()
            try:
                cur_duration = float(dur_part)
            except Exception:
                cur_duration = 0.0
        elif not line.startswith("#"):
            seg_url = urljoin(base_url, line)
            b_len = cur_byterange_len or _extract_segment_url_byte_len(seg_url)
            if b_len > 0:
                summed_bytes += b_len
            else:
                all_have_exact_len = False
            res.segments.append(
                HlsSegment(
                    index=len(res.segments),
                    url=seg_url,
                    duration=cur_duration,
                    byte_length=b_len,
                    byte_offset=cur_byterange_off,
                    key_method=cur_key_method,
                    key_uri=cur_key_uri,
                    key_iv=cur_key_iv,
                )
            )
            res.duration_sec += max(0.0, cur_duration)
            cur_duration = 0.0
            cur_byterange_len = 0
            cur_byterange_off = None
        i += 1

    if res.variants:
        res.variants.sort(key=lambda v: (v.height, v.bandwidth), reverse=True)
    if res.segments and all_have_exact_len and summed_bytes > 0:
        res.exact_bytes = summed_bytes
    return res


def _fast_get_text(
    url: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
    timeout: float = 6.0,
) -> Tuple[int, str, str]:
    """Fetch text (`#EXTM3U` / HTML / JSON) using Chrome TLS impersonation on TeraBox hosts when available."""
    conn_t = min(3.5, max(2.0, timeout * 0.55))
    if HAS_CURL_CFFI and is_terabox_url(url):
        try:
            r = cffi_requests.get(
                url,
                headers=headers,
                proxies=proxies,
                timeout=(conn_t, timeout),
                allow_redirects=True,
                impersonate="chrome",
            )
            return int(r.status_code), (r.text or ""), str(r.url or url)
        except Exception:
            pass

    r = requests.get(
        url,
        headers=headers,
        proxies=proxies,
        timeout=(conn_t, timeout),
        allow_redirects=True,
    )
    return int(r.status_code), (r.text or ""), str(r.url or url)


def probe_hls_playlist_and_size(
    m3u8_url: str,
    headers: Optional[Dict[str, str]] = None,
    proxies: Optional[Dict[str, str]] = None,
    preferred_height: int = 0,
    timeout: int = 7,
    sample_segments: bool = True,
) -> Tuple[int, bool, Optional[ParsedHlsPlaylist], str]:
    """Fetch an HLS URL, resolve master->media if needed, and cache the parsed playlist.

    Returns `(size_bytes, is_exact, media_playlist, resolved_media_url)`.
    """
    cached = get_cached_hls_playlist(m3u8_url)
    if cached is not None:
        c_sz, c_ex, c_pl, c_url = cached
        if c_sz > 0 or not sample_segments:
            return c_sz, c_ex, c_pl, c_url

    hdrs = dict(headers or {})
    hdrs.setdefault("User-Agent", DEFAULT_UA)
    hdrs.setdefault("Accept", "*/*")

    try:
        status, text, final_u = _fast_get_text(m3u8_url, hdrs, proxies, timeout=float(timeout))
        if status >= 400:
            return 0, False, None, m3u8_url
        parsed = parse_hls_playlist(text, final_u or m3u8_url)
        if not parsed:
            return 0, False, None, final_u or m3u8_url

        media_url = final_u or m3u8_url
        if parsed.is_master and parsed.variants:
            chosen = parsed.variants[0]
            if preferred_height > 0:
                for v in parsed.variants:
                    if v.height == preferred_height:
                        chosen = v
                        break
            st2, txt2, u2 = _fast_get_text(chosen.url, hdrs, proxies, timeout=float(timeout))
            if st2 < 400:
                sub = parse_hls_playlist(txt2, u2 or chosen.url)
                if sub and sub.segments:
                    parsed = sub
                    media_url = u2 or chosen.url

        if not parsed.segments:
            return 0, False, parsed, media_url

        if parsed.exact_bytes > 0:
            cache_hls_playlist(m3u8_url, parsed.exact_bytes, True, parsed, media_url)
            return parsed.exact_bytes, True, parsed, media_url

        if not sample_segments:
            cache_hls_playlist(m3u8_url, 0, False, parsed, media_url)
            return 0, False, parsed, media_url

        # Sample up to 2 representative segments (index 0 and middle) for generic non-TeraBox HLS
        n_segs = len(parsed.segments)
        sample_idxs = [0] if n_segs == 1 else [0, n_segs // 2]
        seg_hdrs = {k: v for k, v in hdrs.items() if k.lower() != "host"}
        sampled: List[Tuple[int, float]] = []

        for idx in sample_idxs:
            seg = parsed.segments[idx]
            sz = _probe_single_segment_size(seg.url, seg_hdrs, proxies, timeout=4)
            if sz > 0:
                sampled.append((sz, seg.duration))

        est_sz = 0
        if sampled:
            total_sample_bytes = sum(s[0] for s in sampled)
            total_sample_dur = sum(s[1] for s in sampled if s[1] > 0)
            if total_sample_dur > 0 and parsed.duration_sec > 0:
                est_sz = max(0, int((total_sample_bytes / total_sample_dur) * parsed.duration_sec))
            else:
                avg_bytes = total_sample_bytes / len(sampled)
                est_sz = max(0, int(avg_bytes * n_segs))

        cache_hls_playlist(m3u8_url, est_sz, False, parsed, media_url)
        return est_sz, False, parsed, media_url
    except Exception:
        return 0, False, None, m3u8_url


def _probe_single_segment_size(
    seg_url: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
    timeout: int = 4,
) -> int:
    q_len = _extract_segment_url_byte_len(seg_url)
    if q_len > 0:
        return q_len
    for strip_cookie in (False, True):
        req_h = dict(headers)
        if strip_cookie:
            req_h.pop("Cookie", None)
            req_h.pop("cookie", None)
        req_h["Range"] = "bytes=0-0"
        try:
            with requests.get(
                seg_url,
                headers=req_h,
                proxies=proxies,
                timeout=(2.5, float(timeout)),
                allow_redirects=True,
                stream=True,
            ) as rg:
                if rg.status_code == 206:
                    cr = rg.headers.get("Content-Range", "")
                    m = re.search(r"/(\d+)$", cr)
                    if m and int(m.group(1)) > 0:
                        return int(m.group(1))
                elif rg.status_code == 200:
                    cl = rg.headers.get("Content-Length", "")
                    if cl.isdigit() and int(cl) > 0:
                        return int(cl)
        except Exception:
            continue
    return 0


# ---------------------------------------------------------------------------
# TeraBox Fast Metadata & Unthrottled Multi-Resolution `/share/streaming`
# ---------------------------------------------------------------------------


def extract_terabox_surl(url: str) -> Optional[str]:
    """Extract canonical bare `surl` (without leading `1` routing marker) from a TeraBox share URL."""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        for key in ("surl", "shorturl"):
            if qs.get(key) and qs[key][0].strip():
                return _clean_surl(qs[key][0])
        m = re.search(r"/s/([A-Za-z0-9_-]+)", parsed.path)
        if m:
            return _clean_surl(m.group(1))
    except Exception:
        pass
    return None


def _clean_surl(raw: str) -> Optional[str]:
    val = (raw or "").strip().strip("/?#")
    if not val:
        return None
    return val[1:] if (len(val) > 8 and val.startswith("1")) else val


def _unwrap_jstoken(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r"%22([A-Za-z0-9_%+/-]{16,})%22", raw)
    cand = unquote(m.group(1)) if m else unquote(raw)
    cand = cand.strip().strip("\"'")
    return cand if len(cand) >= 8 else ""


def _extract_initial_state_share_info(html: str) -> Tuple[Dict[str, str], List[dict]]:
    """Extract `uk`, `shareid`, `sign`, `timestamp`, and `fileInfo` from `window.__INITIAL_STATE__`."""
    tokens: Dict[str, str] = {}
    files: List[dict] = []
    if not html or "__INITIAL_STATE__" not in html:
        return tokens, files
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.+?\})\s*;\s*</script>", html, re.S)
    if not m:
        return tokens, files
    try:
        state = json.loads(m.group(1))
        share_info = ((state.get("pinia") or {}).get("share") or {}).get("shareInfo") or {}
        if isinstance(share_info, dict):
            for k in ("shareid", "uk", "sign", "timestamp", "randsk"):
                if share_info.get(k):
                    tokens[k] = str(share_info[k])
            fi = share_info.get("fileInfo") or share_info.get("file_list")
            if isinstance(fi, list):
                files = [x for x in fi if isinstance(x, dict)]
    except Exception:
        pass
    return tokens, files


def _extract_tokens_from_html(html: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not html:
        return out

    patterns = [
        r'"jsToken"\s*:\s*"function%20fn%28a%29%7Bwindow\.jsToken%20%3D%20a%7D%3Bfn%28%22([^"\\]+)%22%29',
        r'fn\("%28%22([A-Za-z0-9_%+/-]{16,})%22%29"\)',
        r"fn%28%22([A-Za-z0-9_%+/-]{16,})%22%29",
        r'window\.jsToken\s*[:=]\s*["\']([^"\']{8,})["\']',
        r'"jsToken"\s*:\s*"([A-Za-z0-9_+-]{16,})"',
    ]
    for pat in patterns:
        m = re.search(pat, html)
        if m:
            tok = _unwrap_jstoken(m.group(1))
            if tok:
                out["jsToken"] = tok
                break

    for key, char_cls in (
        ("shareid", r"0-9"),
        ("uk", r"0-9"),
        ("sign", r"A-Za-z0-9+/=_-"),
        ("timestamp", r"0-9"),
        ("randsk", r"A-Za-z0-9%+/=_-"),
        ("dp-logid", r"0-9"),
    ):
        m = re.search(
            rf'["\']?{re.escape(key)}["\']?\s*[:=]\s*["\']?([{char_cls}]{{4,}})["\']?',
            html,
            re.I,
        )
        if m:
            out[key] = m.group(1)

    og = re.search(
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        html,
        re.I,
    )
    if og:
        out["title"] = unquote(og.group(1)).replace("&amp;", "&").strip()
    return out


def _cookie_str_to_dict(cookie_str: str) -> Dict[str, str]:
    jar: Dict[str, str] = {}
    for part in (cookie_str or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k:
                jar[k] = v
    return jar


# ---------------------------------------------------------------------------
# Persistent TeraBox Session Vault (`~/.turboidm/terabox_session.json`)
# ---------------------------------------------------------------------------

_SESSION_STORE_LOCK = threading.Lock()
_BROWSER_HARVEST_TRIED = False


def _get_session_store_path() -> Path:
    return get_app_data_dir() / "terabox_session.json"


def save_terabox_session(cookie_dict: Dict[str, str], home_origin: str = "") -> None:
    """Persist authenticated TeraBox cookies (`ndus`, etc.) so manual desktop pastes also get P2SP speed."""
    ndus = (cookie_dict.get("ndus") or "").strip()
    if len(ndus) < 12:
        return
    keep_keys = ("ndus", "ndut_fmt", "browserid", "csrfToken", "lang", "BDUSS")
    clean = {k: cookie_dict[k] for k in keep_keys if cookie_dict.get(k)}
    if not clean.get("ndus"):
        return
    with _SESSION_STORE_LOCK:
        path = _get_session_store_path()
        prev_origin = ""
        if not home_origin and path.exists():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(old, dict):
                    prev_origin = str(old.get("home_origin") or "")
            except Exception:
                pass
        payload = {
            "cookies": clean,
            "home_origin": home_origin or prev_origin,
            "updated_at": time.time(),
        }
        try:
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass


def load_terabox_session() -> Tuple[Dict[str, str], str]:
    """Load persisted TeraBox cookies & home origin from `~/.turboidm/terabox_session.json`."""
    global _BROWSER_HARVEST_TRIED
    with _SESSION_STORE_LOCK:
        path = _get_session_store_path()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cks = raw.get("cookies")
                    if isinstance(cks, dict) and len(str(cks.get("ndus") or "")) >= 12:
                        return (
                            {str(k): str(v) for k, v in cks.items() if k and v},
                            str(raw.get("home_origin") or ""),
                        )
            except Exception:
                pass

    # One-time best-effort local Chromium/Firefox cookie check when no session has been saved yet
    if not _BROWSER_HARVEST_TRIED:
        _BROWSER_HARVEST_TRIED = True
        try:
            from yt_dlp.cookies import extract_cookies_from_browser  # type: ignore

            for browser_name in ("chrome", "edge", "brave", "firefox"):
                try:
                    cj = extract_cookies_from_browser(browser_name)
                    harvested: Dict[str, str] = {}
                    home_dom = ""
                    for c in cj:
                        dom = str(getattr(c, "domain", "") or "").lstrip(".").lower()
                        if not any(m in dom for m in TERABOX_DOMAIN_MARKERS):
                            continue
                        cname = str(getattr(c, "name", "") or "")
                        cval = str(getattr(c, "value", "") or "")
                        if cname and cval and cname not in harvested:
                            harvested[cname] = cval
                            if cname == "ndus" and not home_dom:
                                home_dom = dom
                    if len(harvested.get("ndus", "")) >= 12:
                        inferred_origin = (
                            f"https://dm.{home_dom}"
                            if home_dom in ("terabox.app", "1024terabox.com")
                            else (f"https://{home_dom}" if home_dom else "")
                        )
                        save_terabox_session(harvested, inferred_origin)
                        return harvested, inferred_origin
                except Exception:
                    continue
        except Exception:
            pass

    return {}, ""


def _merge_terabox_cookies(raw_cookie_str: str) -> Tuple[Dict[str, str], str]:
    """Merge live Chrome extension cookies with saved `~/.turboidm/terabox_session.json` fallback."""
    incoming = _cookie_str_to_dict(raw_cookie_str)
    hint_dom = incoming.pop("__tb_home_dom", "").strip().lstrip(".").lower()
    hint_origin = ""
    if hint_dom:
        if hint_dom in ("terabox.app", "1024terabox.com"):
            hint_origin = f"https://dm.{hint_dom}"
        elif hint_dom.startswith(("http://", "https://")):
            hint_origin = hint_dom.rstrip("/")
        else:
            hint_origin = f"https://{hint_dom}"

    if len(incoming.get("ndus", "")) >= 12:
        save_terabox_session(incoming, hint_origin)
        return incoming, hint_origin

    saved_cks, saved_origin = load_terabox_session()
    if saved_cks:
        merged = dict(saved_cks)
        merged.update(incoming)
        return merged, (hint_origin or saved_origin)
    return incoming, hint_origin


# ---------------------------------------------------------------------------
# Authenticated Cloud-Transfer + Official PCS `locatedownload` P2SP Engine
# ---------------------------------------------------------------------------


@dataclass
class TeraBoxAuthContext:
    home_origin: str
    bdstoken: str
    js_token: str
    ndus: str
    created_at: float


_AUTH_CACHE_LOCK = threading.Lock()
_AUTH_CONTEXT_CACHE: Dict[str, TeraBoxAuthContext] = {}
_AUTH_CACHE_TTL = 900.0  # 15 minutes
_LAST_CACHE_PRUNE_TS = 0.0


def _gen_auth_logid(ndus: str = "") -> str:
    seed = f"{int(time.time() * 1000)}{(ndus or 'turboidm')[:8]}{random.randint(1000, 9999)}"
    return hashlib.md5(seed.encode("utf-8")).hexdigest().upper()


def _format_cookie_header(cookie_dict: Dict[str, str], extra_tsid: str = "") -> str:
    merged = {
        k: v
        for k, v in cookie_dict.items()
        if k and v and not k.startswith("__tb_")
    }
    if extra_tsid:
        merged["TSID"] = extra_tsid
    return "; ".join(f"{k}={v}" for k, v in merged.items())


def _extract_bdstoken_and_jstoken(html: str) -> Tuple[str, str]:
    if not html:
        return "", ""
    bdstoken = ""
    m_bds = re.search(
        r'["\']?bdstoken["\']?\s*[:=]\s*["\']([A-Za-z0-9_-]{8,})["\']',
        html,
    )
    if m_bds:
        cand_bds = m_bds.group(1).strip()
        if cand_bds.lower() not in ("null", "undefined", "false"):
            bdstoken = cand_bds

    js_tok = _extract_tokens_from_html(html).get("jsToken", "")
    if not js_tok:
        try:
            dec = unquote(unquote(html))
            m_fn = re.search(r'fn\(["\']([A-Fa-f0-9]{32,})["\']\)', dec)
            if m_fn:
                js_tok = m_fn.group(1).strip()
        except Exception:
            pass
    return bdstoken, js_tok


def _prefix_to_origin(prefix: str, ref_origin: str) -> str:
    p = (prefix or "").strip().lower().strip(".")
    if not p:
        return ref_origin
    host = (urlparse(ref_origin).hostname or "1024terabox.com").lower()
    parts = host.split(".")
    root_dom = ".".join(parts[-2:]) if len(parts) >= 2 else "1024terabox.com"
    if "." in p:
        return f"https://{p}"
    return f"https://{p}.{root_dom}"


def _resolve_terabox_auth_context(
    cookie_dict: Dict[str, str],
    preferred_origins: List[str],
    ua: str,
    proxies: Optional[Dict[str, str]],
    force_refresh: bool = False,
) -> Optional[TeraBoxAuthContext]:
    """Scrape `bdstoken` & `jsToken` for a logged-in `ndus` session without redirect loops."""
    ndus = (cookie_dict.get("ndus") or "").strip()
    if len(ndus) < 12:
        return None

    cache_key = hashlib.sha256(ndus.encode("utf-8")).hexdigest()[:16]
    if not force_refresh:
        with _AUTH_CACHE_LOCK:
            cached = _AUTH_CONTEXT_CACHE.get(cache_key)
            if cached and (time.monotonic() - cached.created_at) < _AUTH_CACHE_TTL:
                return cached

    cand_origins: List[str] = []
    for o in list(preferred_origins) + list(AUTH_API_ORIGINS):
        o_clean = (o or "").strip().rstrip("/")
        if o_clean and o_clean not in cand_origins:
            cand_origins.append(o_clean)

    ck_header = _format_cookie_header(cookie_dict)
    sess = _create_terabox_session(ua or DEFAULT_UA, cookie_dict, cand_origins[0] + "/", proxies)
    try:
        for base in cand_origins[:5]:
            cur_base = base
            is_local = (urlparse(cur_base).hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
            nav_hdrs = {
                "User-Agent": ua or DEFAULT_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Cookie": ck_header,
                "Referer": f"{cur_base}/",
                "Upgrade-Insecure-Requests": "1",
            }
            try:
                html = ""
                # Follow at most 3 non-login redirects manually so expired `ndus` fails in <0.2s!
                target_u = f"{cur_base}/main"
                for _hop in range(4):
                    if HAS_CURL_CFFI and not is_local:
                        r_m = cffi_requests.get(
                            target_u,
                            headers=nav_hdrs,
                            proxies=proxies,
                            timeout=(2.5, 4.5),
                            allow_redirects=False,
                            impersonate="chrome",
                        )
                    else:
                        r_m = sess.get(
                            target_u,
                            headers=nav_hdrs,
                            timeout=(2.5, 4.5),
                            allow_redirects=False,
                        )
                    if r_m.status_code in (301, 302, 303, 307, 308):
                        loc = str(r_m.headers.get("Location") or "").strip()
                        if not loc or any(x in loc.lower() for x in ("/login", "passport", "signin")):
                            html = ""
                            break
                        target_u = urljoin(target_u, loc)
                        tp = urlparse(target_u)
                        if tp.netloc:
                            cur_base = f"{tp.scheme or 'https'}://{tp.netloc}"
                            nav_hdrs["Referer"] = f"{cur_base}/"
                        continue
                    if r_m.status_code < 400:
                        html = r_m.text or ""
                    break

                bdstoken, js_tok = _extract_bdstoken_and_jstoken(html)

                # Fast JSON fallback `/api/gettemplatevariable` (also handles `errno == -6` Url-Domain-Prefix!)
                if not bdstoken:
                    for _attempt_p in range(2):
                        r_tv = sess.get(
                            f"{cur_base}/api/gettemplatevariable",
                            params={
                                "app_id": APP_ID,
                                "web": "1",
                                "channel": "dubox",
                                "clienttype": "0",
                                "fields": json.dumps(["bdstoken", "token", "uk"]),
                            },
                            headers={
                                "User-Agent": ua or DEFAULT_UA,
                                "Accept": "application/json, text/plain, */*",
                                "Referer": f"{cur_base}/main",
                                "Cookie": ck_header,
                                "X-Requested-With": "XMLHttpRequest",
                            },
                            timeout=(2.2, 3.8),
                            allow_redirects=False,
                        )
                        tv_data = r_tv.json() if r_tv.content else {}
                        errno_tv = int(tv_data.get("errno") or 0)
                        if errno_tv == -6:
                            pfx = str(r_tv.headers.get("Url-Domain-Prefix") or "")
                            if pfx:
                                cur_base = _prefix_to_origin(pfx, cur_base)
                                continue
                        res_obj = tv_data.get("result") or {}
                        if errno_tv == 0 and isinstance(res_obj, dict):
                            cand_bds = str(res_obj.get("bdstoken") or "").strip()
                            if cand_bds and cand_bds.lower() != "null":
                                bdstoken = cand_bds
                        break

                if not bdstoken or bdstoken.lower() == "null":
                    continue

                if not js_tok:
                    try:
                        r_wap = sess.get(
                            f"{cur_base}/main?category=all",
                            headers=nav_hdrs,
                            timeout=(2.0, 3.5),
                            allow_redirects=False,
                        )
                        if r_wap.status_code < 400 and r_wap.text:
                            _, js_tok = _extract_bdstoken_and_jstoken(r_wap.text)
                    except Exception:
                        pass

                ctx = TeraBoxAuthContext(
                    home_origin=cur_base,
                    bdstoken=bdstoken,
                    js_token=js_tok,
                    ndus=ndus,
                    created_at=time.monotonic(),
                )
                with _AUTH_CACHE_LOCK:
                    _AUTH_CONTEXT_CACHE[cache_key] = ctx
                save_terabox_session(cookie_dict, cur_base)
                return ctx
            except Exception:
                continue
    finally:
        try:
            sess.close()
        except Exception:
            pass
    return None


def _probe_p2sp_url(
    cand_url: str,
    p2sp_headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
) -> Tuple[str, int, bool]:
    """Verify a PCS `locatedownload` URL returns HTTP 200/206 binary media (not 403 JSON)."""
    req_h = {
        k: v
        for k, v in p2sp_headers.items()
        if v and not k.lower().startswith("x-turboidm-")
    }
    req_h["Range"] = "bytes=0-4095"
    req_h["Accept-Encoding"] = "identity"
    host = (urlparse(cand_url).hostname or "").lower()
    is_local = host in ("127.0.0.1", "localhost", "::1")

    if HAS_CURL_CFFI and not is_local:
        try:
            r = cffi_requests.get(
                cand_url,
                headers=req_h,
                proxies=proxies,
                timeout=(2.5, 4.5),
                allow_redirects=True,
                impersonate="chrome",
                http_version=CFFI_HTTP_V1_1,
            )
            if r.status_code in (200, 206):
                ct = (r.headers.get("Content-Type") or "").lower()
                body = r.content or b""
                if (
                    "text/html" not in ct
                    and "application/json" not in ct
                    and not body[:32].lstrip().lower().startswith((b"<!doctype", b"<html", b'{"error_code"', b'{"errno"'))
                ):
                    sz = 0
                    if r.status_code == 206:
                        m = re.search(r"/(\d+)$", r.headers.get("Content-Range", ""))
                        if m:
                            sz = int(m.group(1))
                    if sz <= 0:
                        cl = r.headers.get("Content-Length", "")
                        if cl.isdigit():
                            sz = int(cl)
                    return str(r.url or cand_url), sz, (r.status_code == 206)
        except Exception:
            pass

    try:
        with requests.get(
            cand_url,
            headers=req_h,
            proxies=proxies,
            timeout=(2.5, 4.5),
            allow_redirects=True,
            stream=True,
        ) as resp:
            if resp.status_code not in (200, 206):
                return "", 0, False
            ct = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ct or "application/json" in ct:
                return "", 0, False
            sample = next(resp.iter_content(chunk_size=4096), b"")
            if sample[:32].lstrip().lower().startswith((b"<!doctype", b"<html", b'{"error_code"', b'{"errno"')):
                return "", 0, False
            sz = 0
            if resp.status_code == 206:
                m = re.search(r"/(\d+)$", resp.headers.get("Content-Range", ""))
                if m:
                    sz = int(m.group(1))
            if sz <= 0:
                cl = resp.headers.get("Content-Length", "")
                if cl.isdigit():
                    sz = int(cl)
            return str(resp.url or cand_url), sz, (resp.status_code == 206)
    except Exception:
        return "", 0, False


def _locate_owned_pcs_mirrors(
    sess: Any,
    ctx: TeraBoxAuthContext,
    my_path: str,
    my_fs_id: str,
    cookie_dict: Dict[str, str],
    sekey: str,
    proxies: Optional[Dict[str, str]],
) -> Tuple[List[str], int, Dict[str, str]]:
    """Mint official unthrottled P2SP CDN mirrors via PCS `method=locatedownload&clienttype=17&vip=2`."""
    ck_str = _format_cookie_header(cookie_dict, extra_tsid=sekey)
    logid = _gen_auth_logid(ctx.ndus)
    home = ctx.home_origin
    is_local = (urlparse(home).hostname or "").lower() in ("127.0.0.1", "localhost", "::1")

    baseline_dlink = ""
    meta_size = 0
    if my_fs_id:
        try:
            q_fm = {
                "app_id": APP_ID,
                "web": "1",
                "channel": "dubox",
                "clienttype": "0",
                "dp-logid": logid,
                "fsids": json.dumps([int(my_fs_id)]) if my_fs_id.isdigit() else f"[{my_fs_id}]",
                "dlink": "1",
                "thumb": "0",
                "bdstoken": ctx.bdstoken,
            }
            if ctx.js_token:
                q_fm["jsToken"] = ctx.js_token
            r_fm = sess.get(
                f"{home}/api/filemetas",
                params=q_fm,
                headers={
                    "User-Agent": DEFAULT_UA,
                    "Accept": "application/json, text/plain, */*",
                    "Referer": f"{home}/main",
                    "Cookie": ck_str,
                },
                timeout=(2.5, 4.5),
            )
            fm_json = r_fm.json() if r_fm.content else {}
            info_list = fm_json.get("info") or fm_json.get("list") or []
            if isinstance(info_list, list) and info_list:
                f_entry = info_list[0] or {}
                baseline_dlink = str(f_entry.get("dlink") or "").replace("&amp;", "&").strip()
                meta_size = int(f_entry.get("size") or 0)
        except Exception:
            pass

    encoded_path = quote(my_path, safe="")
    pcs_bases: List[str] = [home]
    if not is_local:
        for po in PCS_LOCATE_ORIGINS:
            if po not in pcs_bases:
                pcs_bases.append(po)

    pcs_urls: List[str] = []
    for pcs_base in pcs_bases[:3]:
        locate_url = (
            f"{pcs_base}/rest/2.0/pcs/file"
            f"?ant=1&app_id={APP_ID}&channel=0&check_blue=1&clienttype=17"
            f"&method=locatedownload&path={encoded_path}&vip=2"
        )
        p2sp_req_hdrs = {
            "User-Agent": P2SP_UA,
            "Accept": "*/*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": f"{home}/",
            "Cookie": ck_str,
        }
        try:
            if HAS_CURL_CFFI and not is_local:
                mr = cffi_requests.post(
                    locate_url,
                    data=" =",
                    headers=p2sp_req_hdrs,
                    proxies=proxies,
                    timeout=(2.8, 5.0),
                    allow_redirects=True,
                    impersonate="chrome",
                )
            else:
                mr = sess.post(
                    locate_url,
                    data=" =",
                    headers=p2sp_req_hdrs,
                    timeout=(2.8, 5.0),
                    allow_redirects=True,
                )
            if mr.status_code >= 400 or not mr.content:
                continue
            m_data = mr.json()
            for u_obj in m_data.get("urls") or []:
                if isinstance(u_obj, dict):
                    u_str = str(u_obj.get("url") or "").replace("&amp;", "&").strip()
                    if u_str.startswith(("http://", "https://")) and u_str not in pcs_urls:
                        pcs_urls.append(u_str)
            direct_dl = str(m_data.get("dlink") or "").replace("&amp;", "&").strip()
            if direct_dl.startswith(("http://", "https://")) and direct_dl not in pcs_urls:
                pcs_urls.append(direct_dl)
            if pcs_urls:
                break
        except Exception:
            continue

    if baseline_dlink and baseline_dlink not in pcs_urls:
        pcs_urls.append(baseline_dlink)

    if not pcs_urls:
        return [], 0, {}

    dl_hdrs = {
        "User-Agent": P2SP_UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Connection": "keep-alive",
        "Referer": f"{home}/",
        "Cookie": ck_str,
        "X-TurboIDM-P2SP": "1",
        "X-TurboIDM-Cleanup-Path": my_path,
        "X-TurboIDM-Cleanup-Fid": str(my_fs_id or ""),
        "X-TurboIDM-Home-Origin": home,
    }

    # Verify lead mirror responds 200/206 with binary stream (and capture exact Content-Range size)
    verified_urls: List[str] = []
    exact_sz = meta_size
    for idx, cand_u in enumerate(pcs_urls):
        if idx == 0 or not verified_urls:
            fin_u, pr_sz, _ = _probe_p2sp_url(cand_u, dl_hdrs, proxies)
            if fin_u:
                verified_urls.append(cand_u)
                if pr_sz > 0:
                    exact_sz = pr_sz
        else:
            verified_urls.append(cand_u)

    if not verified_urls:
        return [], 0, {}

    dl_hdrs["X-TurboIDM-Mirror-Pool"] = json.dumps(verified_urls)
    return verified_urls, exact_sz, dl_hdrs


def _prune_old_cache_entries_async(
    home_origin: str,
    bdstoken: str,
    js_token: str,
    cookie_str: str,
    stale_paths: List[str],
    proxies: Optional[Dict[str, str]],
) -> None:
    if not stale_paths or not bdstoken:
        return

    def _bg() -> None:
        try:
            q = {
                "app_id": APP_ID,
                "web": "1",
                "channel": "dubox",
                "clienttype": "0",
                "opera": "delete",
                "async": "2",
                "onnest": "fail",
                "bdstoken": bdstoken,
            }
            if js_token:
                q["jsToken"] = js_token
            requests.post(
                f"{home_origin}/api/filemanager",
                params=q,
                data={"filelist": json.dumps(stale_paths)},
                headers={
                    "User-Agent": DEFAULT_UA,
                    "Referer": f"{home_origin}/main",
                    "Origin": home_origin,
                    "Cookie": cookie_str,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                proxies=proxies,
                timeout=(3.0, 6.0),
            )
        except Exception:
            pass

    threading.Thread(target=_bg, name="TeraBoxCachePrune", daemon=True).start()


def cleanup_terabox_cache_file_async(
    remote_path: str,
    home_origin: str,
    cookie_str: str,
    proxies: Optional[Dict[str, str]] = None,
) -> None:
    """Delete temporary `/TurboIDM_Cache/...` cloud copy once local download completes 100%."""
    if not remote_path or not remote_path.startswith(TERABOX_CACHE_DIR + "/"):
        return

    def _worker() -> None:
        try:
            ck_dict, saved_home = _merge_terabox_cookies(cookie_str)
            eff_home = (home_origin or saved_home or "").strip().rstrip("/")
            ctx = _resolve_terabox_auth_context(
                ck_dict,
                [eff_home] if eff_home else [],
                DEFAULT_UA,
                proxies,
            )
            if not ctx:
                return
            q = {
                "app_id": APP_ID,
                "web": "1",
                "channel": "dubox",
                "clienttype": "0",
                "opera": "delete",
                "async": "2",
                "onnest": "fail",
                "bdstoken": ctx.bdstoken,
            }
            if ctx.js_token:
                q["jsToken"] = ctx.js_token
            requests.post(
                f"{ctx.home_origin}/api/filemanager",
                params=q,
                data={"filelist": json.dumps([remote_path])},
                headers={
                    "User-Agent": DEFAULT_UA,
                    "Referer": f"{ctx.home_origin}/main",
                    "Origin": ctx.home_origin,
                    "Cookie": _format_cookie_header(ck_dict),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                proxies=proxies,
                timeout=(3.0, 6.0),
            )
        except Exception:
            pass

    threading.Thread(target=_worker, name="TeraBoxCacheCleanup", daemon=True).start()


def _transfer_and_locate_p2sp(
    chosen_file: dict,
    surl: str,
    share_origin: str,
    tokens: Dict[str, str],
    cookie_dict: Dict[str, str],
    preferred_home: str,
    ua: str,
    proxies: Optional[Dict[str, str]],
    need_owned_hls: bool = False,
) -> Tuple[List[str], int, Dict[str, str], List[Tuple[int, str, ParsedHlsPlaylist, str]]]:
    """Transfer shared file to `/TurboIDM_Cache` and resolve unthrottled P2SP mirrors + owned HLS."""
    global _LAST_CACHE_PRUNE_TS
    if len(cookie_dict.get("ndus") or "") < 12:
        return [], 0, {}, []

    fs_id = str(chosen_file.get("fs_id") or chosen_file.get("fid") or "").strip()
    share_id = str(tokens.get("shareid") or "").strip()
    uk = str(tokens.get("uk") or "").strip()
    if not fs_id:
        return [], 0, {}, []

    pref_origins: List[str] = []
    for cand_o in (preferred_home, share_origin):
        if cand_o and cand_o not in pref_origins:
            pref_origins.append(cand_o)

    ctx = _resolve_terabox_auth_context(cookie_dict, pref_origins, ua, proxies)
    if not ctx:
        return [], 0, {}, []

    sekey = unquote(tokens.get("randsk") or "")
    ck_str = _format_cookie_header(cookie_dict, extra_tsid=sekey)
    sess = _create_terabox_session(ua or DEFAULT_UA, cookie_dict, f"{ctx.home_origin}/main", proxies)
    if sekey:
        try:
            sess.cookies.set("TSID", sekey)
        except Exception:
            pass

    target_name = str(chosen_file.get("server_filename") or "").strip()
    target_size = int(chosen_file.get("size") or 0)
    target_stem = target_name.rsplit(".", 1)[0].lower() if "." in target_name else target_name.lower()

    def _list_cache_dir(home_base: str, bds: str, jst: str) -> Tuple[Optional[dict], List[str], bool]:
        """Return `(matched_entry, stale_paths, dir_exists)`."""
        q_ls = {
            "app_id": APP_ID,
            "web": "1",
            "channel": "dubox",
            "clienttype": "0",
            "dir": TERABOX_CACHE_DIR,
            "num": "100",
            "page": "1",
            "order": "time",
            "desc": "1",
            "bdstoken": bds,
        }
        if jst:
            q_ls["jsToken"] = jst
        try:
            r = sess.get(
                f"{home_base}/api/list",
                params=q_ls,
                headers={
                    "User-Agent": ua or DEFAULT_UA,
                    "Accept": "application/json, text/plain, */*",
                    "Referer": f"{home_base}/main",
                    "Cookie": ck_str,
                    "X-Requested-With": "XMLHttpRequest",
                },
                timeout=(2.5, 4.5),
            )
            d = r.json() if r.content else {}
        except Exception:
            return None, [], False
        errno_val = int(d.get("errno") or 0)
        if errno_val in (-9, 2):
            return None, [], False
        if errno_val != 0 or not isinstance(d.get("list"), list):
            return None, [], True

        now_epoch = time.time()
        matched: Optional[dict] = None
        stale: List[str] = []
        for item in d["list"]:
            if not isinstance(item, dict) or int(item.get("isdir") or 0) == 1:
                continue
            iname = str(item.get("server_filename") or "")
            isize = int(item.get("size") or 0)
            ipath = str(item.get("path") or "")
            mtime = int(item.get("server_mtime") or item.get("local_mtime") or 0)

            name_match = bool(target_name) and (
                iname == target_name
                or (target_stem and iname.lower().startswith(target_stem))
            )
            size_match = (target_size <= 0) or (isize == target_size)
            if matched is None and name_match and size_match and ipath:
                matched = item
            elif ipath and mtime > 0 and (now_epoch - mtime) > 21600:
                stale.append(ipath)
        return matched, stale, True

    def _ensure_cache_dir(home_base: str, bds: str, jst: str) -> None:
        q_cr = {
            "a": "commit",
            "app_id": APP_ID,
            "web": "1",
            "channel": "dubox",
            "clienttype": "0",
            "bdstoken": bds,
        }
        if jst:
            q_cr["jsToken"] = jst
        sess.post(
            f"{home_base}/api/create",
            params=q_cr,
            data={
                "path": TERABOX_CACHE_DIR,
                "isdir": "1",
                "size": "0",
                "block_list": "[]",
                "method": "post",
            },
            headers={
                "User-Agent": ua or DEFAULT_UA,
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": home_base,
                "Referer": f"{home_base}/main",
                "Cookie": ck_str,
            },
            timeout=(2.5, 4.5),
        )

    try:
        eff_js = ctx.js_token or tokens.get("jsToken") or ""
        cached_entry, stale_list, dir_exists = _list_cache_dir(ctx.home_origin, ctx.bdstoken, eff_js)
        if stale_list and (time.monotonic() - _LAST_CACHE_PRUNE_TS) > 300.0:
            _LAST_CACHE_PRUNE_TS = time.monotonic()
            _prune_old_cache_entries_async(
                ctx.home_origin, ctx.bdstoken, eff_js, ck_str, stale_list[:20], proxies
            )

        my_path = str((cached_entry or {}).get("path") or "")
        my_fs_id = str((cached_entry or {}).get("fs_id") or "")

        if not my_path and share_id and uk:
            if not dir_exists:
                _ensure_cache_dir(ctx.home_origin, ctx.bdstoken, eff_js)

            profiles = [
                ("0", ua or DEFAULT_UA),
                ("12", PC_CLIENT_UA),
                ("5", ANDROID_WEB_UA),
            ]
            transferred_ok = False
            for ct_code, prof_ua in profiles:
                logid = _gen_auth_logid(ctx.ndus)
                q_tr = {
                    "app_id": APP_ID,
                    "web": "1" if ct_code == "0" else "0",
                    "channel": "dubox",
                    "clienttype": ct_code,
                    "dp-logid": logid,
                    "shareid": share_id,
                    "from": uk,
                    "ondup": "newcopy",
                    "async": "2",
                    "bdstoken": ctx.bdstoken,
                    "logid": logid,
                }
                if eff_js:
                    q_tr["jsToken"] = eff_js
                if sekey:
                    q_tr["sekey"] = sekey

                fs_val = int(fs_id) if fs_id.isdigit() else fs_id
                tr_hdrs = {
                    "User-Agent": prof_ua,
                    "Accept": "application/json, text/plain, */*",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": ctx.home_origin,
                    "Referer": f"{ctx.home_origin}/sharing/link?surl={surl}" if surl else f"{ctx.home_origin}/main",
                    "Cookie": ck_str,
                    "X-Requested-With": "XMLHttpRequest",
                }
                r_tr = sess.post(
                    f"{ctx.home_origin}/share/transfer",
                    params=q_tr,
                    data={
                        "fsidlist": json.dumps([fs_val]),
                        "path": TERABOX_CACHE_DIR,
                    },
                    headers=tr_hdrs,
                    timeout=(3.0, 6.0),
                )
                tr_json = r_tr.json() if r_tr.content else {}
                errno_tr = int(tr_json.get("errno") or 0)

                if errno_tr == -6:
                    pfx = str(r_tr.headers.get("Url-Domain-Prefix") or "")
                    if pfx:
                        new_home = _prefix_to_origin(pfx, ctx.home_origin)
                        new_ctx = _resolve_terabox_auth_context(
                            cookie_dict, [new_home], ua, proxies, force_refresh=True
                        )
                        if new_ctx:
                            ctx = new_ctx
                            eff_js = ctx.js_token or eff_js
                            continue

                if errno_tr == 2:
                    _ensure_cache_dir(ctx.home_origin, ctx.bdstoken, eff_js)
                    r_tr = sess.post(
                        f"{ctx.home_origin}/share/transfer",
                        params=q_tr,
                        data={"fsidlist": json.dumps([fs_val]), "path": TERABOX_CACHE_DIR},
                        headers=tr_hdrs,
                        timeout=(3.0, 6.0),
                    )
                    tr_json = r_tr.json() if r_tr.content else {}
                    errno_tr = int(tr_json.get("errno") or 0)

                if errno_tr in (0, 12, -8):
                    task_id = str(
                        tr_json.get("task_id")
                        or ((tr_json.get("extra") or {}).get("task_id") if isinstance(tr_json.get("extra"), dict) else "")
                        or ""
                    ).strip()
                    if task_id:
                        for _poll in range(8):
                            time.sleep(0.30)
                            r_tq = sess.get(
                                f"{ctx.home_origin}/share/taskquery",
                                params={
                                    "app_id": APP_ID,
                                    "web": "1",
                                    "channel": "dubox",
                                    "clienttype": "0",
                                    "taskid": task_id,
                                    "bdstoken": ctx.bdstoken,
                                },
                                headers={
                                    "User-Agent": ua or DEFAULT_UA,
                                    "Referer": f"{ctx.home_origin}/main",
                                    "Cookie": ck_str,
                                },
                                timeout=(2.0, 3.5),
                            )
                            tq_json = r_tq.json() if r_tq.content else {}
                            if str(tq_json.get("status") or "").lower() in ("success", "failed"):
                                break

                    extra_list = (
                        (tr_json.get("extra") or {}).get("list")
                        if isinstance(tr_json.get("extra"), dict)
                        else None
                    )
                    if isinstance(extra_list, list) and extra_list:
                        first_ex = extra_list[0] or {}
                        if first_ex.get("to"):
                            my_path = str(first_ex["to"])
                        if first_ex.get("to_fs_id"):
                            my_fs_id = str(first_ex["to_fs_id"])
                    transferred_ok = True
                    break

            if transferred_ok and (not my_path or not my_fs_id):
                found_after, _, _ = _list_cache_dir(ctx.home_origin, ctx.bdstoken, eff_js)
                if found_after:
                    my_path = str(found_after.get("path") or my_path)
                    my_fs_id = str(found_after.get("fs_id") or my_fs_id)

        if not my_path:
            return [], 0, {}, []

        # Run PCS `locatedownload` + optional owned `/api/streaming` HLS in parallel!
        owned_hls_hits: List[Tuple[int, str, ParsedHlsPlaylist, str]] = []

        def _probe_owned_hls(m_type: str, h_val: int) -> Optional[Tuple[int, str, ParsedHlsPlaylist, str]]:
            q_os = {
                "app_id": APP_ID,
                "web": "1",
                "channel": "dubox",
                "clienttype": "1",
                "dp-logid": _gen_auth_logid(ctx.ndus),
                "path": my_path,
                "type": m_type,
                "bdstoken": ctx.bdstoken,
                "isplayer": "1",
                "check_blue": "1",
                "resolution": f"{h_val}p",
            }
            if eff_js:
                q_os["jsToken"] = eff_js
            os_url = f"{ctx.home_origin}/api/streaming?{urlencode(q_os)}"
            os_hdrs = {
                "User-Agent": ua or DEFAULT_UA,
                "Referer": f"{ctx.home_origin}/main",
                "Origin": ctx.home_origin,
                "Cookie": ck_str,
            }
            _, _, pl, _ = probe_hls_playlist_and_size(
                os_url,
                headers=os_hdrs,
                proxies=proxies,
                preferred_height=h_val,
                timeout=4,
                sample_segments=False,
            )
            if pl and len(pl.segments) >= 2:
                return h_val, m_type, pl, os_url
            return None

        if need_owned_hls and _is_playable_entry(chosen_file):
            with ThreadPoolExecutor(max_workers=4) as pool:
                pcs_fut = pool.submit(
                    _locate_owned_pcs_mirrors, sess, ctx, my_path, my_fs_id, cookie_dict, sekey, proxies
                )
                hls_futs = [
                    pool.submit(_probe_owned_hls, mt, hh)
                    for mt, hh in (
                        ("M3U8_AUTO_1080", 1080),
                        ("M3U8_AUTO_720", 720),
                        ("M3U8_AUTO_480", 480),
                    )
                ]
                pcs_urls, pcs_sz, pcs_hdrs = pcs_fut.result()
                for hf in hls_futs:
                    try:
                        hr = hf.result()
                        if hr:
                            owned_hls_hits.append(hr)
                    except Exception:
                        pass
        else:
            pcs_urls, pcs_sz, pcs_hdrs = _locate_owned_pcs_mirrors(
                sess, ctx, my_path, my_fs_id, cookie_dict, sekey, proxies
            )

        return pcs_urls, pcs_sz, pcs_hdrs, owned_hls_hits
    except Exception:
        return [], 0, {}, []
    finally:
        try:
            sess.close()
        except Exception:
            pass


def refresh_terabox_p2sp_links(
    source_url: str,
    headers: Optional[Dict[str, str]] = None,
    proxies: Optional[Dict[str, str]] = None,
) -> Tuple[List[str], Dict[str, str]]:
    """Fast mid-download token refresher for HTTP 401/403/410 on long P2SP transfers."""
    hdrs = dict(headers or {})
    ck_dict, saved_home = _merge_terabox_cookies(str(hdrs.get("Cookie") or ""))
    cached_path = str(hdrs.get("X-TurboIDM-Cleanup-Path") or "").strip()
    cached_fid = str(hdrs.get("X-TurboIDM-Cleanup-Fid") or "").strip()
    home_hint = str(hdrs.get("X-TurboIDM-Home-Origin") or saved_home or "").strip()

    # Fast 0.3s path: if file is already in `/TurboIDM_Cache`, call `locatedownload` directly!
    if cached_path and len(ck_dict.get("ndus") or "") >= 12:
        ctx = _resolve_terabox_auth_context(
            ck_dict, [home_hint] if home_hint else [], DEFAULT_UA, proxies
        )
        if ctx:
            sess = _create_terabox_session(DEFAULT_UA, ck_dict, f"{ctx.home_origin}/main", proxies)
            try:
                sekey = ck_dict.get("TSID", "")
                urls, _sz, new_hdrs = _locate_owned_pcs_mirrors(
                    sess, ctx, cached_path, cached_fid, ck_dict, sekey, proxies
                )
                if urls:
                    new_hdrs["X-TurboIDM-Source-Page"] = source_url
                    return urls, new_hdrs
            finally:
                try:
                    sess.close()
                except Exception:
                    pass

    # Full re-extraction fallback
    if source_url and is_terabox_url(source_url):
        tb = extract_terabox_info(
            source_url,
            chrome_cookies=_format_cookie_header(ck_dict),
            proxies=proxies,
        )
        for fmt in tb.get("formats") or []:
            d_u = str(fmt.get("direct_url") or "")
            if d_u and not is_hls_like_url(d_u):
                fh = dict(fmt.get("http_headers") or {})
                pool_raw = fh.get("X-TurboIDM-Mirror-Pool", "")
                try:
                    pool_list = json.loads(pool_raw) if pool_raw else [d_u]
                except Exception:
                    pool_list = [d_u]
                return [u for u in pool_list if isinstance(u, str) and u], fh
    return [], {}


def _create_terabox_session(
    ua: str,
    cookie_dict: Dict[str, str],
    referer: str,
    proxies: Optional[Dict[str, str]],
) -> Any:
    """Create a fast Keep-Alive session (using Chrome TLS fingerprint when `curl_cffi` is installed)."""
    headers = {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
    }
    if HAS_CURL_CFFI:
        try:
            cs = cffi_requests.Session(impersonate="chrome")
            cs.headers.update(headers)
            for ck, cv in cookie_dict.items():
                cs.cookies.set(ck, cv)
            if proxies:
                cs.proxies.update(proxies)
            return cs
        except Exception:
            pass

    sess = create_turbo_session(proxies=proxies, pool_size=16)
    sess.headers.update(headers)
    for ck, cv in cookie_dict.items():
        sess.cookies.set(ck, cv)
    return sess


def _build_streaming_variant_url(
    template_url: str,
    m3u8_type: str,
    unlock_full_stream: bool = True,
) -> str:
    parsed = urlparse(template_url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["type"] = [m3u8_type]
    if unlock_full_stream:
        qs.setdefault("preview", ["0"])
        qs.setdefault("freevip", ["1"])
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def _estimate_hls_variant_size(
    height: int,
    playlist: ParsedHlsPlaylist,
    orig_size: int = 0,
    orig_height: int = 0,
) -> Tuple[int, bool]:
    """Compute instant 0ms HLS stream size without blocking on `.ts` Range requests."""
    if playlist.exact_bytes > 0:
        return playlist.exact_bytes, True

    dur = playlist.duration_sec
    if dur > 0:
        # Typical TeraBox H.264 + AAC transcode bitrates (bytes/sec)
        bps_map = {
            2160: 620_000,
            1440: 400_000,
            1080: 265_000,
            720: 155_000,
            540: 110_000,
            480: 85_000,
            360: 50_000,
            240: 32_000,
        }
        bps = bps_map.get(height, 145_000)
        est = int(dur * bps)
        if orig_size > 0 and orig_height > 0 and height == orig_height:
            # Blend duration estimate with original file size when resolutions match
            est = min(orig_size, max(est, int(orig_size * 0.72)))
        return max(0, est), False

    if orig_size > 0:
        ref_h = orig_height if orig_height >= 360 else 1080
        ratio = min(1.15, max(0.20, (height / float(ref_h)) ** 1.35))
        return max(0, int(orig_size * ratio)), False

    return 0, False


def extract_terabox_info(
    url: str,
    chrome_cookies: str = "",
    chrome_ua: str = "",
    sniffed_media: Optional[List[dict]] = None,
    active_title: str = "",
    proxies: Optional[Dict[str, str]] = None,
) -> dict:
    """Resolve a TeraBox share or `/share/streaming` URL into fast, unthrottled video formats.

    Fast-Path Architecture (<0.4s - 1.5s):
      1. Ingests any `#EXTM3U` playlists already pre-fetched inside Chrome (`rawM3u8`) in 0ms!
      2. Runs `/api/shorturlinfo` metadata lookup in parallel with any missing HLS variant checks,
         skipping slow `/main` HTML scraping whenever Chrome already captured `uk` & `shareid`.
      3. Ranks TeraBox's UNTHROTTLED `/share/streaming` HLS formats (`1080p`, `720p`, `480p`, `360p`
         muxed to `.mp4`) FIRST, completely avoiding TeraBox's 2-4 KB/sec free-tier `dlink` tarpit!
    """
    ua = chrome_ua or DEFAULT_UA
    parsed_in = urlparse(url)
    origin = (
        f"{parsed_in.scheme or 'https'}://{parsed_in.netloc}"
        if parsed_in.netloc
        else "https://www.1024terabox.com"
    )
    surl = extract_terabox_surl(url)

    # 1. Inspect Chrome-sniffed `/share/streaming` URLs + any pre-fetched `#EXTM3U` playlist text (`rawM3u8`)
    streaming_templates: List[str] = []
    prefetched_m3u8_by_url: Dict[str, str] = {}
    prefetched_m3u8_by_type: Dict[str, Tuple[str, str]] = {}

    if "/share/streaming" in parsed_in.path.lower():
        streaming_templates.append(url)
    for m in sniffed_media or []:
        if not isinstance(m, dict):
            continue
        m_url = str(m.get("url") or "").strip()
        if "/share/streaming" not in m_url.lower():
            continue
        if m_url not in streaming_templates:
            streaming_templates.append(m_url)
        raw_txt = str(m.get("rawM3u8") or m.get("raw_m3u8") or "")
        if raw_txt and raw_txt.lstrip().startswith("#EXTM3U"):
            prefetched_m3u8_by_url[m_url] = raw_txt
            mq = parse_qs(urlparse(m_url).query)
            m_t = (mq.get("type") or [""])[0]
            if m_t and m_t not in prefetched_m3u8_by_type:
                prefetched_m3u8_by_type[m_t] = (m_url, raw_txt)

    stream_params: Dict[str, str] = {}
    if streaming_templates:
        sq = parse_qs(urlparse(streaming_templates[0]).query)
        for k in ("uk", "shareid", "fid", "sign", "timestamp", "jsToken", "type"):
            if sq.get(k) and sq[k][0]:
                stream_params[k] = sq[k][0]
        st_parsed = urlparse(streaming_templates[0])
        if st_parsed.netloc:
            origin = f"{st_parsed.scheme or 'https'}://{st_parsed.netloc}"

    cookie_dict, preferred_home = _merge_terabox_cookies(chrome_cookies)
    has_ndus = len(cookie_dict.get("ndus") or "") >= 12
    merged_cookie_header = _format_cookie_header(cookie_dict)
    tokens: Dict[str, str] = dict(stream_params)
    page_referer = url

    def _fetch_share_metadata() -> Tuple[List[dict], str, str]:
        """Fast metadata lookup (`<= 3.5s` when stream_params exist, `<= 6s` cold)."""
        if not surl:
            return [], origin, page_referer
        meta_sess = _create_terabox_session(ua, cookie_dict, url, proxies)
        have_live_stream = bool(tokens.get("uk") and tokens.get("shareid") and tokens.get("fid"))
        req_timeout = (2.2, 3.2) if have_live_stream else (3.0, 5.0)
        # Try user's active host first (matches cookies), then `1024terabox.com` TLS-clean mirror
        cand_bases = [origin] + [o for o in API_FALLBACK_ORIGINS if o != origin]
        max_bases = 2 if have_live_stream else 3
        ref_out = page_referer

        try:
            for base in cand_bases[:max_bases]:
                eff_base = base
                try:
                    page_u = f"{eff_base}/sharing/link?surl={surl}"
                    # Scrape HTML / lightweight mobile `/wap/share/filelist` when `jsToken` or `uk`/`shareid` is missing
                    if not (tokens.get("uk") and tokens.get("shareid") and tokens.get("jsToken")):
                        pr = meta_sess.get(page_u, timeout=req_timeout, allow_redirects=True)
                        if pr.status_code < 400 and pr.text:
                            if pr.url:
                                ref_out = str(pr.url)
                                rp = urlparse(ref_out)
                                if rp.netloc and is_terabox_url(ref_out):
                                    eff_base = f"{rp.scheme or 'https'}://{rp.netloc}"
                            init_toks, init_files = _extract_initial_state_share_info(pr.text)
                            for tk, tv in init_toks.items():
                                tokens.setdefault(tk, tv)
                            scraped = _extract_tokens_from_html(pr.text)
                            for tk, tv in scraped.items():
                                tokens.setdefault(tk, tv)
                            # Single-file share in `window.__INITIAL_STATE__` with full signing tokens -> 0 extra calls!
                            if (
                                init_files
                                and tokens.get("uk")
                                and tokens.get("shareid")
                                and tokens.get("sign")
                                and not any(int(x.get("isdir") or 0) == 1 for x in init_files)
                            ):
                                return init_files, eff_base, ref_out

                    # Modern TeraBox desktop SPA (`dm.terabox.app`) loads `jsToken` dynamically in JS,
                    # whereas `/wap/share/filelist?surl={surl}&clearCache=1` embeds `fn%28%22...%22%29` directly!
                    if not tokens.get("jsToken"):
                        try:
                            wap_r = meta_sess.get(
                                f"{eff_base}/wap/share/filelist",
                                params={"surl": surl, "clearCache": "1"},
                                headers={"Referer": ref_out},
                                timeout=(2.2, 3.5),
                                allow_redirects=True,
                            )
                            if wap_r.status_code < 400 and wap_r.text:
                                if wap_r.url:
                                    wp = urlparse(str(wap_r.url))
                                    if wp.netloc and is_terabox_url(str(wap_r.url)):
                                        eff_base = f"{wp.scheme or 'https'}://{wp.netloc}"
                                        ref_out = f"{eff_base}/sharing/link?surl={surl}"
                                wap_toks = _extract_tokens_from_html(wap_r.text)
                                for tk, tv in wap_toks.items():
                                    tokens.setdefault(tk, tv)
                        except Exception:
                            pass

                    if tokens.get("randsk"):
                        meta_sess.cookies.set("TSID", unquote(tokens["randsk"]))

                    dp_logid = tokens.get("dp-logid") or _gen_dp_logid()
                    tokens.setdefault("dp-logid", dp_logid)

                    q_init = {
                        "app_id": APP_ID,
                        "web": "1",
                        "channel": "dubox",
                        "clienttype": "0",
                        "root": "1",
                        "shorturl": f"1{surl}",
                        "dp-logid": dp_logid,
                    }
                    if tokens.get("jsToken"):
                        q_init["jsToken"] = tokens["jsToken"]
                    r_init = meta_sess.get(
                        f"{eff_base}/api/shorturlinfo",
                        params=q_init,
                        headers={"Referer": ref_out, "X-Requested-With": "XMLHttpRequest"},
                        timeout=req_timeout,
                    )
                    data_init = r_init.json() if r_init.content else {}
                    if int(data_init.get("errno") or 0) == 0 and isinstance(data_init.get("list"), list):
                        for mk in ("shareid", "uk", "sign", "timestamp", "randsk", "title"):
                            if data_init.get(mk):
                                tokens[mk] = str(data_init[mk])
                        if data_init.get("share_id") and not tokens.get("shareid"):
                            tokens["shareid"] = str(data_init["share_id"])
                        files = _flatten_share_entries(
                            meta_sess,
                            eff_base,
                            surl,
                            data_init["list"],
                            tokens,
                            ref_out,
                            target_fid=str(tokens.get("fid") or ""),
                        )
                        if files:
                            return files, eff_base, ref_out

                    # Fast `/share/list` fallback (also harvests `share_id`/`shareid`, `uk`, `sign`, `timestamp`!)
                    q_list = {
                        "app_id": APP_ID,
                        "web": "1",
                        "channel": "dubox",
                        "clienttype": "0",
                        "page": "1",
                        "num": "100",
                        "by": "name",
                        "order": "asc",
                        "shorturl": surl,
                        "root": "1",
                        "dp-logid": dp_logid,
                    }
                    if tokens.get("jsToken"):
                        q_list["jsToken"] = tokens["jsToken"]
                    r_ls = meta_sess.get(
                        f"{eff_base}/share/list",
                        params=q_list,
                        headers={"Referer": ref_out, "X-Requested-With": "XMLHttpRequest"},
                        timeout=req_timeout,
                    )
                    data_ls = r_ls.json() if r_ls.content else {}
                    if int(data_ls.get("errno") or 0) == 0 and isinstance(data_ls.get("list"), list):
                        for mk in ("shareid", "uk", "sign", "timestamp", "randsk", "title"):
                            if data_ls.get(mk):
                                tokens.setdefault(mk, str(data_ls[mk]))
                        if data_ls.get("share_id") and not tokens.get("shareid"):
                            tokens["shareid"] = str(data_ls["share_id"])
                        files = _flatten_share_entries(
                            meta_sess,
                            eff_base,
                            surl,
                            data_ls["list"],
                            tokens,
                            ref_out,
                            target_fid=str(tokens.get("fid") or ""),
                        )
                        if files:
                            return files, eff_base, ref_out
                except Exception:
                    continue
        finally:
            try:
                meta_sess.close()
            except Exception:
                pass
        return [], origin, ref_out

    # Build base headers for HLS playlist checks
    dl_headers: Dict[str, str] = {
        "User-Agent": ua,
        "Referer": page_referer,
        "Origin": origin,
    }
    if merged_cookie_header:
        dl_headers["Cookie"] = merged_cookie_header

    base_stream_url = streaming_templates[0] if streaming_templates else ""
    share_files: List[dict] = []

    def _probe_terabox_variant(
        tmpl_url: str, m_type: str, height_hint: int, orig_type: str
    ) -> Optional[Tuple[int, str, ParsedHlsPlaylist, str]]:
        """Resolve a single TeraBox HLS resolution in 0ms (prefetched) or ~300ms (network, no `.ts` probing)."""
        # A. 0ms Chrome-prefetched `#EXTM3U` hit!
        if m_type in prefetched_m3u8_by_type:
            pf_url, pf_txt = prefetched_m3u8_by_type[m_type]
            pl = parse_hls_playlist(pf_txt, pf_url)
            if pl and pl.segments:
                cache_hls_playlist(pf_url, pl.exact_bytes, pl.exact_bytes > 0, pl, pf_url)
                return height_hint, m_type, pl, pf_url

        cand_urls: List[str] = []
        if m_type == orig_type:
            cand_urls.append(tmpl_url)
        u_vip = _build_streaming_variant_url(tmpl_url, m_type, unlock_full_stream=True)
        if u_vip not in cand_urls:
            cand_urls.append(u_vip)
        u_plain = _build_streaming_variant_url(tmpl_url, m_type, unlock_full_stream=False)
        if u_plain not in cand_urls:
            cand_urls.append(u_plain)

        for v_url in cand_urls[:2]:
            if v_url in prefetched_m3u8_by_url:
                pl = parse_hls_playlist(prefetched_m3u8_by_url[v_url], v_url)
                if pl and pl.segments:
                    cache_hls_playlist(v_url, pl.exact_bytes, pl.exact_bytes > 0, pl, v_url)
                    return height_hint, m_type, pl, v_url

            _, _, pl, res_u = probe_hls_playlist_and_size(
                v_url,
                headers=dl_headers,
                proxies=proxies,
                preferred_height=height_hint,
                timeout=4,
                sample_segments=False,
            )
            if pl and len(pl.segments) >= 2:
                return height_hint, m_type, pl, v_url
            if pl and len(pl.segments) == 1 and v_url == cand_urls[-1]:
                return height_hint, m_type, pl, v_url
        return None

    # 2. If Chrome already sniffed `/share/streaming`, run metadata + all HLS variants SIMULTANEOUSLY!
    raw_variant_hits: List[Tuple[int, str, ParsedHlsPlaylist, str]] = []
    if base_stream_url:
        candidate_types = [
            ("M3U8_AUTO_1080", 1080),
            ("M3U8_AUTO_720", 720),
            ("M3U8_AUTO_480", 480),
            ("M3U8_AUTO_360", 360),
        ]
        orig_type = stream_params.get("type", "")
        if orig_type and orig_type not in [c[0] for c in candidate_types]:
            candidate_types.insert(0, (orig_type, _guess_height_from_url_or_type(orig_type) or 480))

        with ThreadPoolExecutor(max_workers=5) as pool:
            meta_fut = pool.submit(_fetch_share_metadata)
            var_futs = [
                pool.submit(_probe_terabox_variant, base_stream_url, mt, hh, orig_type)
                for mt, hh in candidate_types
            ]
            for vf in var_futs:
                try:
                    vr = vf.result()
                    if vr:
                        raw_variant_hits.append(vr)
                except Exception:
                    pass
            try:
                share_files, origin, page_referer = meta_fut.result()
            except Exception:
                pass
    else:
        # Cold path (no sniffed stream yet, e.g. pasted URL in Add URL dialog): fetch metadata first
        share_files, origin, page_referer = _fetch_share_metadata()

    # Refresh Referer/Origin after metadata resolution
    dl_headers["Referer"] = page_referer
    dl_headers["Origin"] = origin
    if tokens.get("randsk") and "TSID=" not in dl_headers.get("Cookie", ""):
        tsid_part = f"TSID={unquote(tokens['randsk'])}"
        dl_headers["Cookie"] = (
            f"{dl_headers['Cookie']}; {tsid_part}" if dl_headers.get("Cookie") else tsid_part
        )

    # 3. Match the exact active video file in single-file or multi-episode folder shares
    chosen_file: Optional[dict] = None
    active_fid = str(tokens.get("fid") or "").strip()
    clean_hint = _strip_terabox_noise(active_title)

    if share_files:
        if active_fid:
            for f in share_files:
                if str(f.get("fs_id") or f.get("fid") or "") == active_fid:
                    chosen_file = f
                    break
        if not chosen_file and clean_hint:
            hint_low = clean_hint.lower()
            for f in share_files:
                fname = str(f.get("server_filename") or "").lower()
                stem = fname.rsplit(".", 1)[0] if "." in fname else fname
                if stem and (stem in hint_low or hint_low in stem):
                    chosen_file = f
                    break
        if not chosen_file:
            playable = [f for f in share_files if _is_playable_entry(f)]
            chosen_file = playable[0] if playable else share_files[0]

    orig_filename = str((chosen_file or {}).get("server_filename") or "").strip()
    orig_size = int((chosen_file or {}).get("size") or 0)
    orig_height = int((chosen_file or {}).get("height") or 0) or _guess_height_from_url_or_type(
        orig_filename
    )
    orig_ext = "mp4"
    if orig_filename and "." in orig_filename:
        cand_stem, cand_ext = orig_filename.rsplit(".", 1)
        if cand_ext.lower() in PLAYABLE_VIDEO_EXTS:
            orig_ext = cand_ext.lower()
            video_title = cand_stem.strip()
        else:
            video_title = orig_filename
    else:
        video_title = clean_hint or tokens.get("title") or "TeraBox_Video"
    video_title = _strip_terabox_noise(video_title) or "TeraBox_Video"

    # 4. Authenticated Cloud-Transfer + Official PCS `locatedownload` P2SP High-Speed Engine!
    # Transfers shared file to `/TurboIDM_Cache` in ~200ms and mints unthrottled native client
    # P2SP mirrors (`clienttype=17&vip=2`, `dubox;P2SP` UA) + full-length owned `/api/streaming` HLS!
    orig_duration = int((chosen_file or {}).get("duration") or 0)
    formats_out: List[dict] = []
    p2sp_added = False

    has_complete_sniffed_hls = any(
        _is_complete_hls_playlist(pl_chk, orig_size=orig_size, orig_duration=orig_duration)
        for _hh, _mt, pl_chk, _vu in raw_variant_hits
    )

    if chosen_file and has_ndus:
        fs_id_p2sp = str(chosen_file.get("fs_id") or chosen_file.get("fid") or active_fid or "0")
        pcs_urls, pcs_sz, pcs_hdrs, owned_hls_hits = _transfer_and_locate_p2sp(
            chosen_file=chosen_file,
            surl=surl or "",
            share_origin=origin,
            tokens=tokens,
            cookie_dict=cookie_dict,
            preferred_home=preferred_home,
            ua=ua,
            proxies=proxies,
            need_owned_hls=not has_complete_sniffed_hls,
        )
        if pcs_urls:
            exact_p2sp_sz = pcs_sz if pcs_sz > 0 else orig_size
            tier_p2sp = f"{orig_height}p High-Speed" if orig_height > 0 else "Original High-Speed"
            p2sp_fmt_hdrs = dict(pcs_hdrs)
            p2sp_fmt_hdrs["X-TurboIDM-Source-Page"] = url
            formats_out.append(
                {
                    "format_id": f"terabox_p2sp_{fs_id_p2sp}",
                    "ext": orig_ext,
                    "resolution": f"{orig_height}p" if orig_height > 0 else "Original",
                    "height": orig_height or 1080,
                    "fps": 0,
                    "filesize": exact_p2sp_sz,
                    "size_is_exact": exact_p2sp_sz > 0,
                    "is_audio_only": False,
                    "idm_label": f"{orig_ext.upper()} file, quality {tier_p2sp}",
                    "direct_url": pcs_urls[0],
                    "video_exact_size": exact_p2sp_sz,
                    "http_headers": p2sp_fmt_hdrs,
                    "_rank_priority": 3,
                }
            )
            p2sp_added = True
        if owned_hls_hits:
            raw_variant_hits.extend(owned_hls_hits)

    # 4B. If `base_stream_url` wasn't sniffed and P2SP didn't run, probe `/share/streaming`
    if not base_stream_url and not raw_variant_hits and not p2sp_added:
        fs_id = str((chosen_file or {}).get("fs_id") or (chosen_file or {}).get("fid") or active_fid or "")
        if fs_id and tokens.get("uk") and tokens.get("shareid"):
            q_st = {
                "app_id": APP_ID,
                "channel": "dubox",
                "clienttype": "0",
                "web": "1",
                "uk": tokens["uk"],
                "shareid": tokens["shareid"],
                "fid": fs_id,
                "esl": "1",
                "isplayer": "1",
                "ehps": "1",
                "preview": "0",
                "freevip": "1",
                "dp-logid": tokens.get("dp-logid") or _gen_dp_logid(),
                "type": "M3U8_AUTO_720",
            }
            for opt_k in ("sign", "timestamp", "jsToken"):
                if tokens.get(opt_k):
                    q_st[opt_k] = tokens[opt_k]
            base_stream_url = f"{origin}/share/streaming?{urlencode(q_st)}"
            candidate_types = [
                ("M3U8_AUTO_1080", 1080),
                ("M3U8_AUTO_720", 720),
                ("M3U8_AUTO_480", 480),
                ("M3U8_AUTO_360", 360),
            ]
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = [
                    pool.submit(_probe_terabox_variant, base_stream_url, mt, hh, "")
                    for mt, hh in candidate_types
                ]
                for vf in futs:
                    try:
                        vr = vf.result()
                        if vr:
                            raw_variant_hits.append(vr)
                    except Exception:
                        pass

    seen_heights = set()

    for height_hint, m_type, pl, v_url in raw_variant_hits:
        if height_hint in seen_heights:
            continue
        # Guard against unauthenticated 30-second previews or single-window 4-min stubs on full movies/episodes!
        if not _is_complete_hls_playlist(pl, orig_size=orig_size, orig_duration=orig_duration):
            continue
        seen_heights.add(height_hint)
        sz, is_ex = _estimate_hls_variant_size(
            height_hint, pl, orig_size=orig_size, orig_height=orig_height
        )
        tier = f"{height_hint}p HD" if height_hint >= 720 else f"{height_hint}p"
        st_hdrs = dict(dl_headers)
        if "/api/streaming" in v_url:
            st_p = urlparse(v_url)
            st_hdrs["Origin"] = f"{st_p.scheme or 'https'}://{st_p.netloc}"
            st_hdrs["Referer"] = f"{st_hdrs['Origin']}/main"
            st_path_vals = parse_qs(st_p.query).get("path") or []
            if st_path_vals and st_path_vals[0]:
                st_hdrs["X-TurboIDM-Cleanup-Path"] = st_path_vals[0]
                st_hdrs["X-TurboIDM-Home-Origin"] = st_hdrs["Origin"]
        st_hdrs["X-TurboIDM-Source-Page"] = url
        formats_out.append(
            {
                "format_id": f"terabox_hls_{m_type.lower()}",
                "ext": "mp4",
                "resolution": f"{height_hint}p",
                "height": height_hint,
                "fps": 0,
                "filesize": sz,
                "size_is_exact": is_ex,
                "is_audio_only": False,
                "idm_label": f"MP4 file, quality {tier}",
                "direct_url": v_url,
                "video_exact_size": sz if is_ex else 0,
                "http_headers": st_hdrs,
                "_is_hls": True,
                "_rank_priority": 2,
            }
        )

    # 5. Multi-Mirror Chrome-TLS Direct Fallback (`terabox_dlink_*`) when P2SP unavailable
    need_direct_dlink = (not p2sp_added) and bool(chosen_file) and (not formats_out or orig_ext != "mp4")
    if need_direct_dlink and chosen_file:
        raw_dlink = str(chosen_file.get("dlink") or "").replace("&amp;", "&").strip()
        fs_id = str(chosen_file.get("fs_id") or active_fid or "")
        if not raw_dlink and fs_id and all(tokens.get(k) for k in ("uk", "shareid", "sign", "timestamp")):
            dlink_sess = _create_terabox_session(ua, cookie_dict, page_referer, proxies)
            try:
                raw_dlink = _mint_terabox_dlink(dlink_sess, origin, fs_id, tokens, page_referer)
            finally:
                try:
                    dlink_sess.close()
                except Exception:
                    pass
        if raw_dlink:
            mirror_urls, cdn_size = _resolve_fast_terabox_mirrors(raw_dlink, dl_headers, proxies)
            if mirror_urls:
                final_cdn = mirror_urls[0]
                exact_sz = cdn_size if cdn_size > 0 else orig_size
                tier_txt = f"{orig_height}p Original" if orig_height > 0 else "Original"
                dlink_hdrs = dict(dl_headers)
                dlink_hdrs["Accept"] = "*/*"
                dlink_hdrs["Accept-Language"] = "en-US,en;q=0.9"
                dlink_hdrs["Sec-Fetch-Dest"] = "video"
                dlink_hdrs["Sec-Fetch-Mode"] = "no-cors"
                dlink_hdrs["Sec-Fetch-Site"] = "cross-site"
                dlink_hdrs["X-TurboIDM-Source-Page"] = url
                dlink_hdrs["X-TurboIDM-Mirror-Pool"] = json.dumps(mirror_urls)
                formats_out.append(
                    {
                        "format_id": f"terabox_dlink_{fs_id or '0'}",
                        "ext": orig_ext,
                        "resolution": tier_txt,
                        "height": orig_height or 480,
                        "fps": 0,
                        "filesize": exact_sz,
                        "size_is_exact": exact_sz > 0,
                        "is_audio_only": False,
                        "idm_label": f"{orig_ext.upper()} file, quality {tier_txt}",
                        "direct_url": final_cdn,
                        "video_exact_size": exact_sz,
                        "http_headers": dlink_hdrs,
                        "_rank_priority": 1,
                    }
                )

    formats_out.sort(
        key=lambda x: (int(x.get("_rank_priority") or 0), int(x.get("height") or 0)),
        reverse=True,
    )
    for fmt_item in formats_out:
        fmt_item.pop("_rank_priority", None)

    if not formats_out:
        err_msg = (
            "Please sign into TeraBox in Chrome once so TurboIDM can unlock high-speed downloads."
            if not has_ndus
            else "Play the TeraBox video for 2 seconds first so TurboIDM can capture its stream token."
        )
        return {
            "title": video_title,
            "duration": int((chosen_file or {}).get("duration") or 0),
            "thumbnail": "",
            "formats": [],
            "error": err_msg,
        }

    dur_out = int((chosen_file or {}).get("duration") or 0)
    if dur_out <= 0 and raw_variant_hits:
        dur_out = int(round(raw_variant_hits[0][2].duration_sec))

    thumbs = (chosen_file or {}).get("thumbs") or {}
    thumb_url = str(thumbs.get("url3") or thumbs.get("url2") or thumbs.get("url1") or "")
    return {
        "title": video_title,
        "duration": dur_out,
        "thumbnail": thumb_url,
        "formats": formats_out,
        "error": "",
    }


def _is_playable_entry(entry: dict) -> bool:
    if int(entry.get("isdir") or 0) == 1:
        return False
    name = str(entry.get("server_filename") or entry.get("filename") or "")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in PLAYABLE_VIDEO_EXTS or int(entry.get("category") or 0) == 1


def _flatten_share_entries(
    sess: Any,
    base: str,
    surl: str,
    entries: List[dict],
    tokens: Dict[str, str],
    referer: str,
    target_fid: str = "",
    depth: int = 0,
) -> List[dict]:
    files: List[dict] = []
    dirs: List[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if int(entry.get("isdir") or 0) == 1:
            dirs.append(entry)
        else:
            files.append(entry)
            if target_fid and str(entry.get("fs_id") or entry.get("fid") or "") == target_fid:
                return files

    if depth < 2:
        for d_entry in dirs[:6]:
            if not d_entry.get("path"):
                continue
            try:
                q_sub = {
                    "app_id": APP_ID,
                    "web": "1",
                    "channel": "dubox",
                    "clienttype": "0",
                    "page": "1",
                    "num": "100",
                    "by": "name",
                    "order": "asc",
                    "shorturl": surl,
                    "dir": str(d_entry["path"]),
                }
                for mk in ("shareid", "uk", "sign", "timestamp", "jsToken"):
                    if tokens.get(mk):
                        q_sub[mk] = tokens[mk]
                r_sub = sess.get(
                    f"{base}/share/list",
                    params=q_sub,
                    headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
                    timeout=(2.0, 3.5),
                )
                sub_json = r_sub.json() if r_sub.content else {}
                if int(sub_json.get("errno") or 0) == 0 and isinstance(sub_json.get("list"), list):
                    sub_files = _flatten_share_entries(
                        sess,
                        base,
                        surl,
                        sub_json["list"],
                        tokens,
                        referer,
                        target_fid=target_fid,
                        depth=depth + 1,
                    )
                    files.extend(sub_files)
                    if target_fid and any(
                        str(x.get("fs_id") or x.get("fid") or "") == target_fid for x in sub_files
                    ):
                        return files
            except Exception:
                pass
    return files


def _is_complete_hls_playlist(
    playlist: ParsedHlsPlaylist,
    orig_size: int = 0,
    orig_duration: int = 0,
) -> bool:
    """Return False if `/share/streaming` returned an unauthenticated 30s preview or partial 1-chunk stub."""
    if not playlist or not playlist.segments:
        return False
    dur = playlist.duration_sec
    n_segs = len(playlist.segments)
    if orig_duration > 120 and dur > 0 and dur < (orig_duration * 0.60):
        return False
    if orig_size > 30 * 1024 * 1024:
        if dur > 0 and dur < 55.0:
            return False
        if n_segs <= 3 and dur < 75.0:
            return False
    if orig_size > 120 * 1024 * 1024 and n_segs <= 2 and dur < 360.0:
        return False
    return True


def _rewrite_url_host(url: str, new_host: str) -> str:
    parsed = urlparse(url)
    return urlunparse(parsed._replace(scheme=parsed.scheme or "https", netloc=new_host))


def _probe_single_dlink_candidate(
    cand_url: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
    conn_timeout: float = 2.4,
    read_timeout: float = 4.2,
) -> Tuple[str, int, float, bool]:
    """Probe a candidate `dlink` / CDN mirror with a 32 KB Chrome-TLS Range burst.

    Returns `(final_url, total_size, speed_bps, supports_range)`.
    """
    req_h = {
        k: v
        for k, v in headers.items()
        if v and not k.lower().startswith("x-turboidm-")
    }
    cand_host = (urlparse(cand_url).hostname or "").lower()
    # Keep `ndus` Cookie on TeraBox router hosts (`d.1024tera.com`, `d.terabox.app`, etc.)
    # because stripping `ndus` triggers `403 {"error_code":31045,"error_msg":"user not exists"}`!
    if "baidupcs." in cand_host and "ndus=" not in (req_h.get("Cookie") or ""):
        req_h.pop("Cookie", None)
        req_h.pop("cookie", None)
    req_h.setdefault("User-Agent", DEFAULT_UA)
    req_h["Accept"] = "*/*"
    req_h["Accept-Language"] = "en-US,en;q=0.9"
    req_h["Accept-Encoding"] = "identity"
    req_h["Sec-Fetch-Dest"] = "video"
    req_h["Sec-Fetch-Mode"] = "no-cors"
    req_h["Sec-Fetch-Site"] = "cross-site"
    req_h["Range"] = "bytes=0-32767"

    t0 = time.monotonic()
    if HAS_CURL_CFFI and cand_host not in ("127.0.0.1", "localhost", "::1"):
        try:
            r = cffi_requests.get(
                cand_url,
                headers=req_h,
                proxies=proxies,
                timeout=(conn_timeout, read_timeout),
                allow_redirects=True,
                impersonate="chrome",
                http_version=CFFI_HTTP_V1_1,
            )
            elapsed = max(0.005, time.monotonic() - t0)
            if r.status_code in (200, 206):
                ct = (r.headers.get("Content-Type") or "").lower()
                body = r.content or b""
                if (
                    "text/html" not in ct
                    and "application/json" not in ct
                    and not body[:32].lstrip().lower().startswith((b"<!doctype", b"<html", b'{"errno"'))
                ):
                    size = 0
                    if r.status_code == 206:
                        cr = r.headers.get("Content-Range", "")
                        m = re.search(r"/(\d+)$", cr)
                        if m:
                            size = int(m.group(1))
                    if size <= 0:
                        cl = r.headers.get("Content-Length", "")
                        if cl.isdigit():
                            size = int(cl)
                    if size >= 64 * 1024:
                        bps = max(1.0, len(body) / elapsed)
                        return str(r.url or cand_url), size, bps, (r.status_code == 206)
        except Exception:
            pass

    t0 = time.monotonic()
    try:
        with requests.get(
            cand_url,
            headers=req_h,
            proxies=proxies,
            timeout=(conn_timeout, read_timeout),
            allow_redirects=True,
            stream=True,
        ) as resp:
            if resp.status_code not in (200, 206):
                return "", 0, 0.0, False
            ct = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ct or "application/json" in ct:
                return "", 0, 0.0, False
            sample = next(resp.iter_content(chunk_size=32768), b"")
            elapsed = max(0.005, time.monotonic() - t0)
            if sample[:32].lstrip().lower().startswith((b"<!doctype", b"<html", b'{"errno"')):
                return "", 0, 0.0, False
            size = 0
            if resp.status_code == 206:
                cr = resp.headers.get("Content-Range", "")
                m = re.search(r"/(\d+)$", cr)
                if m:
                    size = int(m.group(1))
            if size <= 0:
                cl = resp.headers.get("Content-Length", "")
                if cl.isdigit():
                    size = int(cl)
            if size < 64 * 1024:
                return "", 0, 0.0, False
            bps = max(1.0, len(sample) / elapsed)
            return str(resp.url or cand_url), size, bps, (resp.status_code == 206)
    except Exception:
        return "", 0, 0.0, False


def _resolve_fast_terabox_mirrors(
    dlink: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
) -> Tuple[List[str], int]:
    """Benchmark TeraBox global CDN mirrors in parallel and return `(fastest_urls, exact_size)`."""
    if not dlink:
        return [], 0

    parsed = urlparse(dlink)
    orig_host = (parsed.hostname or "").lower()

    # Local test server fast path
    if orig_host in ("127.0.0.1", "localhost", "::1"):
        u, sz, _, _ = _probe_single_dlink_candidate(dlink, headers, proxies, 1.5, 3.0)
        return ([u], sz) if u else ([], 0)

    # Phase 1: Probe router entrypoints in parallel (`d.1024tera.com`, `d8.freeterabox.com`, etc. + original)
    phase1_cands: List[str] = []
    for r_host in FAST_DLINK_ROUTER_HOSTS:
        if r_host != orig_host:
            phase1_cands.append(_rewrite_url_host(dlink, r_host))
    phase1_cands.append(dlink)

    verified: List[Tuple[str, int, float, bool]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(phase1_cands))) as pool:
        futs = [
            pool.submit(_probe_single_dlink_candidate, cu, headers, proxies, 2.3, 4.0)
            for cu in phase1_cands
        ]
        for f in as_completed(futs):
            try:
                res = f.result()
                if res[0] and res[1] > 0:
                    verified.append(res)
            except Exception:
                pass

    # Phase 2: Expand resolved `/file/<md5>?...` path across direct storage edge mirrors (`d3.1024tera.com`, `ddata.terabox.com`, etc.)
    if verified:
        verified.sort(key=lambda x: (x[3], x[2]), reverse=True)
        seed_url = verified[0][0]
        known_hosts = {(urlparse(v[0]).hostname or "").lower() for v in verified}
        phase2_cands = [
            _rewrite_url_host(seed_url, edge_h)
            for edge_h in FAST_DIRECT_CDN_HOSTS
            if edge_h not in known_hosts
        ]
        if phase2_cands:
            with ThreadPoolExecutor(max_workers=min(5, len(phase2_cands))) as pool:
                futs2 = [
                    pool.submit(_probe_single_dlink_candidate, cu, headers, proxies, 1.8, 3.2)
                    for cu in phase2_cands
                ]
                for f2 in as_completed(futs2):
                    try:
                        res2 = f2.result()
                        if res2[0] and res2[1] > 0:
                            verified.append(res2)
                    except Exception:
                        pass

    if not verified:
        return [], 0

    # Prefer HTTP 206 Range-capable mirrors first, ordered by fastest measured throughput, deduplicated by host!
    range_ok = [v for v in verified if v[3]]
    ranked = sorted(range_ok or verified, key=lambda x: x[2], reverse=True)
    exact_size = ranked[0][1]

    out_urls: List[str] = []
    seen_hosts = set()
    for u, sz, _bps, _r206 in ranked:
        if sz != exact_size and exact_size > 0:
            continue
        h = (urlparse(u).hostname or "").lower()
        if h and h not in seen_hosts:
            seen_hosts.add(h)
            out_urls.append(u)

    return out_urls or [ranked[0][0]], exact_size


def _verify_direct_dlink(
    dlink: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
) -> Tuple[str, int]:
    urls, sz = _resolve_fast_terabox_mirrors(dlink, headers, proxies)
    return (urls[0], sz) if urls else ("", 0)


def _mint_terabox_dlink(
    sess: Any,
    origin: str,
    fs_id: str,
    tokens: Dict[str, str],
    referer: str,
) -> str:
    shared = {
        "app_id": APP_ID,
        "web": "1",
        "channel": "dubox",
        "clienttype": "0",
        "dp-logid": tokens.get("dp-logid") or _gen_dp_logid(),
        "uk": tokens["uk"],
        "sign": tokens["sign"],
        "timestamp": tokens["timestamp"],
        "shareid": tokens["shareid"],
        "primaryid": tokens["shareid"],
        "product": "share",
        "nozip": "0",
        "fid_list": f"[{fs_id}]",
    }
    if tokens.get("jsToken"):
        shared["jsToken"] = tokens["jsToken"]
    sekey_val = unquote(tokens["randsk"]) if tokens.get("randsk") else ""
    if sekey_val:
        shared["sekey"] = sekey_val

    api_sharedl = dict(shared)
    api_sharedl["type"] = "download"
    if sekey_val:
        api_sharedl["extra"] = json.dumps({"sekey": sekey_val}, separators=(",", ":"))

    for ep, params in (
        (f"{origin}/api/sharedownload", api_sharedl),
        (f"{origin}/share/download", shared),
        ("https://www.1024terabox.com/api/sharedownload", api_sharedl),
        ("https://www.1024terabox.com/share/download", shared),
        ("https://data.terabox.com/rest/2.0/share/download", {**shared, "method": "locatedownload"}),
    ):
        try:
            r = sess.get(
                ep,
                params=params,
                headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
                timeout=(3.0, 5.0),
            )
            body = r.json() if r.content else {}
            if int(body.get("errno") or 0) != 0:
                continue
            if isinstance(body.get("dlink"), str) and body["dlink"]:
                return body["dlink"].replace("&amp;", "&")
            if isinstance(body.get("list"), list):
                for item in body["list"]:
                    if isinstance(item, dict) and item.get("dlink"):
                        return str(item["dlink"]).replace("&amp;", "&")
        except Exception:
            continue
    return ""


def _strip_terabox_noise(title: str) -> str:
    t = (title or "").strip()
    t = re.sub(r"\s*[-|–—]\s*(?:Share Files Online.*|TeraBox.*|1024GB.*)$", "", t, flags=re.I)
    if re.fullmatch(r"1024GB\s+Cloud\s+Storage|TeraBox", t, flags=re.I):
        return ""
    return t.strip()
