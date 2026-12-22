#!/usr/bin/env python3
"""Thuum: local push-to-toggle dictation daemon.

The daemon owns the microphone recording, keeps a faster-whisper model warm on
the GPU, shows a transient tray indicator, refocuses the window that was active
when recording started, and types the transcript with wtype. It exits after the
configured idle timeout.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import tomllib
import wave
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "thuum"
SOCKET_PATH = RUNTIME_DIR / "control.sock"
TRAY_STATE_PATH = RUNTIME_DIR / "tray_state"
LOG_PATH = RUNTIME_DIR / "daemon.log"
CONFIG_PATH = Path(
    os.environ.get("THUUM_CONFIG", str(Path.home() / ".config" / "thuum" / "config.toml"))
)

DEFAULTS: dict[str, object] = {
    "language": "en",
    "model": "turbo",
    "device": "cuda",
    "compute_type": "default",
    "prompt": (
        "Transcript of spoken English. Use correct capitalization, punctuation, "
        "and question marks."
    ),
    "source": "@DEFAULT_SOURCE@",
    "sample_rate": 16000,
    "vad_filter": True,
    "idle_timeout_seconds": 600,
    "max_duration_notify_seconds": 300,
    "notification_timeout_ms": 3000,
    "tray_enabled": True,
    "tray_python": "",
}


def log(message: str) -> None:
    try:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def load_config() -> dict[str, object]:
    config = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "rb") as handle:
            data = tomllib.load(handle)
        for key, value in data.items():
            if key in config and value is not None:
                config[key] = value
    except FileNotFoundError:
        pass
    except Exception as error:
        log(f"config error: {type(error).__name__}: {error}")
    return config


def find_tray_python(config: dict[str, object]) -> str | None:
    """Return a Python interpreter that can import PyQt6 for the tray helper."""
    configured = str(config.get("tray_python") or "").strip()
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    candidates.extend(["/usr/bin/python3", shutil.which("python3") or "", shutil.which("python") or ""])
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        try:
            result = subprocess.run(
                [candidate, "-c", "import PyQt6"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            continue
        if result.returncode == 0:
            return candidate
    return None


def write_wav(raw_path: Path, wav_path: Path, sample_rate: int) -> None:
    with wave.open(str(wav_path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(int(sample_rate))
        with open(raw_path, "rb") as source:
            while True:
                chunk = source.read(65536)
                if not chunk:
                    break
                output.writeframes(chunk)


class ThuumDaemon:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.state = "idle"
        self.last_activity = time.monotonic()
        self.shutdown_requested = False
        self.server: socket.socket | None = None

        self.session_dir: Path | None = None
        self.raw_path: Path | None = None
        self.wav_path: Path | None = None
        self.rec_proc: subprocess.Popen[bytes] | None = None
        self.rec_reader: threading.Thread | None = None
        self.rec_raw_file = None
        self.max_timer: threading.Timer | None = None
        self.target_address: str | None = None
        self.tray_proc: subprocess.Popen[bytes] | None = None

        self.cancel_event = threading.Event()
        self.model = None
        self.model_key: tuple[str, str, str] | None = None
        self.model_lock = threading.Lock()

    # -- notifications and tray ------------------------------------------------
    def notify(self, body: str, urgency: str = "normal") -> None:
        config = load_config()
        timeout = int(config.get("notification_timeout_ms", 3000))
        try:
            subprocess.run(
                ["notify-send", "-a", "Thuum", "-t", str(timeout), "-u", urgency, "Thuum", body],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception as error:
            log(f"notify error: {error}")

    def set_tray_state(self, state: str) -> None:
        if self.tray_proc is None:
            return
        try:
            TRAY_STATE_PATH.write_text(state, encoding="utf-8")
        except OSError as error:
            log(f"tray state error: {error}")

    def start_tray(self, state: str, config: dict[str, object] | None = None) -> None:
        if config is None:
            config = load_config()
        if not bool(config.get("tray_enabled", True)):
            return
        if self.tray_proc is not None and self.tray_proc.poll() is None:
            self.set_tray_state(state)
            return
        tray_python = find_tray_python(config)
        if tray_python is None:
            log("tray skipped: no Python interpreter with PyQt6 found (set tray_python)")
            return
        try:
            TRAY_STATE_PATH.write_text(state, encoding="utf-8")
        except OSError as error:
            log(f"tray state error: {error}")
        env = os.environ.copy()
        if env.get("WAYLAND_DISPLAY") and not env.get("QT_QPA_PLATFORM"):
            env["QT_QPA_PLATFORM"] = "wayland"
        try:
            self.tray_proc = subprocess.Popen(
                [
                    tray_python,
                    str(PROJECT_DIR / "thuum_tray.py"),
                    "--state-file",
                    str(TRAY_STATE_PATH),
                    "--socket",
                    str(SOCKET_PATH),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=env,
            )
        except Exception as error:
            log(f"tray start error: {error}")
            self.tray_proc = None
            try:
                TRAY_STATE_PATH.unlink(missing_ok=True)
            except OSError:
                pass

    def stop_tray(self) -> None:
        proc = self.tray_proc
        self.tray_proc = None
        if proc is not None:
            try:
                TRAY_STATE_PATH.write_text("done", encoding="utf-8")
            except OSError:
                pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
        try:
            TRAY_STATE_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    # -- session helpers -------------------------------------------------------
    def cleanup_session(self) -> None:
        if self.session_dir is not None:
            shutil.rmtree(self.session_dir, ignore_errors=True)
        self.session_dir = None
        self.raw_path = None
        self.wav_path = None

    def active_window_address(self) -> str | None:
        try:
            result = subprocess.run(
                ["hyprctl", "activewindow", "-j"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                data = json.loads(result.stdout)
                address = data.get("address")
                if isinstance(address, str) and address:
                    return address
        except Exception as error:
            log(f"activewindow error: {error}")
        return None

    def cancel_max_timer(self) -> None:
        if self.max_timer is not None:
            self.max_timer.cancel()
            self.max_timer = None

    # -- recording -------------------------------------------------------------
    def start_recording(self) -> None:
        config = load_config()
        self.cleanup_session()
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        self.session_dir = Path(tempfile.mkdtemp(prefix="session-", dir=str(RUNTIME_DIR)))
        self.raw_path = self.session_dir / "audio.pcm"
        self.wav_path = self.session_dir / "audio.wav"
        self.cancel_event.clear()
        self.target_address = self.active_window_address()

        source = str(config.get("source") or "@DEFAULT_SOURCE@")
        sample_rate = int(config.get("sample_rate", 16000))
        command = [
            "parec",
            f"--device={source}",
            f"--rate={sample_rate}",
            "--format=s16le",
            "--channels=1",
            "--raw",
            "--no-remix",
            "--latency-msec=50",
        ]
        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except Exception as error:
            self.notify(f"Could not start recorder: {error}", urgency="critical")
            self.cleanup_session()
            self.state = "idle"
            self.last_activity = time.monotonic()
            return

        raw_file = open(self.raw_path, "wb")
        self.rec_proc = proc
        self.rec_raw_file = raw_file

        def reader() -> None:
            try:
                assert proc.stdout is not None
                while True:
                    chunk = proc.stdout.read(8192)
                    if not chunk:
                        break
                    raw_file.write(chunk)
            except Exception as error:
                log(f"recorder read error: {error}")
            finally:
                try:
                    raw_file.flush()
                except Exception:
                    pass

        self.rec_reader = threading.Thread(target=reader, daemon=True)
        self.rec_reader.start()

        # Catch an immediately-failing recorder (no server, missing source).
        time.sleep(0.08)
        if proc.poll() is not None:
            self.rec_proc = None
            if self.rec_reader is not None:
                self.rec_reader.join(timeout=1)
                self.rec_reader = None
            try:
                raw_file.close()
            except OSError:
                pass
            self.rec_raw_file = None
            self.cleanup_session()
            self.state = "idle"
            self.last_activity = time.monotonic()
            self.notify("Could not start recording.", urgency="critical")
            return

        self.state = "recording"
        self.last_activity = time.monotonic()
        self.start_tray("recording", config)
        self.notify("Recording started")

        max_seconds = float(config.get("max_duration_notify_seconds", 300))
        if max_seconds > 0:
            self.max_timer = threading.Timer(max_seconds, self.max_duration_notice)
            self.max_timer.daemon = True
            self.max_timer.start()

    def max_duration_notice(self) -> None:
        with self.lock:
            if self.state != "recording":
                return
            config = load_config()
            seconds = float(config.get("max_duration_notify_seconds", 300))
        label = str(int(seconds)) if seconds.is_integer() else str(seconds)
        self.notify(f"Recording reached {label}s")

    def stop_recording(self, cancelled: bool = False) -> None:
        self.cancel_max_timer()
        proc = self.rec_proc
        self.rec_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()

        reader = self.rec_reader
        self.rec_reader = None
        if reader is not None:
            reader.join(timeout=2)

        raw_file = self.rec_raw_file
        self.rec_raw_file = None
        if raw_file is not None:
            try:
                raw_file.flush()
                raw_file.close()
            except OSError:
                pass

        if cancelled:
            self.stop_tray()
            self.cleanup_session()
            self.state = "idle"
            self.last_activity = time.monotonic()
            log("recording cancelled")
            return

        raw_size = self.raw_path.stat().st_size if self.raw_path and self.raw_path.exists() else 0
        if raw_size < 1600:
            self.stop_tray()
            self.cleanup_session()
            self.state = "idle"
            self.last_activity = time.monotonic()
            self.notify("No speech detected.", urgency="critical")
            return

        config = load_config()
        sample_rate = int(config.get("sample_rate", 16000))
        write_wav(self.raw_path, self.wav_path, sample_rate)

        self.state = "transcribing"
        self.last_activity = time.monotonic()
        self.cancel_event.clear()
        self.set_tray_state("transcribing")
        threading.Thread(target=self.transcribe_worker, daemon=True).start()

    # -- transcription ---------------------------------------------------------
    def ensure_model(self, config: dict[str, object]):
        key = (
            str(config.get("model", "turbo")),
            str(config.get("device", "cuda")),
            str(config.get("compute_type", "default")),
        )
        with self.model_lock:
            if self.model is not None and self.model_key == key:
                return self.model
            log(f"loading model {key}")
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            from faster_whisper import WhisperModel

            self.model = None
            self.model = WhisperModel(key[0], device=key[1], compute_type=key[2])
            self.model_key = key
            return self.model

    def transcribe_worker(self) -> None:
        try:
            config = load_config()
            model = self.ensure_model(config)
            language_setting = str(config.get("language") or "").strip()
            language = None if language_setting.lower() in ("", "auto") else language_setting
            prompt = str(config.get("prompt") or "").strip() or None
            vad_filter = bool(config.get("vad_filter", True))
            assert self.wav_path is not None

            segments, _info = model.transcribe(
                str(self.wav_path),
                language=language,
                initial_prompt=prompt,
                beam_size=5,
                condition_on_previous_text=False,
                vad_filter=vad_filter,
            )
            parts: list[str] = []
            for segment in segments:
                if self.cancel_event.is_set():
                    break
                parts.append(segment.text)

            if self.cancel_event.is_set():
                log("transcription cancelled")
                self.finish_transcription()
                return

            text = "".join(parts).strip()
            if not text:
                self.finish_transcription()
                self.notify("No speech detected.", urgency="critical")
                return

            self.focus_and_type(text)
            self.finish_transcription()
        except Exception as error:
            log(f"transcription error: {type(error).__name__}: {error}")
            self.finish_transcription()
            self.notify(f"Transcription failed: {error}", urgency="critical")

    def focus_and_type(self, text: str) -> None:
        address = self.target_address
        if address:
            try:
                result = subprocess.run(
                    ["hyprctl", "clients", "-j"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                clients = (
                    json.loads(result.stdout)
                    if result.returncode == 0 and result.stdout.strip()
                    else []
                )
                exists = any(client.get("address") == address for client in clients)
                if exists:
                    expression = f'hl.dsp.focus({{window="address:{address}"}})'
                    subprocess.run(
                        ["hyprctl", "dispatch", expression],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                    )
                    time.sleep(0.08)
                else:
                    log(f"target window {address} gone; typing at current focus")
            except Exception as error:
                log(f"focus error: {error}")

        try:
            result = subprocess.run(
                ["wtype", "-"],
                input=text,
                text=True,
                capture_output=True,
                timeout=60,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or f"exit {result.returncode}").strip()
                raise RuntimeError(detail)
        except Exception as error:
            log(f"wtype error: {error}")
            self.notify(f"Typing failed: {error}", urgency="critical")

    def finish_transcription(self) -> None:
        with self.lock:
            self.stop_tray()
            self.cleanup_session()
            self.state = "idle"
            self.last_activity = time.monotonic()
            self.cancel_event.clear()

    # -- commands --------------------------------------------------------------
    def handle_toggle(self) -> str:
        with self.lock:
            self.last_activity = time.monotonic()
            if self.state == "idle":
                self.start_recording()
            elif self.state == "recording":
                self.stop_recording(cancelled=False)
            else:
                log("toggle ignored while transcribing")
            return self.state

    def handle_cancel(self) -> str:
        with self.lock:
            self.last_activity = time.monotonic()
            if self.state == "recording":
                self.stop_recording(cancelled=True)
            elif self.state == "transcribing":
                self.cancel_event.set()
                self.stop_tray()
                log("cancel requested during transcription")
            return self.state

    def handle_command(self, command: str) -> dict[str, object]:
        if command in ("toggle", ""):
            state = self.handle_toggle()
        elif command == "cancel":
            state = self.handle_cancel()
        elif command == "status":
            state = self.state
        else:
            return {"ok": False, "error": f"Unknown command: {command}", "state": self.state}
        return {"ok": True, "state": state}

    # -- lifecycle -------------------------------------------------------------
    def maybe_idle_exit(self) -> None:
        with self.lock:
            if self.state != "idle":
                return
            config = load_config()
            timeout = float(config.get("idle_timeout_seconds", 600))
            if timeout > 0 and time.monotonic() - self.last_activity >= timeout:
                log("idle timeout; exiting")
                self.shutdown_requested = True

    def shutdown(self) -> None:
        with self.lock:
            self.cancel_max_timer()
            if self.rec_proc is not None and self.rec_proc.poll() is None:
                try:
                    self.rec_proc.send_signal(signal.SIGINT)
                except ProcessLookupError:
                    pass
            self.rec_proc = None
            self.stop_tray()
            self.cleanup_session()
        if self.server is not None:
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None
        try:
            SOCKET_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        log("daemon stopped")

    def serve(self) -> int:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > 1_000_000:
                LOG_PATH.unlink()
        except OSError:
            pass

        if SOCKET_PATH.exists():
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.2)
            try:
                probe.connect(str(SOCKET_PATH))
                probe.close()
                log("another daemon is already running")
                return 0
            except OSError:
                probe.close()
                try:
                    SOCKET_PATH.unlink()
                except OSError:
                    pass

        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(SOCKET_PATH))
        os.chmod(SOCKET_PATH, 0o600)
        self.server.listen(8)
        self.server.settimeout(1.0)
        log("daemon started")

        while not self.shutdown_requested:
            try:
                connection, _ = self.server.accept()
            except TimeoutError:
                self.maybe_idle_exit()
                continue
            except OSError:
                break
            try:
                with connection:
                    connection.settimeout(2.0)
                    data = b""
                    while not data.endswith(b"\n") and len(data) < 65536:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    if not data:
                        continue
                    try:
                        request = json.loads(data.decode("utf-8").strip() or "{}")
                    except Exception:
                        request = {}
                    command = str(request.get("cmd") or "toggle")
                    reply = self.handle_command(command)
                    try:
                        connection.sendall((json.dumps(reply) + "\n").encode("utf-8"))
                    except BrokenPipeError:
                        # A tray click or short-lived client may close before reading the reply.
                        pass
            except Exception as error:
                log(f"connection error: {type(error).__name__}: {error}")

        self.shutdown()
        return 0


def main() -> int:
    daemon = ThuumDaemon()

    def on_signal(_signum, _frame) -> None:
        daemon.shutdown_requested = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    return daemon.serve()


if __name__ == "__main__":
    raise SystemExit(main())
