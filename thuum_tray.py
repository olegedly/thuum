#!/usr/bin/env python3
"""Transient StatusNotifierItem tray indicator for Thuum.

Shows a red microphone while recording and a blue one while transcribing.
Clicking the icon sends a cancel command to the Thuum daemon. The process exits
as soon as the daemon marks the state done or the state file disappears.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

PROJECT_DIR = Path(__file__).resolve().parent
ASSETS_DIR = PROJECT_DIR / "assets"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--socket", required=True)
    args = parser.parse_args()

    app = QApplication(sys.argv[:1])
    app.setApplicationName("thuum")
    app.setQuitOnLastWindowClosed(False)

    icons = {
        "recording": QIcon(str(ASSETS_DIR / "thuum-recording.svg")),
        "transcribing": QIcon(str(ASSETS_DIR / "thuum-transcribing.svg")),
    }
    if icons["recording"].isNull():
        icons["recording"] = QIcon.fromTheme("audio-recorder-on")
    if icons["transcribing"].isNull():
        icons["transcribing"] = QIcon.fromTheme("audio-recorder-off")

    tray = QSystemTrayIcon()
    tray.setToolTip("Thuum")

    def send_cancel() -> None:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect(args.socket)
            sock.sendall(b'{"cmd":"cancel"}\n')
            sock.close()
        except OSError:
            pass

    def on_activated(reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.MiddleClick,
        ):
            send_cancel()

    tray.activated.connect(on_activated)

    state_file = Path(args.state_file)
    current_state: str | None = None

    def poll() -> None:
        nonlocal current_state
        try:
            state = state_file.read_text(encoding="utf-8").strip()
        except OSError:
            state = ""
        if state not in ("recording", "transcribing"):
            tray.hide()
            app.quit()
            return
        if state != current_state:
            current_state = state
            tray.setIcon(icons[state])
            tray.setToolTip(
                "Thuum — recording (click to cancel)"
                if state == "recording"
                else "Thuum — transcribing (click to cancel)"
            )

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(100)

    tray.show()
    poll()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
