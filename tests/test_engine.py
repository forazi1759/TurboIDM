"""Comprehensive End-to-End Test Suite for TurboIDM Core Engine."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

# Ensure TurboIDM package root is on sys.path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.browser_bridge import BrowserBridgeServer
from core.config import AppConfig
from core.database import DownloadDatabase
from core.download_engine import SegmentedDownloadWorker, TokenBucketLimiter
from core.models import DownloadItem, DownloadStatus
from core.utils import compute_sha256, probe_url
from core.video_grabber import (
    VideoDownloadWorker,
    _extract_exact_size_from_format,
    _is_direct_http_format,
    build_idm_quality_label,
    get_ffmpeg_executable,
)


def start_range_test_server(payload: bytes):
    """Spin up a local HTTP server supporting HEAD, Range/206, and non-range /nostream."""

    class RangeHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_HEAD(self):
            if self.path == "/file.bin":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Disposition", 'attachment; filename="ubuntu_demo.iso"')
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()

        def do_GET(self):
            if self.path == "/nostream":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return

            rng = self.headers.get("Range")
            if rng:
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                if m:
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else len(payload) - 1
                    end = min(end, len(payload) - 1)
                    chunk = payload[start : end + 1]
                    self.send_response(206)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Content-Disposition", 'attachment; filename="ubuntu_demo.iso"')
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    # Stream in 64 KB slices for realistic pacing
                    for i in range(0, len(chunk), 65536):
                        try:
                            self.wfile.write(chunk[i : i + 65536])
                        except BrokenPipeError:
                            return
                    return

            self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def run_all_tests() -> None:
    payload = os.urandom(6 * 1024 * 1024)  # 6 MB random binary payload
    expected_sha = hashlib.sha256(payload).hexdigest()
    srv, port = start_range_test_server(payload)

    with tempfile.TemporaryDirectory(prefix="turboidm_test_") as tmp:
        tmp_path = Path(tmp)
        config = AppConfig(data_dir=tmp_path / "appdata")
        db = DownloadDatabase(tmp_path / "appdata" / "downloads.db")
        save_dir = str(tmp_path / "downloads")
        global_limiter = TokenBucketLimiter()

        # ------------------------------------------------------------------
        # TEST 1: URL Probe
        # ------------------------------------------------------------------
        res = probe_url(f"http://127.0.0.1:{port}/file.bin")
        assert res.error == "", f"Probe failed: {res.error}"
        assert res.total_size == len(payload), f"Wrong size: {res.total_size}"
        assert res.resume_capable is True, "Expected resume_capable=True"
        assert res.filename == "ubuntu_demo.iso", f"Wrong filename: {res.filename}"
        print("[PASS] Test 1: URL probe (HEAD + Range + Content-Disposition)")

        # ------------------------------------------------------------------
        # TEST 2: 8-Segment Accelerated Download + Byte-Exact SHA-256
        # ------------------------------------------------------------------
        done_ev = threading.Event()
        err_holder = []

        item1 = DownloadItem(
            url=f"http://127.0.0.1:{port}/file.bin",
            filename="test_8part.bin",
            save_dir=save_dir,
            category="Compressed",
            num_connections=8,
        )
        w1 = SegmentedDownloadWorker(
            item=item1,
            config=config,
            global_limiter=global_limiter,
            on_progress=lambda it: None,
            on_complete=lambda it: done_ev.set(),
            on_error=lambda it, e: (err_holder.append(e), done_ev.set()),
            on_paused=lambda it: None,
        )
        w1.start()
        assert done_ev.wait(timeout=20), "8-part download timed out!"
        assert not err_holder, f"8-part download error: {err_holder}"
        assert item1.status == DownloadStatus.COMPLETE
        assert len(item1.segments) >= 8, f"Expected >= 8 segments, got {len(item1.segments)}"
        actual_sha = compute_sha256(item1.full_path)
        assert actual_sha == expected_sha, "SHA-256 mismatch on 8-part merged file!"
        print(f"[PASS] Test 2: 8-Segment download + dynamic split ({len(item1.segments)} segs) + SHA-256 verified")

        # ------------------------------------------------------------------
        # TEST 3: True Pause & Resume Across App Restart (SQLite reload)
        # ------------------------------------------------------------------
        paused_ev = threading.Event()
        resumed_done_ev = threading.Event()
        err2 = []

        item2 = DownloadItem(
            url=f"http://127.0.0.1:{port}/file.bin",
            filename="test_pause_resume.bin",
            save_dir=save_dir,
            num_connections=6,
            speed_limit_enabled=True,
            speed_limit_kbps=1500,  # Controlled speed so pause catches mid-flight
        )
        w2 = SegmentedDownloadWorker(
            item=item2,
            config=config,
            global_limiter=global_limiter,
            on_progress=lambda it: None,
            on_complete=lambda it: resumed_done_ev.set(),
            on_error=lambda it, e: (err2.append(e), paused_ev.set(), resumed_done_ev.set()),
            on_paused=lambda it: paused_ev.set(),
        )
        w2.start()
        # Wait until ~15-50% downloaded, then pause
        deadline = time.time() + 10
        while item2.downloaded_size < 512 * 1024 and time.time() < deadline:
            time.sleep(0.05)
        w2.pause()
        assert paused_ev.wait(timeout=10), "Pause did not complete cleanly!"
        assert item2.status == DownloadStatus.PAUSED
        paused_bytes = item2.downloaded_size
        assert 0 < paused_bytes < len(payload), f"Unexpected paused bytes: {paused_bytes}"

        # Persist to SQLite and simulate full app restart by loading from DB!
        db.upsert(item2)
        reloaded = db.get(item2.id)
        assert reloaded is not None
        assert reloaded.status == DownloadStatus.PAUSED
        assert len(reloaded.segments) == len(item2.segments)

        # Resume with no speed limit!
        reloaded.speed_limit_enabled = False
        reloaded.speed_limit_kbps = 0
        w2_resumed = SegmentedDownloadWorker(
            item=reloaded,
            config=config,
            global_limiter=global_limiter,
            on_progress=lambda it: None,
            on_complete=lambda it: resumed_done_ev.set(),
            on_error=lambda it, e: (err2.append(e), resumed_done_ev.set()),
            on_paused=lambda it: None,
        )
        w2_resumed.start()
        assert resumed_done_ev.wait(timeout=20), "Resumed download timed out!"
        assert not err2, f"Resume error: {err2}"
        assert reloaded.status == DownloadStatus.COMPLETE
        assert compute_sha256(reloaded.full_path) == expected_sha, "SHA-256 mismatch after pause/resume!"
        print(
            f"[PASS] Test 3: True Pause at {paused_bytes / (1024 * 1024):.2f} MB -> SQLite reload -> Resume -> SHA-256 verified"
        )

        # ------------------------------------------------------------------
        # TEST 4: Token-Bucket Speed Limiter Accuracy
        # ------------------------------------------------------------------
        small_payload = os.urandom(600 * 1024)  # 600 KB
        srv2, port2 = start_range_test_server(small_payload)
        done4 = threading.Event()
        item4 = DownloadItem(
            url=f"http://127.0.0.1:{port2}/file.bin",
            filename="test_throttled.bin",
            save_dir=save_dir,
            num_connections=4,
            speed_limit_enabled=True,
            speed_limit_kbps=300,  # Should take ~2.0 seconds
        )
        t0 = time.monotonic()
        w4 = SegmentedDownloadWorker(
            item=item4,
            config=config,
            global_limiter=global_limiter,
            on_progress=lambda it: None,
            on_complete=lambda it: done4.set(),
            on_error=lambda it, e: done4.set(),
            on_paused=lambda it: None,
        )
        w4.start()
        assert done4.wait(timeout=15), "Throttled download timed out!"
        elapsed = time.monotonic() - t0
        srv2.shutdown()
        assert item4.status == DownloadStatus.COMPLETE
        assert elapsed >= 1.3, f"Speed limiter did not throttle! Took only {elapsed:.2f}s"
        assert compute_sha256(item4.full_path) == hashlib.sha256(small_payload).hexdigest()
        print(f"[PASS] Test 4: Token-Bucket Speed Limiter (600 KB @ 300 KB/s took {elapsed:.2f}s)")

        # ------------------------------------------------------------------
        # TEST 5: Non-Resumable Single-Stream Fallback
        # ------------------------------------------------------------------
        done5 = threading.Event()
        item5 = DownloadItem(
            url=f"http://127.0.0.1:{port}/nostream",
            filename="test_nostream.bin",
            save_dir=save_dir,
            num_connections=8,
        )
        w5 = SegmentedDownloadWorker(
            item=item5,
            config=config,
            global_limiter=global_limiter,
            on_progress=lambda it: None,
            on_complete=lambda it: done5.set(),
            on_error=lambda it, e: done5.set(),
            on_paused=lambda it: None,
        )
        w5.start()
        assert done5.wait(timeout=15), "Single-stream download timed out!"
        assert item5.status == DownloadStatus.COMPLETE
        assert compute_sha256(item5.full_path) == expected_sha
        print("[PASS] Test 5: Non-resumable single-stream fallback + SHA-256 verified")

        # ------------------------------------------------------------------
        # TEST 6: Browser Bridge Local HTTP Server (+ Video Formats & Direct Format Download)
        # ------------------------------------------------------------------
        received_dl = []
        received_vid = []
        received_fmt_dl = []

        def mock_formats_query(url: str, force: bool) -> dict:
            return {
                "url": url,
                "title": "I made 220v electricity from old car alternator!",
                "formats": [
                    {
                        "format_id": "315+bestaudio",
                        "ext": "mkv",
                        "resolution": "2160p",
                        "idm_label": build_idm_quality_label("mkv", 2160, 60),
                    },
                    {
                        "format_id": "299+bestaudio",
                        "ext": "mp4",
                        "resolution": "1080p",
                        "idm_label": build_idm_quality_label("mp4", 1080, 60),
                    },
                    {
                        "format_id": "bestaudio",
                        "ext": "m4a",
                        "resolution": "Audio",
                        "idm_label": build_idm_quality_label("m4a", 0, 0, is_audio=True),
                    },
                ],
            }

        bridge = BrowserBridgeServer(
            port=19614,
            on_download_request=lambda p: received_dl.append(p),
            on_video_request=lambda p: received_vid.append(p),
            get_status=lambda: {"active": 2, "speed": "3.50 MB/sec"},
            on_video_formats_query=mock_formats_query,
            on_video_format_download=lambda p: received_fmt_dl.append(p),
        )
        assert bridge.start(), f"Bridge failed to start: {bridge.error}"
        r_ping = requests.get("http://127.0.0.1:19614/api/ping", timeout=3)
        assert r_ping.status_code == 200 and r_ping.json()["app"] == "TurboIDM"
        r_stat = requests.get("http://127.0.0.1:19614/api/status", timeout=3)
        assert r_stat.status_code == 200 and r_stat.json()["active"] == 2
        r_dl = requests.post(
            "http://127.0.0.1:19614/api/download",
            json={"url": "https://example.com/archive.zip", "filename": "archive.zip"},
            timeout=3,
        )
        assert r_dl.status_code == 200 and len(received_dl) == 1
        r_vid = requests.post(
            "http://127.0.0.1:19614/api/video",
            json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            timeout=3,
        )
        assert r_vid.status_code == 200 and len(received_vid) == 1
        r_fmts = requests.post(
            "http://127.0.0.1:19614/api/video/formats",
            json={"url": "https://www.youtube.com/watch?v=demo123"},
            timeout=3,
        )
        assert r_fmts.status_code == 200
        fmts_json = r_fmts.json()
        assert fmts_json["formats"][0]["idm_label"] == "MKV file, quality 2160p 4K 60 fps"
        assert fmts_json["formats"][1]["idm_label"] == "MP4 file, quality 1080p HD 60 fps"
        assert fmts_json["formats"][2]["idm_label"] == "M4A audio, best quality"
        r_fmtdl = requests.post(
            "http://127.0.0.1:19614/api/video/download",
            json={
                "url": "https://www.youtube.com/watch?v=demo123",
                "title": "Demo Video",
                "format_id": "299+bestaudio",
                "ext": "mp4",
                "idm_label": "MP4 file, quality 1080p HD 60 fps",
            },
            timeout=3,
        )
        assert r_fmtdl.status_code == 200 and len(received_fmt_dl) == 1
        bridge.stop()
        print("[PASS] Test 6: Browser Bridge API (/ping, /status, /download, /video, /video/formats, /video/download)")

        # ------------------------------------------------------------------
        # TEST 7: Instant Multi-Segment Video+Audio Download + Locked Exact Size + FFmpeg Mux
        # ------------------------------------------------------------------
        ffmpeg_exe = get_ffmpeg_executable()
        assert ffmpeg_exe is not None, "Expected ffmpeg via PATH or imageio-ffmpeg!"
        vid_src = tmp_path / "src_video.mp4"
        aud_src = tmp_path / "src_audio.m4a"
        # Generate real synthetic 2-sec video-only MP4 & audio-only M4A (>512 KB video via noise/testsrc)
        subprocess.run(
            [
                ffmpeg_exe, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-an",
                str(vid_src),
            ],
            check=True,
        )
        subprocess.run(
            [
                ffmpeg_exe, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:a", "aac", "-b:a", "192k", "-vn",
                str(aud_src),
            ],
            check=True,
        )
        v_bytes = vid_src.read_bytes()
        a_bytes = aud_src.read_bytes()
        expected_combined = len(v_bytes) + len(a_bytes)

        # Serve both video & audio on one local Range server
        media_files = {"/video.mp4": v_bytes, "/audio.m4a": a_bytes}

        class MediaHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                data = media_files.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                rng = self.headers.get("Range")
                if rng:
                    m = re.match(r"bytes=(\d+)-(\d*)", rng)
                    if m:
                        s = int(m.group(1))
                        e = int(m.group(2)) if m.group(2) else len(data) - 1
                        e = min(e, len(data) - 1)
                        chunk = data[s : e + 1]
                        self.send_response(206)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {s}-{e}/{len(data)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        msrv = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        mport = msrv.server_address[1]
        threading.Thread(target=msrv.serve_forever, daemon=True).start()

        observed_sizes = set()
        done7 = threading.Event()
        err7 = []
        v_item = DownloadItem(
            url="https://www.youtube.com/watch?v=synthetic_test",
            filename="synthetic_1080p.mp4",
            save_dir=save_dir,
            category="Video",
            total_size=expected_combined,
            num_connections=8,
            is_video_stream=True,
            direct_video_url=f"http://127.0.0.1:{mport}/video.mp4",
            direct_audio_url=f"http://127.0.0.1:{mport}/audio.m4a",
            video_exact_size=len(v_bytes),
            audio_exact_size=len(a_bytes),
        )

        def on_prog7(it: DownloadItem):
            if it.status == DownloadStatus.DOWNLOADING:
                observed_sizes.add(it.total_size)

        w7 = VideoDownloadWorker(
            item=v_item,
            config=config,
            on_progress=on_prog7,
            on_complete=lambda it: done7.set(),
            on_error=lambda it, e: (err7.append(e), done7.set()),
            on_paused=lambda it: None,
            global_limiter=global_limiter,
        )
        t_start = time.monotonic()
        w7.start()
        assert done7.wait(timeout=20), "FastVideoDownloadWorker timed out!"
        elapsed7 = time.monotonic() - t_start
        msrv.shutdown()
        assert not err7, f"FastVideoDownloadWorker error: {err7}"
        assert v_item.status == DownloadStatus.COMPLETE
        assert observed_sizes == {expected_combined}, f"File size fluctuated! Saw: {observed_sizes}"
        assert len(v_item.segments) >= 2, f"Expected multi-segment video+audio, got {len(v_item.segments)}"
        assert os.path.isfile(v_item.full_path) and os.path.getsize(v_item.full_path) > 0
        # Verify muxed MP4 contains both video & audio streams
        probe_out = subprocess.run(
            [ffmpeg_exe, "-i", v_item.full_path],
            capture_output=True,
            text=True,
        ).stderr
        assert "Video:" in probe_out and "Audio:" in probe_out, f"Muxed file missing stream: {probe_out}"
        print(
            f"[PASS] Test 7: Instant Multi-Segment Video+Audio ({len(v_item.segments)} segs, "
            f"zero size fluctuation, FFmpeg lossless mux in {elapsed7:.2f}s)"
        )

        # ------------------------------------------------------------------
        # TEST 8: Exact YouTube `clen=` Parsing & Direct HTTPS vs HLS Filtering
        # ------------------------------------------------------------------
        sz_clen, is_ex = _extract_exact_size_from_format(
            {"url": "https://rr3---sn.googlevideo.com/videoplayback?itag=299&clen=412650123&dur=2710"}
        )
        assert sz_clen == 412650123 and is_ex is True
        assert _is_direct_http_format({"protocol": "https", "url": "https://rr3.googlevideo.com/videoplayback?itag=299"}) is True
        assert _is_direct_http_format({"protocol": "m3u8_native", "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/x.m3u8"}) is False
        print("[PASS] Test 8: Exact `clen=` byte-size extraction & HLS vs HTTPS prioritization")

        # ------------------------------------------------------------------
        # TEST 9: Backwards-Compatible SQLite Migration from Older DB Schema
        # ------------------------------------------------------------------
        old_db_path = tmp_path / "legacy.db"
        conn = sqlite3.connect(str(old_db_path))
        conn.execute(
            "CREATE TABLE downloads (id TEXT PRIMARY KEY, url TEXT NOT NULL, filename TEXT NOT NULL, save_dir TEXT NOT NULL)"
        )
        conn.commit()
        conn.close()
        migrated_db = DownloadDatabase(old_db_path)
        cols = {
            r["name"]
            for r in migrated_db._conn.execute("PRAGMA table_info(downloads)").fetchall()
        }
        assert {"direct_video_url", "direct_audio_url", "video_exact_size", "audio_exact_size"}.issubset(cols)
        migrated_db.close()
        print("[PASS] Test 9: Seamless SQLite auto-migration for existing databases")

        # ------------------------------------------------------------------
        # TEST 10: High-Speed Multi-File Concurrent Download + Adaptive Connections + Auto-Queue
        # ------------------------------------------------------------------
        from core.download_manager import DownloadManager

        multi_cfg = AppConfig(tmp_path / "multi_cfg")
        multi_cfg.set("max_concurrent_downloads", 3)
        multi_cfg.set("default_connections", 16)
        multi_cfg.set("adaptive_multi_file_connections", True)
        multi_db = DownloadDatabase(tmp_path / "multi.db")
        mgr = DownloadManager(multi_cfg, multi_db)

        multi_items = []
        t10_start = time.monotonic()
        for idx in range(6):
            it = DownloadItem(
                url=f"http://127.0.0.1:{port}/file.bin?part={idx}",
                filename=f"multi_{idx}.bin",
                save_dir=save_dir,
                category="General",
                num_connections=16,
            )
            multi_items.append(mgr.add_download(it, start_now=True))

        # Wait for all 6 files to finish via automatic concurrency slots
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if all(mgr.get_item(it.id).status == DownloadStatus.COMPLETE for it in multi_items):
                break
            time.sleep(0.05)

        t10_elapsed = max(0.01, time.monotonic() - t10_start)
        for it in multi_items:
            cur = mgr.get_item(it.id)
            assert cur.status == DownloadStatus.COMPLETE, f"{cur.filename} status={cur.status} err={cur.error_message}"
            assert compute_sha256(cur.full_path) == expected_sha, f"SHA mismatch on {cur.filename}"

        total_mb = (len(multi_items) * len(payload)) / (1024 * 1024)
        mgr.shutdown()
        print(
            f"[PASS] Test 10: Multi-File Turbo Concurrent Engine (6 files = {total_mb:.1f} MB "
            f"in {t10_elapsed:.2f}s => {total_mb / t10_elapsed:.1f} MB/s aggregate, all SHA-256 verified!)"
        )

        # ------------------------------------------------------------------
        # TEST 11: YouTube 8+ MB/s Turbo Fix (Deno JS Runtime + Chrome GGC Sniffer + &range= Query Param)
        # ------------------------------------------------------------------
        from core.video_grabber import (
            VideoFormatOption,
            VideoInfo,
            apply_chrome_streams_to_info,
            build_googlevideo_range_url,
            build_ytdlp_js_runtimes,
            get_deno_executable,
            is_googlevideo_url,
        )

        deno_bin = get_deno_executable()
        assert deno_bin and os.path.exists(deno_bin), f"Bundled deno binary not found: {deno_bin}"
        js_rt = build_ytdlp_js_runtimes()
        assert js_rt["deno"].get("path") == deno_bin

        # Verify googlevideo.com detection & `&range=start-end` query builder
        assert is_googlevideo_url("https://rr4---sn-oguesnks.googlevideo.com/videoplayback?itag=299")
        assert not is_googlevideo_url("https://example.com/file.mp4")
        r_url = build_googlevideo_range_url(
            "https://rr4---sn-oguesnks.googlevideo.com/videoplayback?itag=299&clen=9999&range=0-100&rn=5&rbuf=12",
            1048576,
            2097151,
        )
        assert "range=1048576-2097151" in r_url
        assert "rn=" not in r_url and "rbuf=" not in r_url and "clen=9999" in r_url

        # Verify Chrome live GGC stream overlay replaces yt-dlp URL & attaches Chrome headers
        vinfo = VideoInfo(
            url="https://www.youtube.com/watch?v=h0X3_1h2pAc",
            title="Test Video",
            formats=[
                VideoFormatOption(
                    format_id="299+140",
                    label="1080p MP4",
                    idm_label="MP4 file, quality 1080p HD 60 fps",
                    ext="mp4",
                    resolution="1920x1080",
                    height=1080,
                    fps=60,
                    filesize=1889000000 + 12000000,
                    size_is_exact=True,
                    direct_url="https://rr9---sn-throttled.googlevideo.com/videoplayback?itag=299&clen=1889000000",
                    direct_audio_url="https://rr9---sn-throttled.googlevideo.com/videoplayback?itag=140&clen=12000000",
                    video_exact_size=1889000000,
                    audio_exact_size=12000000,
                )
            ],
        )
        chrome_sniff = {
            "299": {
                "url": "https://rr4---sn-oguesnks.googlevideo.com/videoplayback?itag=299&clen=1889000000&n=SOLVED",
                "itag": "299",
                "clen": 1889000000,
                "mime": "video/mp4",
            },
            "140": {
                "url": "https://rr4---sn-oguesnks.googlevideo.com/videoplayback?itag=140&clen=12000000&n=SOLVED",
                "itag": "140",
                "clen": 12000000,
                "mime": "audio/mp4",
            },
        }
        apply_chrome_streams_to_info(
            vinfo,
            chrome_streams=chrome_sniff,
            chrome_cookies="SID=demo; HSID=demo",
            chrome_ua="Chrome/140.0",
        )
        fmt0 = vinfo.formats[0]
        assert "rr4---sn-oguesnks.googlevideo.com" in fmt0.direct_url
        assert "rr4---sn-oguesnks.googlevideo.com" in fmt0.direct_audio_url
        assert fmt0.http_headers.get("Cookie") == "SID=demo; HSID=demo"
        assert fmt0.http_headers.get("User-Agent") == "Chrome/140.0"
        assert fmt0.http_headers.get("Origin") == "https://www.youtube.com"

        # End-to-end `&range=start-end` query-parameter streaming test (simulating googlevideo.com!)
        from urllib.parse import parse_qs as _pqs, urlparse as _up
        import core.video_grabber as _vg

        range_qs_hits = []
        http_range_hdr_hits = []

        class YtRangeHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                p = _up(self.path)
                qs = _pqs(p.query)
                if "Range" in self.headers:
                    http_range_hdr_hits.append(self.headers["Range"])
                data = v_bytes if p.path == "/videoplayback_v" else a_bytes
                if "range" in qs:
                    s_str, e_str = qs["range"][0].split("-")
                    s_i, e_i = int(s_str), min(int(e_str), len(data) - 1)
                    range_qs_hits.append((s_i, e_i))
                    chunk = data[s_i : e_i + 1]
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        ytsrv = ThreadingHTTPServer(("127.0.0.1", 0), YtRangeHandler)
        ytport = ytsrv.server_address[1]
        threading.Thread(target=ytsrv.serve_forever, daemon=True).start()

        orig_is_gv = _vg.is_googlevideo_url
        _vg.is_googlevideo_url = lambda u: (f"127.0.0.1:{ytport}" in u) or orig_is_gv(u)
        try:
            done11 = threading.Event()
            err11 = []
            yt_item = DownloadItem(
                url="https://www.youtube.com/watch?v=yt_query_range_test",
                filename="yt_query_range.mp4",
                save_dir=save_dir,
                category="Video",
                total_size=expected_combined,
                num_connections=16,  # Must auto-cap to 8 for googlevideo.com!
                is_video_stream=True,
                direct_video_url=f"http://127.0.0.1:{ytport}/videoplayback_v?itag=299",
                direct_audio_url=f"http://127.0.0.1:{ytport}/videoplayback_a?itag=140",
                video_exact_size=len(v_bytes),
                audio_exact_size=len(a_bytes),
            )
            w11 = VideoDownloadWorker(
                item=yt_item,
                config=config,
                on_progress=lambda it: None,
                on_complete=lambda it: done11.set(),
                on_error=lambda it, e: (err11.append(e), done11.set()),
                on_paused=lambda it: None,
                global_limiter=global_limiter,
            )
            w11.start()
            assert done11.wait(timeout=20), "YouTube &range= test timed out!"
        finally:
            _vg.is_googlevideo_url = orig_is_gv
            ytsrv.shutdown()

        assert not err11, f"YouTube &range= error: {err11}"
        assert yt_item.status == DownloadStatus.COMPLETE
        assert len(range_qs_hits) >= 2, f"Expected &range= query param hits, got {range_qs_hits}"
        assert len(http_range_hdr_hits) == 0, f"Unexpected HTTP Range headers on googlevideo: {http_range_hdr_hits}"
        assert len(yt_item.segments) <= VideoDownloadWorker.YT_MAX_CONNECTIONS
        print(
            f"[PASS] Test 11: YouTube 8+ MB/s Engine (Deno={os.path.basename(deno_bin)}, Chrome GGC Sniffer overlay, "
            f"&range= query param ({len(range_qs_hits)} hits, 0 HTTP Range headers), <=8 conns cap!)"
        )

        db.close()

    srv.shutdown()
    print("\nALL 11 CORE ENGINE TESTS PASSED 100%!")


if __name__ == "__main__":
    run_all_tests()
