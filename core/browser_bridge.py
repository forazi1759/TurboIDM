"""Local HTTP Bridge Server for Chrome / Edge / Brave Browser Extension."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from core import APP_NAME, APP_VERSION


class BrowserBridgeServer:
    """Listens on 127.0.0.1:<port> so the browser extension can query video formats & hand off downloads."""

    def __init__(
        self,
        port: int,
        on_download_request: Callable[[dict], None],
        on_video_request: Callable[[dict], None],
        get_status: Callable[[], dict],
        on_video_formats_query: Optional[Callable[[str, bool], dict]] = None,
        on_video_format_download: Optional[Callable[[dict], None]] = None,
    ) -> None:
        self.port = int(port)
        self.on_download_request = on_download_request
        self.on_video_request = on_video_request
        self.get_status = get_status
        self.on_video_formats_query = on_video_formats_query
        self.on_video_format_download = on_video_format_download

        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.running: bool = False
        self.error: str = ""

    def start(self) -> bool:
        if self.running:
            return True

        bridge = self

        class BridgeHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def _send_json(self, code: int, payload: dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_OPTIONS(self) -> None:
                self._send_json(200, {"ok": True})

            def do_GET(self) -> None:
                if self.path == "/api/ping":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "app": APP_NAME,
                            "version": APP_VERSION,
                            "port": bridge.port,
                        },
                    )
                elif self.path == "/api/status":
                    try:
                        info = bridge.get_status()
                    except Exception:
                        info = {}
                    self._send_json(200, {"status": "ok", **info})
                else:
                    self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(min(length, 2 * 1024 * 1024))
                    payload = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception as exc:
                    self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                    return

                if self.path == "/api/download":
                    url = str(payload.get("url") or "").strip()
                    if not url:
                        self._send_json(400, {"error": "Missing url"})
                        return
                    bridge.on_download_request(payload)
                    self._send_json(200, {"status": "accepted", "url": url})

                elif self.path == "/api/video":
                    url = str(payload.get("url") or "").strip()
                    if not url:
                        self._send_json(400, {"error": "Missing url"})
                        return
                    bridge.on_video_request(payload)
                    self._send_json(200, {"status": "accepted", "url": url})

                elif self.path == "/api/video/formats":
                    url = str(payload.get("url") or "").strip()
                    if not url:
                        self._send_json(400, {"error": "Missing url"})
                        return
                    if not bridge.on_video_formats_query:
                        self._send_json(501, {"error": "Format extractor not configured"})
                        return
                    force = bool(payload.get("force", False))
                    try:
                        try:
                            data = bridge.on_video_formats_query(url, force, payload)  # type: ignore[call-arg]
                        except TypeError:
                            data = bridge.on_video_formats_query(url, force)
                        self._send_json(200, {"status": "ok", **data})
                    except Exception as exc:
                        self._send_json(500, {"status": "error", "error": str(exc)})

                elif self.path == "/api/video/download":
                    url = str(payload.get("url") or "").strip()
                    if not url:
                        self._send_json(400, {"error": "Missing url"})
                        return
                    if bridge.on_video_format_download:
                        bridge.on_video_format_download(payload)
                    else:
                        bridge.on_video_request(payload)
                    self._send_json(200, {"status": "accepted", "url": url})

                else:
                    self._send_json(404, {"error": "Not found"})

        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", self.port), BridgeHandler)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name=f"BrowserBridge-{self.port}",
                daemon=True,
            )
            self._thread.start()
            self.running = True
            self.error = ""
            return True
        except Exception as exc:
            self.running = False
            self.error = str(exc)
            return False

    def stop(self) -> None:
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        self.running = False
