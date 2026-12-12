"""High-Performance Turbo HTTP/HTTPS Transport Layer for TurboIDM.

Optimizations that match native IDM throughput on high-bandwidth & high-latency links:
- TCP_NODELAY=1 (eliminates Nagle latency on Range bursts & ACKs)
- SO_RCVBUF=2MB (unlocks high Bandwidth-Delay Product on international CDN links)
- Large persistent urllib3 Keep-Alive connection pool (pool_maxsize=32)
- Accept-Encoding: identity (prevents server-side gzip CPU bottleneck on media/binaries)
- Direct raw socket reading (256 KB chunks) + 1 MB buffered file I/O (eliminates GIL & IOPS thrash)
"""

from __future__ import annotations

import socket
from typing import Dict, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection


DISK_WRITE_BUFFER = 1024 * 1024  # 1 MB OS file write buffer per segment
STREAM_READ_CHUNK = 256 * 1024  # 256 KB network socket read chunk
REBUILD_COPY_CHUNK = 4 * 1024 * 1024  # 4 MB sequential merge buffer


def _build_turbo_socket_options() -> list:
    """Build low-latency, high-BDP TCP socket options safely across Windows/Linux/macOS."""
    opts = list(HTTPConnection.default_socket_options)
    # Disable Nagle algorithm for instant Range pipelining
    if hasattr(socket, "TCP_NODELAY"):
        opts.append((socket.IPPROTO_TCP, socket.TCP_NODELAY, 1))
    # Enable TCP keepalive to catch half-open CDN stalls early
    if hasattr(socket, "SO_KEEPALIVE"):
        opts.append((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1))
    # Large 2 MB TCP receive window (critical for 50–1000 Mbps international links!)
    if hasattr(socket, "SO_RCVBUF"):
        opts.append((socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * 1024 * 1024))
    return opts


class _TurboHTTPAdapter(HTTPAdapter):
    """HTTPAdapter with tuned TCP socket options and large persistent connection pool."""

    def __init__(self, pool_connections: int = 32, pool_maxsize: int = 32, **kwargs) -> None:
        self._socket_options = _build_turbo_socket_options()
        super().__init__(
            pool_connections=pool_connections,
            pool_maxsize=pool_maxsize,
            **kwargs,
        )

    def init_poolmanager(self, *args, **kwargs):
        kwargs["socket_options"] = self._socket_options
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["socket_options"] = self._socket_options
        return super().proxy_manager_for(*args, **kwargs)


def create_turbo_session(
    proxies: Optional[Dict[str, str]] = None,
    pool_size: int = 32,
) -> requests.Session:
    """Create a tuned requests.Session optimized for multi-gigabit streaming downloads."""
    session = requests.Session()
    adapter = _TurboHTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "Accept-Encoding": "identity",
            "Connection": "keep-alive",
        }
    )
    if proxies:
        session.proxies.update(proxies)
    return session


def iter_raw_chunks(resp, chunk_size: int = STREAM_READ_CHUNK):
    """Yield raw bytes chunks immediately on arrival without 256 KB blocking stalls.

    Works seamlessly with both `requests.Response` (`raw.read1(chunk_size)`) and
    `curl_cffi.requests.Response` (`resp.iter_content()` libcurl callback queue).
    """
    raw = getattr(resp, "raw", None)
    if raw is None:
        # `curl_cffi` streaming response (`stream=True` / `session.stream(...)`)
        for chunk in resp.iter_content():
            if chunk:
                yield chunk
        return

    content_enc = (resp.headers.get("Content-Encoding") or "").strip().lower()
    is_identity = content_enc in ("", "identity")

    if is_identity:
        if hasattr(raw, "read1"):
            while True:
                data = raw.read1(chunk_size)
                if not data:
                    break
                yield data
            return
        if hasattr(raw, "read"):
            step = min(chunk_size, 65536)
            while True:
                data = raw.read(step)
                if not data:
                    break
                yield data
            return

    if hasattr(raw, "stream"):
        for chunk in raw.stream(min(chunk_size, 65536), decode_content=True):
            if chunk:
                yield chunk
    else:
        for chunk in resp.iter_content(chunk_size=min(chunk_size, 65536)):
            if chunk:
                yield chunk
