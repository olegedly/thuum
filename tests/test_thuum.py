from __future__ import annotations

import sys
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import thuum_daemon as td  # noqa: E402


def test_load_config_merges_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'language = "en"\n'
        "idle_timeout_seconds = 42\n"
        "tray_enabled = false\n"
        'tray_python = "/opt/pyqt/bin/python3"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(td, "CONFIG_PATH", config_path)
    config = td.load_config()
    assert config["language"] == "en"
    assert config["idle_timeout_seconds"] == 42
    assert config["tray_enabled"] is False
    assert config["tray_python"] == "/opt/pyqt/bin/python3"
    assert config["model"] == "turbo"


def test_load_config_bad_toml_falls_back_to_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text("this is not toml", encoding="utf-8")
    monkeypatch.setattr(td, "CONFIG_PATH", config_path)
    config = td.load_config()
    assert config == td.DEFAULTS


def test_write_wav_wraps_pcm16_mono(tmp_path: Path) -> None:
    raw_path = tmp_path / "audio.pcm"
    wav_path = tmp_path / "audio.wav"
    raw = b"\x01\x00\x02\x00" * 800
    raw_path.write_bytes(raw)

    td.write_wav(raw_path, wav_path, 16000)

    with wave.open(str(wav_path), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == 16000
        assert handle.getnframes() == 1600
        assert handle.readframes(1600) == raw


def test_cleanup_session_removes_directory(tmp_path: Path) -> None:
    daemon = td.ThuumDaemon()
    session = tmp_path / "session-test"
    session.mkdir()
    (session / "audio.pcm").write_bytes(b"x")
    daemon.session_dir = session
    daemon.cleanup_session()
    assert not session.exists()
    assert daemon.session_dir is None


def test_status_and_unknown_command() -> None:
    daemon = td.ThuumDaemon()
    assert daemon.handle_command("status") == {"ok": True, "state": "idle"}
    reply = daemon.handle_command("bogus")
    assert reply["ok"] is False
    assert reply["state"] == "idle"


def test_maybe_idle_exit_only_when_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = td.ThuumDaemon()
    monkeypatch.setattr(td, "load_config", lambda: {**td.DEFAULTS, "idle_timeout_seconds": 5})
    daemon.last_activity = 0.0
    daemon.state = "recording"
    daemon.maybe_idle_exit()
    assert daemon.shutdown_requested is False

    daemon.state = "idle"
    daemon.maybe_idle_exit()
    assert daemon.shutdown_requested is True


def test_tray_disabled_does_not_spawn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    daemon = td.ThuumDaemon()
    state_file = tmp_path / "tray_state"
    monkeypatch.setattr(td, "TRAY_STATE_PATH", state_file)
    monkeypatch.setattr(td, "load_config", lambda: {**td.DEFAULTS, "tray_enabled": False})
    daemon.start_tray("recording")
    assert daemon.tray_proc is None
    assert not state_file.exists()
