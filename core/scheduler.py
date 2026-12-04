"""Queue scheduler engine for timed start/stop and completion actions."""

from __future__ import annotations

import platform
import subprocess
from datetime import datetime
from typing import Callable, Dict, Set

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.config import AppConfig
from core.models import DEFAULT_QUEUES, QueueSchedule


class QueueScheduler(QObject):
    """Checks scheduled queue start/stop times every second."""

    queue_start_triggered = pyqtSignal(str)
    queue_stop_triggered = pyqtSignal(str)
    post_action_requested = pyqtSignal(str, str)  # (queue_name, action: 'exit'|'shutdown')

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._triggered_today: Set[str] = set()
        self._last_day: str = datetime.now().strftime("%Y-%m-%d")

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if today != self._last_day:
            self._triggered_today.clear()
            self._last_day = today

        current_hm = now.strftime("%H:%M")

        for qname in DEFAULT_QUEUES:
            sched = self.config.get_schedule(qname)
            start_key = f"{today}:{qname}:start:{sched.start_time}"
            stop_key = f"{today}:{qname}:stop:{sched.stop_time}"

            if (
                sched.start_enabled
                and sched.start_time == current_hm
                and start_key not in self._triggered_today
            ):
                self._triggered_today.add(start_key)
                if not sched.daily_repeat:
                    sched.start_enabled = False
                    self.config.save_schedule(sched)
                self.queue_start_triggered.emit(qname)

            if (
                sched.stop_enabled
                and sched.stop_time == current_hm
                and stop_key not in self._triggered_today
            ):
                self._triggered_today.add(stop_key)
                if not sched.daily_repeat:
                    sched.stop_enabled = False
                    self.config.save_schedule(sched)
                self.queue_stop_triggered.emit(qname)

    @staticmethod
    def execute_system_shutdown() -> None:
        system = platform.system()
        try:
            if system == "Windows":
                subprocess.Popen(["shutdown", "/s", "/t", "30"])
            elif system == "Darwin":
                subprocess.Popen(["osascript", "-e", 'tell app "System Events" to shut down'])
            else:
                subprocess.Popen(["shutdown", "-h", "+1"])
        except Exception:
            pass
