"""Render offscreen PNG previews of TurboIDM's Classic IDM PyQt6 GUI windows for visual QA."""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from core.config import AppConfig
from core.database import DownloadDatabase
from core.models import DownloadItem, DownloadStatus, SegmentState
from ui.add_url_dialog import DownloadInfoDialog
from ui.main_window import MainWindow
from ui.options_dialog import OptionsDialog
from ui.scheduler_dialog import SchedulerDialog
from ui.styles import CLASSIC_IDM_STYLESHEET
from ui.video_grabber_dialog import VideoGrabberDialog


def main() -> None:
    out_dir = Path("/tmp/turboidm_previews")
    out_dir.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(CLASSIC_IDM_STYLESHEET)

    with tempfile.TemporaryDirectory() as tmp:
        cfg = AppConfig(data_dir=Path(tmp))
        cfg.set("browser_bridge_enabled", False)
        db = DownloadDatabase(Path(tmp) / "downloads.db")

        now = time.time()
        # Seed realistic classic IDM downloads across categories
        active_segs = []
        total = 480 * 1024 * 1024
        chunk = total // 8
        pcts = [0.92, 0.78, 0.65, 1.0, 0.54, 0.83, 0.41, 0.69]
        statuses = [
            "Receiving data...", "Receiving data...", "Receiving data...", "Finished",
            "Receiving data...", "Receiving data...", "Receiving data...", "Receiving data...",
        ]
        speeds = [1.45e6, 1.12e6, 0.98e6, 0.0, 0.85e6, 1.24e6, 0.76e6, 1.08e6]
        for i in range(8):
            st = i * chunk
            en = total - 1 if i == 7 else (i + 1) * chunk - 1
            dl = int((en - st + 1) * pcts[i])
            active_segs.append(
                SegmentState(
                    index=i,
                    start_byte=st,
                    end_byte=en,
                    downloaded=dl,
                    status=statuses[i],
                    finished=(pcts[i] >= 1.0),
                    speed=speeds[i],
                )
            )

        active_item = DownloadItem(
            id="demo_active",
            url="https://releases.ubuntu.com/24.04/ubuntu-24.04.2-desktop-amd64.iso",
            filename="ubuntu-24.04.2-desktop-amd64.iso",
            save_dir=cfg.get_save_dir_for_category("Compressed"),
            category="Compressed",
            total_size=total,
            downloaded_size=sum(s.downloaded for s in active_segs),
            status=DownloadStatus.DOWNLOADING,
            resume_capable=True,
            num_connections=8,
            speed=7.48 * 1024 * 1024,
            eta_seconds=18,
            queue_name="Main Download Queue",
            description="Ubuntu 24.04 LTS Desktop ISO",
            created_at=now - 10,
            last_try_at=now,
            segments=active_segs,
        )

        samples = [
            active_item,
            DownloadItem(
                id="demo_vid",
                url="https://www.youtube.com/watch?v=demo1080p",
                filename="4K_Nature_Documentary_1080p.mp4",
                save_dir=cfg.get_save_dir_for_category("Video"),
                category="Video",
                total_size=312 * 1024 * 1024,
                downloaded_size=312 * 1024 * 1024,
                status=DownloadStatus.COMPLETE,
                resume_capable=True,
                description="YouTube 1080p HD Video",
                created_at=now - 200,
                last_try_at=now - 180,
            ),
            DownloadItem(
                id="demo_prog",
                url="https://code.visualstudio.com/sha/download?build=stable",
                filename="VSCodeUserSetup-x64-1.96.2.exe",
                save_dir=cfg.get_save_dir_for_category("Programs"),
                category="Programs",
                total_size=98 * 1024 * 1024,
                downloaded_size=98 * 1024 * 1024,
                status=DownloadStatus.COMPLETE,
                resume_capable=True,
                description="Visual Studio Code Installer",
                created_at=now - 600,
                last_try_at=now - 540,
            ),
            DownloadItem(
                id="demo_doc",
                url="https://docs.python.org/3/archives/python-3.13-docs-pdf-a4.zip",
                filename="Python_3.13_Complete_Reference.pdf",
                save_dir=cfg.get_save_dir_for_category("Documents"),
                category="Documents",
                total_size=24 * 1024 * 1024,
                downloaded_size=11 * 1024 * 1024,
                status=DownloadStatus.PAUSED,
                resume_capable=True,
                queue_name="Main Download Queue",
                description="Official Documentation PDF",
                created_at=now - 900,
                last_try_at=now - 850,
            ),
            DownloadItem(
                id="demo_music",
                url="https://cdn.example.com/audio/lofi_coding_session.flac",
                filename="LoFi_Coding_Session_Lossless.flac",
                save_dir=cfg.get_save_dir_for_category("Music"),
                category="Music",
                total_size=64 * 1024 * 1024,
                downloaded_size=0,
                status=DownloadStatus.QUEUED,
                resume_capable=True,
                queue_name="Main Download Queue",
                description="Queued FLAC audio track",
                created_at=now - 1200,
                last_try_at=now - 1100,
            ),
        ]
        for s in samples:
            db.upsert(s)

        win = MainWindow(cfg, db)
        # Keep active_item in DOWNLOADING visual state for preview
        win.manager.items["demo_active"] = active_item
        win._rebuild_table()
        win.table.selectRow(0)
        win.show()
        app.processEvents()
        win.grab().save(str(out_dir / "preview_main_window.png"))

        # Capture iconic 8-segment Download Progress Popup
        win.show_progress_dialog("demo_active")
        prog_dlg = win._progress_dialogs["demo_active"]
        app.processEvents()
        prog_dlg.grab().save(str(out_dir / "preview_download_progress.png"))

        # Capture Download File Info dialog (exact Classic IDM style with 321 Video Clapperboard!)
        info_dlg = DownloadInfoDialog(
            url="https://www.youtube.com/watch?v=h0X3_1h2pAc",
            config=cfg,
            suggested_filename="I made 220v electricity from old car alternator!.mp4",
            suggested_size=int(1.76 * 1024**3),
            is_video_stream=True,
            yt_format_id="299+140",
            video_quality_label="MP4 file, quality 1080p HD 60 fps",
            direct_video_url="https://rr2---sn-u125g5-5q.googlevideo.com/videoplayback?expire=1795901341&itag=299",
            video_exact_size=int(1.76 * 1024**3),
        )
        info_dlg.show()
        app.processEvents()
        info_dlg.grab().save(str(out_dir / "preview_download_info.png"))
        info_dlg.close()

        # Capture Scheduler dialog
        sched_dlg = SchedulerDialog(cfg, win.manager)
        sched_dlg.show()
        app.processEvents()
        sched_dlg.grab().save(str(out_dir / "preview_scheduler.png"))
        sched_dlg.close()

        # Capture Video Grabber dialog
        vid_dlg = VideoGrabberDialog(cfg)
        vid_dlg.url_edit.setText("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        vid_dlg.show()
        app.processEvents()
        vid_dlg.grab().save(str(out_dir / "preview_video_grabber.png"))
        vid_dlg.close()

        # Capture Options dialog
        opt_dlg = OptionsDialog(cfg, bridge_running=True)
        opt_dlg.show()
        app.processEvents()
        opt_dlg.grab().save(str(out_dir / "preview_options.png"))
        opt_dlg.close()

        prog_dlg.close()
        win._force_quit = True
        win.close()

    print("UI Previews saved to:", out_dir)


if __name__ == "__main__":
    main()
