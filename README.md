# Thuum

Local, OS-wide dictation for Hyprland. Press a hotkey to start recording, press
it again to stop. Thuum transcribes on your GPU with
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) and types the text
directly into the focused window. Audio never leaves the machine.

Thuum is standalone: it has its own Python environment, config, daemon, and
tray indicator. It keeps the Whisper model warm in GPU memory between
dictations and exits after an idle timeout.

## Demo

When recording starts, a red microphone appears in the system tray and a
3-second "Recording started" notification is shown. While transcribing, the
tray icon turns blue, then disappears when the text has been typed. Clicking
the tray icon cancels recording.

## Requirements

- Linux with Wayland and **Hyprland using the Lua configuration**
  (`hyprland.lua`, Hyprland 0.56+). Legacy `.conf` Hyprland configs are not
  supported.
- PipeWire or PulseAudio with `parec`.
- `wtype` for typing into Wayland clients.
- `notify-send` and a notification daemon.
- A StatusNotifier tray host (for example Waybar's `tray` module) if you want
  the indicator.
- Python 3.11+.
- A CUDA-capable GPU for the default `device = "cuda"` configuration. CPU-only
  machines can set `device = "cpu"` and `compute_type = "int8"`.
- System `python3` with PyQt6 for the transient tray indicator. If PyQt6 lives
  in a different interpreter, set `tray_python` in the config; if you do not
  want a tray indicator, set `tray_enabled = false`.

The first transcription downloads the `turbo` model to the Hugging Face cache
unless it is already present (about 1.6 GB). After that, recognition is
completely local.

## Installation

Clone the repository and run the installer:

```bash
git clone https://github.com/olegedly/thuum.git thuum
cd thuum
./install.sh
```

`install.sh` creates a private `.venv`, installs `requirements.txt` (using
`uv` when available, otherwise `python -m venv` + `pip`), symlinks `thuum` into
`~/.local/bin`, and copies `config.example.toml` to
`~/.config/thuum/config.toml` if no config exists yet.

### Configure the hotkey

Thuum does not register global keys itself; Hyprland does. Add a bind to
`~/.config/hypr/hyprland.lua`:

```lua
-- Toggle Thuum dictation.
hl.bind("SUPER + ALT + V", hl.dsp.exec_cmd("thuum"))
```

Use any key combination Hyprland accepts (for example `"XF86Launch1"` for a
dedicated laptop key). If your config defines a `mainMod` variable, you can
write `hl.bind(mainMod .. " + ALT + V", hl.dsp.exec_cmd("thuum"))` to match
your other binds.

Reload Hyprland with `hyprctl reload` and press the key to start recording.
The hotkey is not stored in `~/.config/thuum/config.toml`; keep it in your
Hyprland config alongside your other binds.

### Manual setup

```bash
cd thuum
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
ln -sfn "$PWD/bin/thuum" ~/.local/bin/thuum
mkdir -p ~/.config/thuum
cp config.example.toml ~/.config/thuum/config.toml
```

## Usage

- Press the hotkey once to start recording.
- Press it again to stop. Thuum refocuses the window that was active when
  recording started and types the transcript into it. If that window no
  longer exists, the text is typed at the current cursor position.
- Click the tray icon to cancel recording or an in-flight transcription.
- At 300 seconds a notification reminds you that the recording is long.
  Recording continues until you stop it; there is no automatic stop, and the
  full recording is transcribed.

CLI helpers:

```bash
thuum            # toggle recording (same as the hotkey)
thuum cancel     # cancel recording/transcription
thuum status     # print idle | recording | transcribing
```

The daemon starts lazily on first use and exits after 10 minutes of inactivity
(configured by `idle_timeout_seconds`), freeing GPU memory. The first
dictation loads the model on demand; subsequent dictations stay fast until the
idle exit.

## Configuration

Thuum reads `~/.config/thuum/config.toml` on every dictation. Set
`THUUM_CONFIG=/path/to/config.toml` to use a different file.

Changes to `language`, `prompt`, `source`, `vad_filter`, tray, and notification
settings take effect immediately. Changes to `model`, `device`, or
`compute_type` reload the Whisper model on the next transcription.

| key | default | meaning |
|---|---|---|
| `language` | `"en"` | Whisper language code, or `"auto"`. |
| `model` | `"turbo"` | faster-whisper model name, Hugging Face id, or local model directory. |
| `device` | `"cuda"` | CTranslate2 device (`cuda` or `cpu`). |
| `compute_type` | `"default"` | CTranslate2 compute type (`default`, `float16`, `int8`, `int8_float16`, …). |
| `prompt` | English style anchor | Whisper `initial_prompt`; set to `""` to disable. |
| `source` | `"@DEFAULT_SOURCE@"` | PipeWire/PulseAudio capture source. |
| `sample_rate` | `16000` | Capture rate; 16 kHz mono PCM16 matches Whisper. |
| `vad_filter` | `true` | Silero VAD trims silence before decoding. |
| `idle_timeout_seconds` | `600` | Daemon exit timeout; `0` disables. |
| `max_duration_notify_seconds` | `300` | Long-recording reminder threshold. |
| `notification_timeout_ms` | `3000` | Notification display time. |
| `tray_enabled` | `true` | Show the transient tray indicator. |
| `tray_python` | `""` | Python interpreter with PyQt6; empty auto-detects. |

## How it works

- `bin/thuum` is a small stdlib-only client that talks to the daemon over
  `$XDG_RUNTIME_DIR/thuum/control.sock`, starting the daemon lazily if needed.
- `thuum_daemon.py` runs in the project `.venv`. It records with `parec`,
  wraps the PCM in a WAV, loads `faster_whisper.WhisperModel` on demand, and
  keeps it warm between dictations. It captures the active Hyprland window
  address at start, restores that window with `hyprctl dispatch
  'hl.dsp.focus(...)'`, and types with `wtype -`.
- `thuum_tray.py` is a transient PyQt6 StatusNotifierItem shown only while
  recording or transcribing. Clicking it sends a cancel command.
- Temporary audio lives under `$XDG_RUNTIME_DIR/thuum/session-*` and is deleted
  when the session finishes or is cancelled.

Logs are written to `$XDG_RUNTIME_DIR/thuum/daemon.log`. Transcripts are never
written to the log.

## Privacy

Recognition is local. Audio is written only to a temporary runtime directory
while a request is in flight and is deleted afterwards. The model is loaded
from the local Hugging Face cache when available; Hugging Face telemetry is
disabled in the worker environment. The first model download is the only
network activity.

## Limitations

- Hyprland with the Lua config, Wayland, and Linux only.
- Recognition is non-streaming: the full recording is transcribed after you
  stop.
- Cancelling during transcription stops after the current decode segment and
  discards the result.
- English is the default; other languages can be selected with `language` in
  the config, but there is no automatic ordered fallback chain.
- The tray indicator needs a StatusNotifier host and PyQt6; disable it with
  `tray_enabled = false` if you do not have them.
- Typing uses `wtype`, so the focused client must accept Wayland virtual
  keyboard input.

## Troubleshooting

- **Nothing happens on the hotkey**: check that `thuum` is on the PATH used by
  Hyprland and that the bind was reloaded with `hyprctl reload`. Run `thuum`
  in a terminal to see the error notification.
- **No tray icon**: set `tray_python` to an interpreter that can `import
  PyQt6`, or set `tray_enabled = false`.
- **No speech detected**: check `source` in the config (`pactl list short
  sources` shows available sources) and your microphone mute state.
- **CUDA errors**: set `device = "cpu"` and `compute_type = "int8"` to run
  without a GPU.
- **Focus restore fails**: Thuum requires Hyprland's Lua config; legacy
  `.conf` configs are not supported.
- **Debugging**: inspect `$XDG_RUNTIME_DIR/thuum/daemon.log`.

## Development

Run lint and tests with:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/ruff check .
.venv/bin/pytest -q
```

The test suite covers config loading, WAV wrapping, session cleanup, state
commands, idle exit, and disabled-tray behavior without needing a GPU,
Hyprland, or PyQt6.

## License

MIT. See [LICENSE](LICENSE).
