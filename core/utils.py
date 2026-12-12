"""Utility functions: formatting, URL probing, filename sanitization, OS helpers."""

from __future__ import annotations

import hashlib
import mimetypes
import os
import platform
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import unquote, urlparse

import requests


def format_bytes(num_bytes: float | int) -> str:
    """Format byte counts in classic IDM style (e.g. '142.56 MB')."""
    if num_bytes is None or num_bytes < 0:
        return "Unknown"
    val = float(num_bytes)
    for unit in ("Bytes", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            if unit == "Bytes":
                return f"{int(val)} {unit}"
            return f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} TB"


def format_speed(bytes_per_sec: float) -> str:
    """Format transfer rate in classic IDM style (e.g. '4.82 MB/sec')."""
    if bytes_per_sec <= 0:
        return "0 B/sec"
    val = float(bytes_per_sec)
    for unit in ("B/sec", "KB/sec", "MB/sec", "GB/sec"):
        if val < 1024.0 or unit == "GB/sec":
            if unit == "B/sec":
                return f"{int(val)} {unit}"
            return f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} GB/sec"


def format_eta(seconds: float) -> str:
    """Format estimated time left in classic IDM style (e.g. '1 min 14 sec')."""
    if seconds is None or seconds < 0 or seconds > 86400 * 30:
        return ""
    total = int(round(seconds))
    if total == 0:
        return "< 1 sec"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} d")
    if hours:
        parts.append(f"{hours} hr")
    if minutes:
        parts.append(f"{minutes} min")
    if secs or not parts:
        parts.append(f"{secs} sec")
    return " ".join(parts[:2])


def format_timestamp(ts: float) -> str:
    if not ts or ts <= 0:
        return ""
    return datetime.fromtimestamp(ts).strftime("%b %d %Y %H:%M")


_WIN_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def split_filename_ext(filename: str) -> Tuple[str, str]:
    """Safely split (stem, .ext) only when suffix is a genuine alphanumeric file extension.

    Prevents titles like '4.5K shares _ video' from misinterpreting '.5K shares _ video'
    as a file extension (which breaks FFmpeg output container detection!).
    """
    m = re.search(r"(\.[A-Za-z0-9]{1,8})$", filename or "")
    if m:
        ext = m.group(1)
        stem = filename[: -len(ext)]
        return stem, ext
    return filename, ""


def sanitize_filename(name: str) -> str:
    """Clean unsafe filesystem characters while preserving hashtags, Unicode titles & file extensions.

    IMPORTANT: Never `.split('#')[0]` or `.split('?')[0]` blindly — Facebook Reels, YouTube Shorts,
    TikTok & Instagram captions routinely contain `#viral #fbreels` or `?`, which previously
    chopped off `.mp4` and caused FFmpeg `[AVFormatContext] Unable to choose an output format`!
    """
    name = unquote(name or "").strip()
    # Only strip URL query/fragment when attached directly to an extension with URL-like params
    # (e.g. "archive.zip?token=abc&dl=1" -> "archive.zip"), NEVER on human titles with #hashtags!
    url_tail = re.match(r"^(.+\.[A-Za-z0-9]{1,7})[?#][A-Za-z0-9=&_%+.~/-]*$", name)
    if url_tail and " " not in name[len(url_tail.group(1)) :]:
        name = url_tail.group(1)

    # Normalize newlines/tabs/control chars to spaces, then replace Windows-illegal chars
    name = re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", name)
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" ").rstrip(".")
    if not name:
        return "download.bin"

    stem, ext = split_filename_ext(name)
    stem = stem.strip(". ")
    if not stem:
        stem = "video" if ext.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3") else "download"
    if stem.upper() in _WIN_RESERVED_NAMES:
        stem = f"_{stem}"

    # Keep stem <= 120 chars so full Windows path never exceeds MAX_PATH (260), ALWAYS keeping ext!
    if len(stem) > 120:
        stem = stem[:120].rstrip(". ")
    return f"{stem}{ext}"


def unique_filepath(directory: str, filename: str) -> str:
    """Return a non-colliding filename inside directory (file (1).ext, file (2).ext)."""
    base_dir = Path(directory)
    base_dir.mkdir(parents=True, exist_ok=True)
    candidate = base_dir / filename
    if not candidate.exists():
        return filename
    stem, suffix = split_filename_ext(filename)
    counter = 1
    while (base_dir / f"{stem} ({counter}){suffix}").exists():
        counter += 1
    return f"{stem} ({counter}){suffix}"


def extract_filename_from_headers(headers: Dict[str, str], url: str, content_type: str = "") -> str:
    """Extract filename from Content-Disposition or fallback to URL path + MIME type."""
    cd = ""
    for k, v in headers.items():
        if k.lower() == "content-disposition":
            cd = v
            break

    if cd:
        # RFC 5987 filename*=UTF-8''...
        match_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8''|[^']*')([^;\r\n]+)", cd)
        if match_ext:
            return sanitize_filename(match_ext.group(1).strip(' "\''))
        match_std = re.search(r'filename\s*=\s*"([^"]+)"', cd)
        if match_std:
            return sanitize_filename(match_std.group(1))
        match_unquoted = re.search(r"filename\s*=\s*([^;\r\n]+)", cd)
        if match_unquoted:
            return sanitize_filename(match_unquoted.group(1).strip(' "\''))

    parsed = urlparse(url)
    path_name = os.path.basename(unquote(parsed.path))
    if path_name and "." in path_name:
        return sanitize_filename(path_name)

    ext = ""
    if content_type:
        mime = content_type.split(";")[0].strip().lower()
        guessed = mimetypes.guess_extension(mime) or ""
        if guessed == ".jpe":
            guessed = ".jpg"
        ext = guessed

    if path_name:
        return sanitize_filename(path_name + ext)
    host = (parsed.hostname or "download").replace(".", "_")
    return sanitize_filename(f"{host}_file{ext or '.bin'}")


def is_valid_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


@dataclass
class ProbeResult:
    url: str
    final_url: str
    filename: str
    total_size: int
    resume_capable: bool
    content_type: str
    status_code: int
    error: str = ""


def probe_url(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    auth: Optional[Tuple[str, str]] = None,
    proxies: Optional[Dict[str, str]] = None,
    timeout: int = 15,
    verify_ssl: bool = True,
    user_agent: str = "",
) -> ProbeResult:
    """Inspect remote URL metadata using HEAD with GET Range=0-0 fallback."""
    req_headers = {
        k: v
        for k, v in (headers or {}).items()
        if v and not k.lower().startswith("x-turboidm-")
    }
    if user_agent and not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = user_agent

    final_url = url
    total_size = 0
    resume_capable = False
    content_type = ""
    resp_headers: Dict[str, str] = {}
    status_code = 0

    try:
        # Step 1: Try HEAD
        r = requests.head(
            url,
            headers=req_headers,
            auth=auth,
            proxies=proxies,
            timeout=timeout,
            allow_redirects=True,
            verify=verify_ssl,
        )
        status_code = r.status_code
        final_url = r.url
        resp_headers = dict(r.headers)
        content_type = r.headers.get("Content-Type", "")
        cl = r.headers.get("Content-Length")
        if cl and cl.isdigit():
            total_size = int(cl)
        accept_ranges = r.headers.get("Accept-Ranges", "").lower()
        resume_capable = "bytes" in accept_ranges

        # Step 2: If HEAD failed (405/403/501) or size/ranges uncertain, probe with Range GET
        if status_code >= 400 or total_size <= 0 or not resume_capable:
            range_headers = dict(req_headers)
            range_headers["Range"] = "bytes=0-0"
            with requests.get(
                final_url,
                headers=range_headers,
                auth=auth,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=True,
                stream=True,
                verify=verify_ssl,
            ) as rg:
                status_code = rg.status_code
                final_url = rg.url
                resp_headers = dict(rg.headers)
                content_type = rg.headers.get("Content-Type", content_type)
                if rg.status_code == 206:
                    resume_capable = True
                    cr = rg.headers.get("Content-Range", "")
                    # Format: bytes 0-0/123456
                    m = re.search(r"/(\d+)$", cr)
                    if m:
                        total_size = int(m.group(1))
                elif rg.status_code == 200:
                    cl2 = rg.headers.get("Content-Length")
                    if cl2 and cl2.isdigit():
                        total_size = int(cl2)
                    if "bytes" in rg.headers.get("Accept-Ranges", "").lower():
                        resume_capable = True
                if status_code >= 400:
                    return ProbeResult(
                        url=url,
                        final_url=final_url,
                        filename=extract_filename_from_headers(resp_headers, final_url, content_type),
                        total_size=0,
                        resume_capable=False,
                        content_type=content_type,
                        status_code=status_code,
                        error=f"Server returned HTTP {status_code}",
                    )

        filename = extract_filename_from_headers(resp_headers, final_url, content_type)
        return ProbeResult(
            url=url,
            final_url=final_url,
            filename=filename,
            total_size=total_size,
            resume_capable=resume_capable and total_size > 0,
            content_type=content_type,
            status_code=status_code,
        )
    except Exception as exc:
        return ProbeResult(
            url=url,
            final_url=url,
            filename=extract_filename_from_headers({}, url),
            total_size=0,
            resume_capable=False,
            content_type="",
            status_code=0,
            error=str(exc),
        )


def compute_sha256(filepath: str) -> str:
    """Compute hex SHA-256 hash of a file in chunks."""
    h = hashlib.sha256()
    with open(filepath, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def open_file_os(filepath: str) -> bool:
    """Open file with the OS default application."""
    if not os.path.exists(filepath):
        return False
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(filepath)  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", filepath])
        else:
            subprocess.Popen(["xdg-open", filepath])
        return True
    except Exception:
        return False


def open_folder_os(filepath: str) -> bool:
    """Open the containing folder and highlight the file if supported."""
    system = platform.system()
    folder = filepath if os.path.isdir(filepath) else os.path.dirname(filepath)
    if not os.path.exists(folder):
        return False
    try:
        if system == "Windows":
            if os.path.isfile(filepath):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(filepath)])
            else:
                os.startfile(folder)  # type: ignore[attr-defined]
        elif system == "Darwin":
            if os.path.isfile(filepath):
                subprocess.Popen(["open", "-R", filepath])
            else:
                subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
        return True
    except Exception:
        return False
