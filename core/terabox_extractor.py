"""Native TeraBox Share & HLS Stream Extractor for TurboIDM.

yt-dlp has no built-in TeraBox extractor, and TeraBox's web player streams video via
`/share/streaming?uk=...&shareid=...&type=M3U8_AUTO_...` (which lacks a `.m3u8` file
extension in its URL path).

This module provides:
1. Full TeraBox share & mirror detection (~25 TeraBox / Dubox / 1024terabox domains).
2. Direct full-size file resolution (`shorturlinfo` -> `share/list` -> `share/download` `dlink`)
   authenticated seamlessly with the user's live Chrome cookies when available.
3. Multi-resolution HLS stream discovery (`M3U8_AUTO_1080`, `720`, `480`, `360`) from
   Chrome-sniffed `/share/streaming` URLs or share tokens, with accurate segment byte-size
   calculation so TurboIDM downloads full-length, full-size `.mp4` / `.mkv` files just like IDM!
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse, urlunparse

import requests

APP_ID = "250528"

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

TERABOX_DOMAIN_MARKERS = (
    "terabox.",
    "teraboxapp.",
    "1024terabox.",
    "1024tera.",
    "freeterabox.",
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

API_FALLBACK_ORIGINS = (
    "https://www.terabox.app",
    "https://www.terabox.com",
    "https://www.1024terabox.com",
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


def is_hls_like_url(url: str) -> bool:
    """Return True for `.m3u8` URLs AND extensionless HLS endpoints like TeraBox `/share/streaming`."""
    if not url:
        return False
    low = url.lower()
    if ".m3u8" in low or "/manifest/hls" in low:
        return True
    try:
        parsed = urlparse(url)
        path_low = parsed.path.lower()
        qs_low = parsed.query.lower()
        if "/share/streaming" in path_low:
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
    """Extract exact byte size when CDN segment URLs carry `len=`, `clen=`, or `size=` query params."""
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


def probe_hls_playlist_and_size(
    m3u8_url: str,
    headers: Optional[Dict[str, str]] = None,
    proxies: Optional[Dict[str, str]] = None,
    preferred_height: int = 0,
    timeout: int = 8,
    sample_segments: bool = True,
) -> Tuple[int, bool, Optional[ParsedHlsPlaylist], str]:
    """Fetch an HLS URL, resolve master->media if needed, and compute exact or sampled byte size.

    Returns `(size_bytes, is_exact, media_playlist, resolved_media_url)`.
    """
    hdrs = dict(headers or {})
    hdrs.setdefault("User-Agent", DEFAULT_UA)
    hdrs.setdefault("Accept", "*/*")

    try:
        r = requests.get(
            m3u8_url,
            headers=hdrs,
            proxies=proxies,
            timeout=timeout,
            allow_redirects=True,
        )
        if r.status_code >= 400:
            return 0, False, None, m3u8_url
        text = r.text or ""
        parsed = parse_hls_playlist(text, r.url or m3u8_url)
        if not parsed:
            return 0, False, None, r.url or m3u8_url

        media_url = r.url or m3u8_url
        if parsed.is_master and parsed.variants:
            chosen = parsed.variants[0]
            if preferred_height > 0:
                for v in parsed.variants:
                    if v.height == preferred_height:
                        chosen = v
                        break
            r2 = requests.get(
                chosen.url,
                headers=hdrs,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=True,
            )
            if r2.status_code < 400:
                sub = parse_hls_playlist(r2.text or "", r2.url or chosen.url)
                if sub and sub.segments:
                    parsed = sub
                    media_url = r2.url or chosen.url

        if not parsed.segments:
            return 0, False, parsed, media_url

        if parsed.exact_bytes > 0:
            return parsed.exact_bytes, True, parsed, media_url

        if not sample_segments:
            return 0, False, parsed, media_url

        # Sample up to 2 representative segments (index 0 and middle) to estimate full stream size!
        n_segs = len(parsed.segments)
        sample_idxs = [0] if n_segs == 1 else [0, n_segs // 2]
        seg_hdrs = {k: v for k, v in hdrs.items() if k.lower() != "host"}
        sampled: List[Tuple[int, float]] = []

        for idx in sample_idxs:
            seg = parsed.segments[idx]
            sz = _probe_single_segment_size(seg.url, seg_hdrs, proxies, timeout=5)
            if sz > 0:
                sampled.append((sz, seg.duration))

        if sampled:
            total_sample_bytes = sum(s[0] for s in sampled)
            total_sample_dur = sum(s[1] for s in sampled if s[1] > 0)
            if total_sample_dur > 0 and parsed.duration_sec > 0:
                est = int((total_sample_bytes / total_sample_dur) * parsed.duration_sec)
            else:
                avg_bytes = total_sample_bytes / len(sampled)
                est = int(avg_bytes * n_segs)
            return max(0, est), False, parsed, media_url

        return 0, False, parsed, media_url
    except Exception:
        return 0, False, None, m3u8_url


def _probe_single_segment_size(
    seg_url: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
    timeout: int = 5,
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
                timeout=timeout,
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
# TeraBox Share Metadata, Direct `dlink` & Multi-Resolution `/share/streaming`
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
        m = re.search(rf'["\']?{re.escape(key)}["\']?\s*[:=]\s*["\']?([{char_cls}]{{4,}})["\']?', html, re.I)
        if m:
            out[key] = m.group(1)

    og = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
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


def _verify_direct_dlink(
    dlink: str,
    headers: Dict[str, str],
    proxies: Optional[Dict[str, str]],
) -> Tuple[str, int]:
    """Follow TeraBox `dlink` redirect and confirm it yields binary media (not an HTML/JSON wall)."""
    req_h = dict(headers)
    req_h["Range"] = "bytes=0-0"
    try:
        with requests.get(
            dlink,
            headers=req_h,
            proxies=proxies,
            timeout=9,
            allow_redirects=True,
            stream=True,
        ) as resp:
            if resp.status_code not in (200, 206):
                return "", 0
            ct = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ct or "application/json" in ct:
                return "", 0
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
                return "", 0
            return resp.url or dlink, size
    except Exception:
        return "", 0


def _build_streaming_variant_url(template_url: str, m3u8_type: str) -> str:
    parsed = urlparse(template_url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["type"] = [m3u8_type]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def extract_terabox_info(
    url: str,
    chrome_cookies: str = "",
    chrome_ua: str = "",
    sniffed_media: Optional[List[dict]] = None,
    active_title: str = "",
    proxies: Optional[Dict[str, str]] = None,
) -> dict:
    """Resolve a TeraBox share or `/share/streaming` URL into rich formats + exact/sampled sizes.

    Returns a dict with keys:
      `title`, `duration`, `thumbnail`, `formats` (list of dicts matching `VideoFormatOption`), `error`.
    """
    ua = chrome_ua or DEFAULT_UA
    parsed_in = urlparse(url)
    origin = f"{parsed_in.scheme or 'https'}://{parsed_in.netloc}" if parsed_in.netloc else "https://www.terabox.app"
    surl = extract_terabox_surl(url)

    # 1. Inspect Chrome-sniffed `/share/streaming` URLs (contains active episode `fid`, `uk`, `shareid`, `sign`, `timestamp`, `jsToken`!)
    streaming_templates: List[str] = []
    if "/share/streaming" in parsed_in.path.lower():
        streaming_templates.append(url)
    for m in sniffed_media or []:
        m_url = str((m or {}).get("url") or "")
        if "/share/streaming" in m_url.lower() and m_url not in streaming_templates:
            streaming_templates.append(m_url)

    stream_params: Dict[str, str] = {}
    if streaming_templates:
        # Newest streaming request corresponds to the currently playing file in multi-file folders!
        sq = parse_qs(urlparse(streaming_templates[0]).query)
        for k in ("uk", "shareid", "fid", "sign", "timestamp", "jsToken", "type"):
            if sq.get(k) and sq[k][0]:
                stream_params[k] = sq[k][0]
        st_parsed = urlparse(streaming_templates[0])
        if st_parsed.netloc:
            origin = f"{st_parsed.scheme or 'https'}://{st_parsed.netloc}"

    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": ua,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": url,
        }
    )
    cookie_dict = _cookie_str_to_dict(chrome_cookies)
    for ck, cv in cookie_dict.items():
        sess.cookies.set(ck, cv)

    tokens: Dict[str, str] = dict(stream_params)
    share_files: List[dict] = []
    page_referer = url

    # 2. Query TeraBox share API (`/main` + share HTML -> `/api/shorturlinfo` / `/share/list`) if we have `surl`
    if surl:
        candidate_origins = [origin] + [o for o in API_FALLBACK_ORIGINS if o != origin]
        for base in candidate_origins[:3]:
            try:
                page_u = f"{base}/sharing/link?surl={surl}"
                if not tokens.get("jsToken"):
                    for probe_u in (f"{base}/main", page_u):
                        try:
                            pr = sess.get(probe_u, proxies=proxies, timeout=7, allow_redirects=True)
                            if pr.status_code < 400 and pr.text:
                                scraped = _extract_tokens_from_html(pr.text)
                                for tk, tv in scraped.items():
                                    tokens.setdefault(tk, tv)
                                if pr.url and probe_u == page_u:
                                    page_referer = pr.url
                        except Exception:
                            pass

                if tokens.get("randsk"):
                    sess.cookies.set("TSID", unquote(tokens["randsk"]))

                # Try `/api/shorturlinfo` (gives file list + sign/timestamp/shareid/uk)
                for short_arg in (f"1{surl}", surl):
                    q_init = {
                        "app_id": APP_ID,
                        "web": "1",
                        "channel": "dubox",
                        "clienttype": "0",
                        "root": "1",
                        "shorturl": short_arg,
                    }
                    if tokens.get("jsToken"):
                        q_init["jsToken"] = tokens["jsToken"]
                    r_init = sess.get(
                        f"{base}/api/shorturlinfo",
                        params=q_init,
                        headers={"Referer": page_referer, "X-Requested-With": "XMLHttpRequest"},
                        proxies=proxies,
                        timeout=8,
                    )
                    data_init = r_init.json() if r_init.content else {}
                    if int(data_init.get("errno") or 0) == 0 and isinstance(data_init.get("list"), list):
                        for mk in ("shareid", "uk", "sign", "timestamp", "randsk"):
                            if data_init.get(mk):
                                tokens[mk] = str(data_init[mk])
                        share_files = _flatten_share_entries(
                            sess, base, surl, data_init["list"], tokens, page_referer, proxies
                        )
                        origin = base
                        break

                # Fallback: `/share/list` (works even anonymously for file names + exact sizes!)
                if not share_files:
                    for anon in (False, True):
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
                        }
                        if not anon:
                            for mk in ("shareid", "uk", "sign", "timestamp", "jsToken"):
                                if tokens.get(mk):
                                    q_list[mk] = tokens[mk]
                            if tokens.get("randsk"):
                                q_list["sekey"] = unquote(tokens["randsk"])
                        r_ls = sess.get(
                            f"{base}/share/list",
                            params=q_list,
                            headers={"Referer": page_referer, "X-Requested-With": "XMLHttpRequest"},
                            proxies=proxies,
                            timeout=8,
                        )
                        data_ls = r_ls.json() if r_ls.content else {}
                        if int(data_ls.get("errno") or 0) == 0 and isinstance(data_ls.get("list"), list):
                            share_files = _flatten_share_entries(
                                sess, base, surl, data_ls["list"], tokens, page_referer, proxies
                            )
                            origin = base
                            if share_files:
                                break

                if share_files:
                    break
            except Exception:
                continue

    # 3. Match the exact active video file in single-file or multi-episode folder shares!
    chosen_file: Optional[dict] = None
    active_fid = str(tokens.get("fid") or "").strip()
    clean_hint = _strip_terabox_noise(active_title)

    if share_files:
        if active_fid:
            for f in share_files:
                if str(f.get("fs_id") or "") == active_fid:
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

    # Determine clean video title & original extension
    orig_filename = str((chosen_file or {}).get("server_filename") or "").strip()
    orig_size = int((chosen_file or {}).get("size") or 0)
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

    merged_cookie_header = "; ".join(f"{k}={v}" for k, v in sess.cookies.get_dict().items())
    dl_headers: Dict[str, str] = {
        "User-Agent": ua,
        "Referer": page_referer,
        "Origin": origin,
    }
    if merged_cookie_header:
        dl_headers["Cookie"] = merged_cookie_header

    formats_out: List[dict] = []

    # 4. Path A: Try minting & verifying direct Original Full-Size `dlink` (8-32 connection download!)
    if chosen_file:
        raw_dlink = str(chosen_file.get("dlink") or "").replace("&amp;", "&").strip()
        fs_id = str(chosen_file.get("fs_id") or active_fid or "")
        if not raw_dlink and fs_id and all(tokens.get(k) for k in ("uk", "shareid", "sign", "timestamp")):
            raw_dlink = _mint_terabox_dlink(sess, origin, fs_id, tokens, page_referer, proxies)
        if raw_dlink:
            final_cdn, cdn_size = _verify_direct_dlink(raw_dlink, dl_headers, proxies)
            if final_cdn:
                exact_sz = cdn_size if cdn_size > 0 else orig_size
                h_guess = int(chosen_file.get("height") or 0) or _guess_height_from_url_or_type(orig_filename)
                tier_txt = f"{h_guess}p Original" if h_guess > 0 else "Original Full Size"
                formats_out.append(
                    {
                        "format_id": f"terabox_dlink_{fs_id or '0'}",
                        "ext": orig_ext,
                        "resolution": tier_txt,
                        "height": max(h_guess, 1081),  # Keep verified Original Full-Size option at #1!
                        "fps": 0,
                        "filesize": exact_sz,
                        "size_is_exact": exact_sz > 0,
                        "is_audio_only": False,
                        "idm_label": f"{orig_ext.upper()} file, quality {tier_txt}",
                        "direct_url": final_cdn,
                        "video_exact_size": exact_sz,
                        "http_headers": dict(dl_headers),
                    }
                )

    # 5. Path B: Discover & size-probe `/share/streaming` M3U8 resolutions (1080p, 720p, 480p, 360p)
    # Works even WITHOUT TeraBox VIP or when `dlink` is withheld — exact same HLS stream IDM captures!
    base_stream_url = streaming_templates[0] if streaming_templates else ""
    if not base_stream_url:
        fs_id = str((chosen_file or {}).get("fs_id") or active_fid or "")
        if fs_id and tokens.get("uk") and tokens.get("shareid"):
            q_st = {
                "uk": tokens["uk"],
                "shareid": tokens["shareid"],
                "type": "M3U8_AUTO_720",
                "fid": fs_id,
                "esl": "1",
                "isplayer": "1",
                "ehps": "1",
                "clienttype": "0",
                "app_id": APP_ID,
                "web": "1",
                "channel": "dubox",
            }
            for opt_k in ("sign", "timestamp", "jsToken"):
                if tokens.get(opt_k):
                    q_st[opt_k] = tokens[opt_k]
            base_stream_url = f"{origin}/share/streaming?{urlencode(q_st)}"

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

        def _check_variant(m_type: str, height_hint: int) -> Optional[dict]:
            v_url = (
                base_stream_url
                if m_type == orig_type
                else _build_streaming_variant_url(base_stream_url, m_type)
            )
            sz, is_ex, pl, _ = probe_hls_playlist_and_size(
                v_url,
                headers=dl_headers,
                proxies=proxies,
                preferred_height=height_hint,
                timeout=7,
                sample_segments=True,
            )
            if not pl or not pl.segments:
                return None
            # Fallback size estimate from original file size if segment CDN blocked HEAD/Range sampling
            if sz <= 0 and orig_size > 0:
                scale = {1080: 0.95, 720: 0.62, 480: 0.38, 360: 0.25}.get(height_hint, 0.75)
                sz = int(orig_size * scale)
                is_ex = False
            tier = f"{height_hint}p HD" if height_hint >= 720 else f"{height_hint}p"
            st_hdrs = dict(dl_headers)
            st_hdrs["X-TurboIDM-Source-Page"] = url
            return {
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
            }

        seen_heights = set()
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_check_variant, mt, hh) for mt, hh in candidate_types]
            results = [f.result() for f in futs]

        for item in results:
            if not item:
                continue
            if item["height"] in seen_heights:
                continue
            seen_heights.add(item["height"])
            formats_out.append(item)

    formats_out.sort(key=lambda x: int(x.get("height") or 0), reverse=True)

    if not formats_out:
        return {
            "title": video_title,
            "duration": int((chosen_file or {}).get("duration") or 0),
            "thumbnail": "",
            "formats": [],
            "error": "Play the TeraBox video for 2 seconds first so TurboIDM can capture its stream token.",
        }

    thumbs = (chosen_file or {}).get("thumbs") or {}
    thumb_url = str(thumbs.get("url3") or thumbs.get("url2") or thumbs.get("url1") or "")
    return {
        "title": video_title,
        "duration": int((chosen_file or {}).get("duration") or 0),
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
    sess: requests.Session,
    base: str,
    surl: str,
    entries: List[dict],
    tokens: Dict[str, str],
    referer: str,
    proxies: Optional[Dict[str, str]],
    depth: int = 0,
) -> List[dict]:
    files: List[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if int(entry.get("isdir") or 0) == 1:
            if depth < 2 and entry.get("path"):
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
                        "dir": str(entry["path"]),
                    }
                    for mk in ("shareid", "uk", "sign", "timestamp", "jsToken"):
                        if tokens.get(mk):
                            q_sub[mk] = tokens[mk]
                    r_sub = sess.get(
                        f"{base}/share/list",
                        params=q_sub,
                        headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
                        proxies=proxies,
                        timeout=6,
                    )
                    sub_json = r_sub.json() if r_sub.content else {}
                    if int(sub_json.get("errno") or 0) == 0 and isinstance(sub_json.get("list"), list):
                        files.extend(
                            _flatten_share_entries(
                                sess, base, surl, sub_json["list"], tokens, referer, proxies, depth + 1
                            )
                        )
                except Exception:
                    pass
        else:
            files.append(entry)
    return files


def _mint_terabox_dlink(
    sess: requests.Session,
    origin: str,
    fs_id: str,
    tokens: Dict[str, str],
    referer: str,
    proxies: Optional[Dict[str, str]],
) -> str:
    shared = {
        "app_id": APP_ID,
        "web": "1",
        "channel": "dubox",
        "clienttype": "0",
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
    if tokens.get("randsk"):
        shared["sekey"] = unquote(tokens["randsk"])

    endpoints = [
        (f"{origin}/share/download", shared),
        ("https://data.terabox.com/rest/2.0/share/download", {**shared, "method": "locatedownload"}),
    ]
    for ep, params in endpoints:
        try:
            r = sess.get(
                ep,
                params=params,
                headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
                proxies=proxies,
                timeout=7,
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
