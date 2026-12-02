# Design — Xiaozhi Pi Client (lightweight for the Pi 3B)

## Why it is lightweight

This client does exactly what the ESP32 firmware does: capture mic
audio → encode Opus → send to the server → receive Opus → decode →
play to the speaker. All AI (STT, LLM, TTS) lives on the server.

Estimated RAM usage (Pi 3B, 1 GB):

| Component | Estimate |
|---|---|
| Python interpreter | ~15–20 MB |
| numpy + sounddevice + PortAudio | ~25–35 MB |
| websockets + requests | ~10 MB |
| opuslib + libopus | ~3 MB |
| Porcupine (wake word, if enabled) | ~5–10 MB |
| Audio buffers + queues | ~3–5 MB |
| **Total** | **~60–100 MB** |

That leaves comfortable headroom on a 1 GB Pi 3B. Compare with
py-xiaozhi (the full framework): 300–500 MB or more, because it carries
a Qt GUI, an MCP server and the Sherpa-ONNX wake word. This client is
roughly 5× lighter because it carries none of that.

CPU load is small too: Opus encode/decode (60 ms frames) and Porcupine
each take ~1–2 ms per frame on the Cortex-A53; total CPU while idle
(waiting for the wake word) is only a few percent.

## Wake-word choices

Trigger priority (whatever is available is used, the rest are skipped):

1. **Porcupine** (`pvporcupine`, keyword `jarvis`) — primary,
   hands-free. Chosen because it is the lightest in its class: a small
   native library bundled for Cortex-A53 (Pi 3B), ~1–2% CPU, no large
   model to download. The only requirement is a free AccessKey from
   Picovoice Console (one-time registration, free for personal use).
   Without a key, this source is disabled and the client still works.
2. **GPIO button** (default GPIO17 to GND) — physical fallback, no
   account, key or model. Press = start talking; press while the
   assistant is answering = cancel (barge-in). Good for testing and for
   anyone who does not want to register with Picovoice.
3. **Enter key** in the terminal — always available when run manually
   over SSH; automatically disabled when running as a systemd service
   (stdin is not a TTY).

Deliberately **not** used: Sherpa-ONNX and openWakeWord (both pull in
heavy neural-network models for a 1 GB Pi 3B, and that is what makes
py-xiaozhi feel heavy). Porcupine is enough for a single wake word.

## Short architecture

- **One mic stream, always running.** A single `sounddevice`
  InputStream at 16 kHz feeds Porcupine (while idle) and the Opus
  encoder (while listening). No two processes fight over the mic, and
  there is no start/stop gap when the wake word is detected.
- **One speaker stream, always running.** An OutputStream at 24 kHz
  pulls PCM from a queue; when empty, it outputs silence. No gap when
  TTS starts.
- **Resampling.** The I2S card (googlevoicehat) is natively 48 kHz. The
  client requests 16 kHz from ALSA (the plug layer resamples
  automatically); if that is refused, it opens 48 kHz and decimates ÷3
  in software. Playback requests 24 kHz, falling back to 48 kHz + ×2
  upsampling. So it keeps working even without the plug layer.
- **State machine:** idle → listening → speaking → idle. The server
  decides the end of speech (VAD, `auto` mode); the client also has a
  30-second limit and the button/Enter for manual stop. The wake word
  is paused for 1 second after TTS finishes so the speaker tail does
  not trigger a false wake.
- **Pairing (OTA v1).** The Pi has no hardware serial number / HMAC key
  like the ESP32 (eFuse), so the official v1 path is used: header
  `Activation-Version: 1`, activation body `{}`. The server only checks
  whether the code has been entered in the console. Credentials
  (WebSocket URL + token) are stored in `data/credentials.json`; if the
  server rejects them (401/403), the file is deleted and pairing
  restarts automatically.
- **Reconnect.** If the connection drops, the client retries every 3
  seconds with the stored credentials (no re-pairing).

## Deliberately not included

MCP tools, a GUI, a camera, on-device STT/TTS and IoT control — none of
it is needed for an ESP32-equivalent job, so it is not shipped. If any
of it is needed later, it belongs in a separate feature, not in this
thin client.

## What has been verified (no hardware)

- **OTA protocol** — read from the official firmware (`main/ota.cc`,
  `docs/ota.md`) and the Pi client `whisplay-xiaozhi`, then **tested
  live against the server**: `POST https://api.tenclass.net/xiaozhi/ota/`
  returns HTTP 200 + `activation.code` (6 digits) + `websocket.url` +
  `websocket.token`. `POST .../ota/activate` (v1, body `{}`) returns
  HTTP 202 `{"message":"Device activation timeout"}` (waiting for the
  code to be entered) — exactly as documented.
- **WebSocket + hello** — tested live:
  `wss://api.tenclass.net/xiaozhi/v1/` accepts the connection and
  answers hello with a `session_id`, plus `audio_params`
  `{format: opus, sample_rate: 24000, ...}` — confirming the server TTS
  really is Opus 24 kHz (so the 24 kHz decoder is correct).
- **Slow server timeouts** — check-version takes ~15 seconds and
  activate ~28 seconds (long-poll). Client timeouts are adjusted
  accordingly (30 s / 45 s); this is normal, not an error.
- **Python packages** — checked on PyPI: `websockets 15.0.1`,
  `numpy 2.2.6` have `aarch64` wheels for Python 3.13 (Trixie);
  `sounddevice`, `opuslib`, `requests` are pure Python;
  `pvporcupine 4.0.3` bundles a `raspberry-pi/cortex-a53-aarch64`
  library (matches the 64-bit Pi 3B).
- **Syntax** — `python3 -m py_compile` passes; `--version` and `--help`
  work.

## Not yet verified (needs hardware + a real account)

- **I2S audio on a real Pi 3B** — whether `sounddevice` opens the mic
  at 16 kHz (or the 48 kHz + decimate fallback) on the googlevoicehat
  card, and whether the recording is clean. Tested via `--test-audio`
  and `arecord`/`aplay` in the install steps.
- **Porcupine quality on the INMP441 mic** — whether `jarvis` is
  detected reliably in a room (distance, noise). If there are frequent
  false positives / misses, raise/lower `PORCUPINE_SENSITIVITY` or
  change the keyword.
- **End-to-end conversation** — full pairing (needs a xiaozhi.me
  account and entering the code), then voice Q&A until TTS finishes.
  This cannot be tested without an account; hello + session are already
  proven to work.
- **Real RAM/CPU load** — the numbers above are estimates. Measure with
  `top`/`free` while the client runs alongside other services.
- **GPIO button** — untested on hardware; make sure the pin does not
  clash with I2S (GPIO18/19/20/21 are used for audio; the default
  button GPIO17 is safe).
- **systemd service** — the service file is untested on real hardware
  (needs `systemctl` on the Pi).
