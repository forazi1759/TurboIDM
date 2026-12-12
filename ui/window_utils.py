"""Cross-platform window focus & Windows taskbar helpers for TurboIDM.

Ensures dialogs launched from the Chrome/Edge browser extension reliably pop
above the browser window on Windows 10/11 (overcoming Windows' Foreground Lock)
and that custom-titlebar dialogs minimize cleanly to the Windows taskbar.
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QWidget


def enable_win_taskbar_minimize(widget: QWidget) -> None:
    """Allow a frameless Qt window to minimize/restore natively from the Windows taskbar."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        GWL_STYLE = -16
        WS_MINIMIZEBOX = 0x00020000
        WS_SYSMENU = 0x00080000
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_MINIMIZEBOX | WS_SYSMENU)
    except Exception:
        pass


def center_on_active_screen(widget: QWidget, y_bias: float = 0.44) -> None:
    """Position a dialog cleanly inside the screen's usable area (never under the taskbar)."""
    screen = QGuiApplication.primaryScreen()
    if not screen:
        return
    avail = screen.availableGeometry()
    w = widget.width()
    h = widget.height()
    x = avail.x() + max(0, (avail.width() - w) // 2)
    y = avail.y() + max(12, int((avail.height() - h) * y_bias))
    # Clamp bottom edge strictly above taskbar
    if y + h > avail.bottom() - 8:
        y = max(avail.top() + 8, avail.bottom() - h - 8)
    widget.move(x, y)


def bring_window_to_front(widget: QWidget) -> None:
    """Reliably pop a window above Chrome/Edge on Windows 10/11, Linux, and macOS.

    Windows blocks plain SetForegroundWindow() from background processes; pulsing
    HWND_TOPMOST -> HWND_NOTOPMOST + AttachThreadInput raises the dialog cleanly
    above the browser while still letting the user click back to Chrome afterward.
    """
    if widget.isMinimized():
        widget.showNormal()
    else:
        widget.show()

    widget.raise_()
    widget.activateWindow()

    if sys.platform == "win32":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            hwnd = int(widget.winId())
            SW_RESTORE = 9
            SW_SHOW = 5
            HWND_TOPMOST = -1
            HWND_NOTOPMOST = -2
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_SHOWWINDOW = 0x0040

            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)

            # Attach to current foreground thread + synthesize harmless VK_MENU keyup
            # so Windows 10/11 permits SetForegroundWindow without taskbar flashing!
            fg_hwnd = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))

            VK_MENU = 0x12
            KEYEVENTF_KEYUP = 0x0002
            try:
                if (user32.GetAsyncKeyState(VK_MENU) & 0x8000) == 0:
                    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
                user32.SetWindowPos(
                    hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
                )
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SetFocus(hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)

            def _release_topmost() -> None:
                try:
                    if widget.isVisible():
                        user32.SetWindowPos(
                            int(widget.winId()),
                            HWND_NOTOPMOST,
                            0,
                            0,
                            0,
                            0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
                        )
                except Exception:
                    pass

            QTimer.singleShot(350, _release_topmost)
            return
        except Exception:
            pass

    # Cross-platform fallback: brief topmost pulse so window manager lifts it over browser
    try:
        was_top = bool(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if not was_top:
            widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            widget.show()
            widget.raise_()
            widget.activateWindow()

            def _clear_top() -> None:
                if widget.isVisible():
                    widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
                    widget.show()

            QTimer.singleShot(180, _clear_top)
    except Exception:
        pass
